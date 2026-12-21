"""Journaled, reversible publication of verified TPBs into the comic library.

The verified library CBZ is the sole retained archive. The embedded index
contains all pages and original issue metadata needed for reconstruction.
"""
import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from backend.features.tpb import archive
from backend.features.tpb.storage import archive_path, unchanged


def _folder(db, volume_id):
    row = db.execute("""SELECT v.folder,r.folder FROM volumes v JOIN root_folders r
                        ON v.root_folder=r.id WHERE v.id=?""", (volume_id,)).fetchone()
    if not row or not row[0]:
        raise ValueError('Series folder is not configured')
    folder, root = map(Path, row)
    folder.relative_to(root)
    if not root.is_absolute() or root.resolve(strict=True) != root or folder.resolve() != folder:
        raise ValueError('Unsafe series folder')
    folder.mkdir(parents=True, exist_ok=True)
    return folder, root


def _same(path, root, sha):
    try:
        with archive._open_library_file(path, root) as file:
            return archive.checksum(file) == sha
    except (OSError, ValueError, RuntimeError):
        return False


def _copy(source, source_root, target, target_root, sha):
    """Durable no-clobber copy, also across Docker mounts."""
    target.relative_to(target_root)
    if target.parent.resolve(strict=True) != target.parent:
        raise ValueError('Unsafe publication directory')
    if target.exists() or target.is_symlink():
        if not _same(target, target_root, sha):
            raise ValueError('Destination already contains a different file: ' + target.name)
        return
    with archive.temporary(target.parent) as (partial, out):
        with archive._open_library_file(source, source_root) as handle:
            shutil.copyfileobj(handle, out, length=1024**2)
        out.flush()
        os.fsync(out.fileno())
        out.close()
        with partial.open('rb') as handle:
            if archive.checksum(handle) != sha:
                raise ValueError('Source changed while copying')
        archive.install(partial, target, sha)


def _remove(path, root, sha):
    if not path.exists() and not path.is_symlink():
        return
    before = archive.stamp(path)
    if not _same(path, root, sha) or archive.stamp(path) != before:
        raise ValueError('File changed; preserved: ' + path.name)
    path.unlink()
    archive.fsync_directory(path.parent)


def _bind(db, path, cvs):
    db.execute('INSERT OR IGNORE INTO files(filepath,size) VALUES (?,?)',
               (str(path), path.stat().st_size))
    fid = db.execute('SELECT id FROM files WHERE filepath=?', (str(path),)).fetchone()[0]
    db.execute('UPDATE files SET size=? WHERE id=?', (path.stat().st_size, fid))
    for cv in cvs:
        db.execute("""INSERT OR IGNORE INTO issues_files(file_id,issue_id,forced)
                      SELECT ?,id,1 FROM issues WHERE comicvine_id=?""", (fid, cv))
    return fid


def _manifest(db, key):
    return db.execute('SELECT * FROM tpb_publications WHERE book_id=?', (key,)).fetchone()


def _name(book):
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', book['title']).strip(' .')
    title = title.encode('utf-8')[:150].decode('utf-8', 'ignore').strip(' .') or 'Collection'
    prefix = f"TPB {book['volume']:02d}" if book['volume'] else 'TPB'
    return f"{prefix} - {title} [K{book['id']}].cbz"


def _equivalent(a, b):
    """Exact page sequence and ComicInfo, independent of ZIP compression."""
    return (a.get('comicinfo') == b.get('comicinfo')
            and [p['sha256'] for p in a['pages']] == [p['sha256'] for p in b['pages']])


def _individual(path, root, cv, entry, *, retire=False):
    try:
        current = archive.inspect_source(path, root, cv=cv)
        if not current.indexed:
            original = current.entries[cv]
            # Retirement only: a re-import or metadata manager may rewrite
            # ComicInfo. The TPB already preserves the original ComicInfo.
            # Every page must still match in the exact reading order.
            if _equivalent(original, entry) or (retire and
                    [p['sha256'] for p in original['pages']] == [p['sha256'] for p in entry['pages']]):
                return current
    except (OSError, ValueError, RuntimeError, BadZipFile):
        pass
    return None


def _root_for_book(db, book):
    volume = db.execute('SELECT id FROM volumes WHERE comicvine_id=?',
                        (book['series_cv'],)).fetchone()
    if not volume:
        raise ValueError('Parent series missing')
    return _folder(db, volume[0])


def publish(db, book, source, private, adopted=None):
    key = book['id']
    folder, library = _root_for_book(db, book)
    row = _manifest(db, key)
    if row:
        path = Path(row['path'])
    elif adopted:
        path = Path(adopted)
    else:
        path = folder / _name(book)
    path.relative_to(library)
    if row and row['sha'] != source.sha and path.exists() and not _same(path, library, source.sha):
        if not _same(path, library, row['sha']):
            raise ValueError('Published TPB changed; preserved')
        before = archive.stamp(path)
        with archive.temporary(path.parent) as (partial, out):
            with archive._open_library_file(source.path, source.root) as handle:
                shutil.copyfileobj(handle, out, 1024**2)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            if (not _same(partial, library, source.sha) or not _same(path, library, row['sha'])
                    or archive.stamp(path) != before):
                raise ValueError('Cover publication changed during replacement')
            os.replace(partial, path)
            archive.fsync_directory(path.parent)
    else:
        _copy(source.path, source.root, path, library, source.sha)
    # Re-open the actual library file; verify every indexed page before
    # retiring anything. The archive, not a private clone, is authoritative.
    final = archive.inspect_source(path, library, expected=source.sha)
    if not final.indexed or list(final.entries) != book['issues']:
        raise ValueError('Published TPB has the wrong members')
    db.execute("""INSERT INTO tpb_publications(book_id,path,sha,stamp,active)
                  VALUES (?,?,?,?,1) ON CONFLICT(book_id) DO UPDATE SET
                  path=excluded.path,sha=excluded.sha,stamp=excluded.stamp,active=1""",
               (key, str(path), final.sha, json.dumps(final.version)))
    fid = _bind(db, path, book['issues'])
    db.connection.commit()

    # All series participate, but never remove shared/unverified files or
    # alternate editions. Re-check both archive and native associations.
    retained = []
    for cv in book['issues']:
        entry = final.entries[cv]
        candidates = db.execute("""SELECT f.id,f.filepath,i.id,i.volume_id
             FROM issues i JOIN issues_files m ON i.id=m.issue_id
             JOIN files f ON f.id=m.file_id
             WHERE i.comicvine_id=? AND f.id<>?
               AND NOT EXISTS(SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)
             """, (cv, fid)).fetchall()
        for file_id, filename, issue_id, volume_id in candidates:
            original = Path(filename)
            if not original.exists() and not original.is_symlink():
                continue
            links = db.execute('SELECT issue_id FROM issues_files WHERE file_id=?', (file_id,)).fetchall()
            if ([r[0] for r in links] != [issue_id]
                    or db.execute('SELECT 1 FROM volume_files WHERE file_id=?', (file_id,)).fetchone()):
                retained.append(f'CV{cv}: shared file')
                continue
            try:
                own_folder, own_root = _folder(db, volume_id)
                original.relative_to(own_folder)
            except (OSError, ValueError):
                retained.append(f'CV{cv}: file outside its series folder')
                continue
            current = _individual(original, own_root, cv, entry, retire=True)
            if current is None:
                retained.append(f'CV{cv}: different pages or unsupported archive')
                continue
            if not unchanged(path, final.version, final.sha):
                raise ValueError('Published archive changed; remaining sources preserved')
            links = db.execute('SELECT issue_id FROM issues_files WHERE file_id=?',
                               (file_id,)).fetchall()
            if ([r[0] for r in links] != [issue_id]
                    or db.execute('SELECT 1 FROM volume_files WHERE file_id=?', (file_id,)).fetchone()):
                retained.append(f'CV{cv}: file associations changed')
                continue
            _remove(original, own_root, current.sha)
            db.execute('DELETE FROM issues_files WHERE file_id=? AND issue_id=?', (file_id, issue_id))
            db.execute("""DELETE FROM files WHERE id=? AND NOT EXISTS
                          (SELECT 1 FROM issues_files WHERE file_id=?) AND NOT EXISTS
                          (SELECT 1 FROM volume_files WHERE file_id=?)""", (file_id, file_id, file_id))
            db.connection.commit()
    if not unchanged(path, final.version, final.sha):
        raise ValueError('Published archive changed; staging preserved')
    # Older builds stored private originals. Only remove a journaled backup
    # when the surviving TPB demonstrably contains that very issue, and no
    # other book refers to the backup.
    for item in db.execute('SELECT * FROM tpb_originals WHERE book_id=?', (key,)).fetchall():
        cv, digest = item['issue_cv'], item['sha']
        if cv not in final.entries or not re.fullmatch('[0-9a-f]{64}', digest):
            continue
        if db.execute('SELECT 1 FROM tpb_originals WHERE sha=? AND book_id<>?', (digest, key)).fetchone():
            continue
        backup = private / 'originals' / digest
        if backup.exists():
            # Legacy names have no extension; verify exact source bytes against
            # the verified index rather than interpreting the backup as a new file.
            if final.entries[cv].get('source_sha256') != digest or not _same(backup, private, digest):
                continue
            _remove(backup, private, digest)
        db.execute('DELETE FROM tpb_originals WHERE book_id=? AND path=?', (key, item['path']))
    _remove(archive_path(private, final.sha), private, final.sha)
    if row and row['sha'] != final.sha:
        _remove(archive_path(private, row['sha']), private, row['sha'])
    return list(dict.fromkeys(retained))


def _verified_publication(db, book):
    """Only the current, fully indexed, active library archive can authorize retirement."""
    row = db.execute("""SELECT p.path,p.sha,a.recovered FROM tpb_publications p
        JOIN tpb_builds a ON a.book_id=p.book_id AND a.sha=p.sha
        WHERE p.book_id=? AND p.active=1 AND a.revision=?""",
        (book['id'], book['revision'])).fetchone()
    if not row or json.loads(row[2]):
        raise ValueError('A verified assembled TPB is required')
    _, root = _root_for_book(db, book)
    try:
        final = archive.inspect_source(Path(row[0]), root, expected=row[1])
    except (OSError, ValueError, RuntimeError, BadZipFile) as exc:
        raise ValueError('Published TPB missing, damaged or unsafe; original files preserved') from exc
    if not final.indexed or list(final.entries) != book['issues']:
        raise ValueError('Published TPB has the wrong members')
    return final


def _retained_candidates(db, book):
    return db.execute("""SELECT f.id AS file_id,f.filepath,i.id AS issue_id,
        i.comicvine_id AS cv,i.volume_id,i.issue_number,i.title AS issue_title,v.title AS series_title,v.year
        FROM tpb_members m JOIN issues i ON i.comicvine_id=m.issue_cv
        JOIN issues_files l ON l.issue_id=i.id JOIN files f ON f.id=l.file_id
        JOIN volumes v ON v.id=i.volume_id WHERE m.book_id=?
        AND NOT EXISTS(SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)
        ORDER BY m.position,f.id""", (book['id'],)).fetchall()


def _single_association(db, row):
    return ([r[0] for r in db.execute('SELECT issue_id FROM issues_files WHERE file_id=?',
                                      (row['file_id'],))] == [row['issue_id']]
            and not db.execute('SELECT 1 FROM volume_files WHERE file_id=?', (row['file_id'],)).fetchone()
            and not db.execute('SELECT 1 FROM tpb_publications WHERE path=?', (row['filepath'],)).fetchone())


@dataclass(frozen=True)
class RetainedFingerprint:
    path: Path
    root: Path
    version: list
    sha: str


def _unreadable_fingerprint(path, root, final):
    """Do not infer issue contents. Pin and hash an exclusive, local comic file.

    Fail closed for filesystem hazards and recognizable indexed collections,
    even if the normal archive inspector rejected one of their members.
    """
    if (path.suffix.lower() not in archive.SOURCE_SUFFIXES
            or path.stat().st_nlink != 1):
        raise ValueError('Unsupported filename or shared physical file')
    version = archive.stamp(path)
    if version[2] > archive.MAX_BYTES:
        raise ValueError('File exceeds the verification size limit')
    with archive._open_library_file(path, root) as handle:
        sha = archive.checksum(handle)
        if sha == final.sha:
            raise ValueError('File is another copy of the assembled TPB')
        try:
            with ZipFile(handle) as zipped:
                if any(Path(name).name.casefold() == archive.INDEX.casefold()
                       for name in zipped.namelist()):
                    raise ValueError('Indexed collection')
        except BadZipFile:
            # RAR/7z may have been rejected by the page reader because of
            # an unsupported sidecar. Check available headers for an index.
            handle.seek(0)
            magic = handle.read(8)
            handle.seek(0)
            if magic.startswith((archive.RAR4, archive.RAR5, archive.SEVEN_ZIP)):
                try:
                    from libarchive import stream_reader
                    from libarchive.exception import ArchiveError
                except ImportError:
                    pass
                else:
                    try:
                        with stream_reader(handle, filter_name='none') as incoming:
                            for n, member in enumerate(incoming, 1):
                                if n > archive.MAX_PAGES + 1000:
                                    raise ValueError('Too many archive members')
                                if Path(member.pathname).name.casefold() == archive.INDEX.casefold():
                                    raise ValueError('Indexed collection')
                    except ArchiveError:
                        # Contents remain unknown: require explicit approval.
                        pass
    if archive.stamp(path) != version:
        raise ValueError('File changed during review')
    return RetainedFingerprint(path, root, version, sha)


def _retained_review(db, book, final, row):
    path = Path(row['filepath'])
    cv = row['cv']
    info = dict(file_id=row['file_id'], comicvine_id=cv, filename=path.name,
                label=f"{row['series_title']} ({row['year'] or '–'}) #{row['issue_number']}",
                title=row['issue_title'] or '', status='blocked')
    if not _single_association(db, row):
        return dict(info, reason='Shared file', detail='Linked to another issue or a series-level file'), None
    try:
        own_folder, own_root = _folder(db, row['volume_id'])
        path.relative_to(own_folder)
        archive.stamp(path)
        if path.stat().st_nlink != 1:
            return dict(info, reason='Shared physical file'), None
    except (OSError, ValueError):
        return dict(info, reason='Unsafe file or outside its series folder'), None
    entry = final.entries[cv]
    b = [p['sha256'] for p in entry['pages']]
    info['tpb_pages'] = len(b)
    try:
        current = archive.inspect_source(path, own_root, cv=cv)
        if current.indexed:
            return dict(info, reason='Indexed collection'), None
    except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, TypeError, IndexError, SyntaxError) as exc:
        detail = str(exc)[:180] if type(exc) is ValueError else type(exc).__name__
        try:
            current = _unreadable_fingerprint(path, own_root, final)
        except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, TypeError, IndexError, SyntaxError) as failure:
            return dict(info, reason='Protected file',
                        detail=str(failure)[:180] if type(failure) is ValueError else type(failure).__name__), None
        status = 'unverified'
        info.update(reason='Individual archive could not be verified', detail=detail, individual_pages=None)
    else:
        a = [p['sha256'] for p in current.entries[cv]['pages']]
        status = 'identical' if a == b else 'different'
        info['individual_pages'] = len(a)
    # Bind the review to the native association, exact individual bytes/stat,
    # actual verified TPB/revision and the level of confirmation required.
    token = hashlib.sha256(json.dumps([book['id'],book['revision'],final.sha,
        row['file_id'],row['issue_id'],cv,row['filepath'],current.sha,current.version,status],
        separators=(',', ':')).encode()).hexdigest()
    return dict(info, status=status, token=token), current


def review_retained(db, book):
    final = _verified_publication(db, book)
    return [_retained_review(db, book, final, row)[0] for row in _retained_candidates(db, book)
            if Path(row['filepath']).exists() or Path(row['filepath']).is_symlink()]


def retire_confirmed(db, book, approvals, progress):
    """Retire only explicitly reviewed copies; never silently discard alternatives."""
    final = _verified_publication(db, book)
    candidates = {r['file_id']: r for r in _retained_candidates(db, book)}
    prepared = []
    # Review the entire selection before touching any source.
    for approval in approvals:
        row = candidates.get(approval['file_id'])
        if not row:
            raise ValueError('Issue file association changed; review again')
        info, current = _retained_review(db, book, final, row)
        if current is None or info.get('token') != approval['token']:
            raise ValueError('Issue file changed or is unsafe; review again')
        if info['status'] == 'unverified' and approval.get('allow_unverified') is not True:
            raise ValueError('Explicit approval of the unreadable individual copy is required')
        prepared.append((row, current))
    for index, (row, current) in enumerate(prepared, 1):
        db.execute('BEGIN IMMEDIATE')
        try:
            published = _manifest(db, book['id'])
            if (not published or not published['active'] or published['sha'] != final.sha
                    or published['path'] != str(final.path)
                    or not unchanged(final.path, final.version, final.sha)):
                raise ValueError('Published archive changed; remaining sources preserved')
            links = db.execute("""SELECT f.filepath,i.comicvine_id,i.volume_id FROM files f
                JOIN issues_files l ON l.file_id=f.id JOIN issues i ON i.id=l.issue_id
                JOIN tpb_members m ON m.issue_cv=i.comicvine_id JOIN tpb_books b ON b.id=m.book_id
                WHERE f.id=? AND i.id=? AND b.id=? AND b.revision=?""",
                (row['file_id'],row['issue_id'],book['id'],book['revision'])).fetchone()
            if (not links or tuple(links) != (row['filepath'],row['cv'],row['volume_id'])
                    or not _single_association(db, row)
                    or archive.stamp(current.path) != current.version
                    or current.path.stat().st_nlink != 1):
                raise ValueError('Issue file changed or became shared; review again')
            folder, root = _folder(db, row['volume_id'])
            current.path.relative_to(folder)
            if root != current.root:
                raise ValueError('Issue folder changed; review again')
            # Verify that native ownership will survive the removal even after
            # a library reimport replaced the old native associations.
            _bind(db, final.path, book['issues'])
            _remove(current.path, current.root, current.sha)
            db.execute('DELETE FROM issues_files WHERE file_id=? AND issue_id=?',
                       (row['file_id'],row['issue_id']))
            db.execute('DELETE FROM files WHERE id=?', (row['file_id'],))
            db.connection.commit()
        except BaseException:
            db.connection.rollback()
            raise
        progress(index)
    # Report skipped/blocked/unconfirmed files; never remove them on a replay.
    return len({r['file_id'] for r in _retained_candidates(db, book)
                if Path(r['filepath']).exists() or Path(r['filepath']).is_symlink()})


def _restore_name(entry, cv, number):
    name = entry.get('source_name', '')
    if (isinstance(name, str) and name not in ('', '.', '..')
            and Path(name).name == name and not re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
            and len(name.encode('utf-8')) <= 240):
        return Path(name).with_suffix('.cbz').name
    number = re.sub(r'[^0-9A-Za-z.\-]', '_', number)
    return f'Issue #{number} [CV{cv}].cbz'


def restore(db, book, source, private, recovered):
    key = book['id']
    row = _manifest(db, key)
    if not row:
        return  # Legacy private-only build has not retired native sources.
    # Require all destinations before writing anything; no issues disappear
    # if an imported cross-series archive has no corresponding local series.
    destinations = {}
    for cv in book['issues']:
        native = db.execute('SELECT volume_id,issue_number FROM issues WHERE comicvine_id=?',
                            (cv,)).fetchone()
        if not native:
            raise ValueError(f'Add the source series for issue CV{cv} before disassembling')
        folder, library = _folder(db, native[0])
        target = folder / _restore_name(source.entries[cv], cv, native[1])
        if any(target == other[0] for other in destinations.values()):
            raise ValueError('Two issues have the same original filename; resolve before disassembly')
        if (target.exists() or target.is_symlink()) and not _individual(target, library, cv, source.entries[cv]):
            raise ValueError('Destination already contains a different file: ' + target.name)
        destinations[cv] = (target, library)
    restored = {}
    for cv, (target, library) in destinations.items():
        entry = source.entries[cv]
        digest = recovered[cv]['sha']
        if target.exists() or target.is_symlink():
            current = _individual(target, library, cv, entry)
            if current is None:
                raise ValueError('Destination already contains a different file: ' + target.name)
        else:
            _copy(archive_path(private, source.sha, cv), private, target, library, digest)
            current = _individual(target, library, cv, entry)
            if current is None:
                raise ValueError('Restored issue did not pass verification')
        _bind(db, target, [cv])
        restored[cv] = dict(sha=current.sha, stamp=current.version, path=str(target))
    # Durable recovery journal before withdrawing the sole assembled file.
    db.execute('UPDATE tpb_builds SET recovered=? WHERE book_id=? AND revision=?',
               (json.dumps(restored), key, book['revision']))
    db.connection.commit()
    finish_restore(db, book, source.sha, private)
    return restored


def finish_restore(db, book, sha, private):
    key = book['id']
    row = _manifest(db, key)
    if not row or row['sha'] != sha:
        raise ValueError('Publication changed during disassembly')
    recovered = json.loads(db.execute('SELECT recovered FROM tpb_builds WHERE book_id=? AND revision=?',
                                     (key, book['revision'])).fetchone()[0])
    for cv in book['issues']:
        info = recovered.get(str(cv), {})
        if not info.get('path') or not unchanged(Path(info['path']), info['stamp'], info['sha']):
            raise ValueError('Restored issue missing or changed; TPB preserved')
    _, library = _root_for_book(db, book)
    if row['active']:
        _remove(Path(row['path']), library, row['sha'])
        db.execute('DELETE FROM files WHERE filepath=?', (row['path'],))
        db.execute('UPDATE tpb_publications SET active=0 WHERE book_id=?', (key,))
        db.connection.commit()
    # Staged issues are disposable only after every destination was verified.
    for cv in book['issues']:
        path = archive_path(private, sha, cv)
        if path.exists():
            current = archive.inspect_source(path, private, cv=cv)
            target = Path(recovered[str(cv)]['path'])
            if not _individual(target, target.parent, cv, current.entries[cv]):
                raise ValueError('Staged issue differs from restored file; preserved')
            _remove(path, private, current.sha)
    _remove(archive_path(private, sha), private, sha)


def managed_paths(db):
    return {r[0] for r in db.execute('SELECT path FROM tpb_publications WHERE active=1')}


def indexed_collection(path):
    """Do not send reversible local collections to filename-based native import."""
    path = Path(path)
    if path.suffix.casefold() != '.cbz' or path.is_symlink():
        return False
    try:
        if not path.is_file() or path.stat().st_size > archive.MAX_BYTES:
            return False
        with ZipFile(path) as z:
            return archive.INDEX in z.namelist()
    except (OSError, BadZipFile, ValueError):
        return False


def native_bindings(db, volume_id):
    """Registered TPBs may cover issues in a different series folder."""
    result = {}
    rows = db.execute("""SELECT p.path,p.sha,p.stamp,i.id
        FROM tpb_publications p JOIN tpb_members m ON p.book_id=m.book_id
        JOIN issues i ON i.comicvine_id=m.issue_cv
        WHERE p.active=1 AND i.volume_id=?""", (volume_id,)).fetchall()
    verified = {}
    for path, sha, stamp, issue in rows:
        if path not in verified:
            verified[path] = unchanged(Path(path), json.loads(stamp), sha)
        if verified[path]:
            result.setdefault(path, []).append(issue)
    return result


def hidden_collected_volumes(db):
    """Hide fully collected tiny companion series, never delete metadata or files."""
    candidates = db.execute("""SELECT v.id FROM volumes v JOIN issues i ON i.volume_id=v.id
        WHERE NOT EXISTS (SELECT 1 FROM tpb_books b WHERE b.series_cv=v.comicvine_id)
        GROUP BY v.id HAVING COUNT(*) BETWEEN 1 AND 2
            OR (v.monitored = 0 AND SUM(i.monitored) = 0)""").fetchall()
    hidden, verified = set(), {}
    for (vid,) in candidates:
        rows = db.execute("""SELECT i.id,p.path,p.sha,p.stamp FROM issues i
            JOIN volumes v ON v.id=i.volume_id JOIN tpb_members m ON m.issue_cv=i.comicvine_id
            JOIN tpb_books b ON b.id=m.book_id AND b.series_cv<>v.comicvine_id
            JOIN tpb_publications p ON p.book_id=b.id AND p.active=1
            WHERE i.volume_id=?""", (vid,)).fetchall()
        covered, published = set(), set()
        for iid, path, sha, stamp in rows:
            if path not in verified:
                try:
                    verified[path] = unchanged(Path(path), json.loads(stamp), sha)
                except (ValueError, TypeError):
                    verified[path] = False
            if verified[path]:
                covered.add(iid)
                published.add(path)
        required = {r[0] for r in db.execute('SELECT id FROM issues WHERE volume_id=?', (vid,))}
        if covered != required:
            # A longer run that nobody follows, present only through one or two
            # issues borrowed by another series' TPB, is also just a companion.
            followed = db.execute("""SELECT 1 FROM volumes v WHERE v.id=? AND
                (v.monitored OR EXISTS (SELECT 1 FROM issues i
                    WHERE i.volume_id=v.id AND i.monitored))""", (vid,)).fetchone()
            if followed or not 1 <= len(covered) <= 2:
                continue
        files = db.execute("""SELECT f.filepath FROM files f JOIN issues_files m ON m.file_id=f.id
            JOIN issues i ON i.id=m.issue_id WHERE i.volume_id=?
            UNION SELECT f.filepath FROM files f JOIN volume_files m ON m.file_id=f.id WHERE m.volume_id=?""",
                           (vid, vid)).fetchall()
        # Keep any independent file (including unknown or alternate editions).
        if any(path not in published and (Path(path).exists() or Path(path).is_symlink()) for (path,) in files):
            continue
        hidden.add(vid)
    # Native ComicVine also has separate collected-edition runs. Hide an
    # accidental duplicate only when every surviving associated file is the
    # exact, verified publication of its same-title/year native parent.
    # No deletion, no name-only matching, and no hiding independent editions.
    aliases = db.execute("""SELECT v.id,v.title,v.year,v.folder,v.special_version FROM volumes v
        WHERE NOT EXISTS (SELECT 1 FROM tpb_books b WHERE b.series_cv=v.comicvine_id)
        AND EXISTS (SELECT 1 FROM volumes parent JOIN tpb_books b ON b.series_cv=parent.comicvine_id
            JOIN tpb_publications p ON p.book_id=b.id AND p.active=1
            WHERE parent.id<>v.id AND parent.title=v.title COLLATE NOCASE AND parent.year=v.year)
        """).fetchall()
    for vid, title, year, folder, special in aliases:
        if vid in hidden:
            continue
        paths = {r[0] for r in db.execute("""SELECT f.filepath FROM files f
            JOIN issues_files m ON m.file_id=f.id JOIN issues i ON i.id=m.issue_id
            WHERE i.volume_id=? UNION SELECT f.filepath FROM files f
            JOIN volume_files m ON m.file_id=f.id WHERE m.volume_id=?""", (vid, vid))}
        if any(Path(p).is_symlink() for p in paths):
            continue
        paths = {p for p in paths if Path(p).is_file()}
        confirmed = set()
        same_folder = False
        for path, sha, stamp in db.execute("""SELECT p.path,p.sha,p.stamp FROM tpb_publications p
            JOIN tpb_books b ON p.book_id=b.id JOIN volumes v ON v.comicvine_id=b.series_cv
            WHERE p.active=1 AND v.id<>? AND v.title=? COLLATE NOCASE AND v.year=?""", (vid,title,year)):
            if path not in verified:
                verified[path] = unchanged(Path(path), json.loads(stamp), sha)
            if not verified[path]:
                continue
            same_folder |= bool(folder and Path(path).parent == Path(folder))
            if path in paths:
                confirmed.add(path)
            # A byte-for-byte duplicate at a different path is still the same
            # verified edition. Keep it physically intact; hide the alias only.
            for candidate in paths - confirmed:
                if indexed_collection(candidate) and unchanged(Path(candidate), json.loads(stamp), sha):
                    confirmed.add(candidate)
        if (paths and confirmed == paths) or (not paths and same_folder and
                special in ('tpb','hard-cover','volume-as-issue','omnibus')):
            hidden.add(vid)
    return hidden
