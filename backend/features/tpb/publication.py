"""Journaled, reversible publication of verified TPBs into the comic library.

Private originals are kept byte-for-byte outside every library root. Only an
exact, individually associated source proven by the index may be retired.
"""
import json
import os
import re
import shutil
from pathlib import Path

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


def publish(db, book, source, private, adopted=None):
    key = book['id']
    volume = db.execute('SELECT id FROM volumes WHERE comicvine_id=?', (book['series_cv'],)).fetchone()
    if not volume:
        raise ValueError('Parent series missing')
    folder, library = _folder(db, volume[0])
    row = _manifest(db, key)
    if row:
        path = Path(row['path'])
        path.relative_to(library)
    elif adopted:
        path = Path(adopted)
        path.relative_to(library)
    else:
        path = folder / _name(book)
    # A prior publication may be intentionally disassembled (active=0).
    # Reuse the same path, but never overwrite unrelated data.
    if row and row['sha'] != source.sha and path.exists() and not _same(path, library, source.sha):
        if not _same(path, library, row['sha']):
            raise ValueError('Published TPB changed; preserved')
        old = archive_path(private, row['sha'])
        if not _same(old, private, row['sha']):
            raise ValueError('Old private backup is missing; preserved published TPB')
        # Prepare verified replacement beside destination, atomically swap
        # only the known previous edition, then keep the old private version.
        with archive.temporary(path.parent) as (partial, out):
            with archive._open_library_file(source.path, private) as handle:
                shutil.copyfileobj(handle, out, 1024**2)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            if not _same(partial, library, source.sha) or not _same(path, library, row['sha']):
                raise ValueError('Cover publication changed during replacement')
            os.replace(partial, path)
            archive.fsync_directory(path.parent)
    else:
        _copy(source.path, private, path, library, source.sha)
    version = archive.stamp(path)
    db.execute("""INSERT INTO tpb_publications(book_id,path,sha,stamp,active)
                  VALUES (?,?,?,?,1) ON CONFLICT(book_id) DO UPDATE SET
                  path=excluded.path,sha=excluded.sha,stamp=excluded.stamp,active=1""",
               (key, str(path), source.sha, json.dumps(version)))
    fid = _bind(db, path, book['issues'])
    db.connection.commit()

    # Archive exact originals from the parent series only. Cross-series
    # originals remain in their own shelves; do not remove a shared archive.
    backup_dir = private / 'originals'
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    if backup_dir.resolve(strict=True) != backup_dir:
        raise ValueError('Unsafe originals storage')
    for cv in book['issues']:
        entry = source.entries[cv]
        candidates = db.execute("""SELECT f.id,f.filepath,i.id,m.forced
             FROM issues i JOIN issues_files m ON i.id=m.issue_id
             JOIN files f ON f.id=m.file_id
             WHERE i.comicvine_id=? AND i.volume_id=? AND f.id<>?
               AND NOT EXISTS(SELECT 1 FROM volume_files vf WHERE vf.file_id=f.id)
               AND NOT EXISTS(SELECT 1 FROM issues_files other
                              WHERE other.file_id=f.id AND other.issue_id<>i.id)
               AND NOT EXISTS(SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)
             """, (cv, volume[0], fid)).fetchall()
        for file_id, filename, issue_id, forced in candidates:
            original = Path(filename)
            try:
                original.relative_to(folder)
            except ValueError:
                continue
            if not original.exists() or original.is_symlink():
                continue
            recorded = db.execute('SELECT sha FROM tpb_originals WHERE book_id=? AND path=?',
                                  (key, filename)).fetchone()
            expected = entry.get('source_sha256')
            # A CBZ restored from an imported TPB can have different container
            # bytes; its exact digest was journaled when restored.
            if recorded and recorded[0] != expected:
                try:
                    current = archive.inspect_source(original, library, cv=cv, expected=recorded[0])
                except (OSError, ValueError, RuntimeError):
                    continue
                if ([p['sha256'] for p in current.entries[cv]['pages']] !=
                        [p['sha256'] for p in entry['pages']]):
                    continue
                expected = recorded[0]
            if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
                continue
            if not _same(original, library, expected):
                continue
            backup = backup_dir / expected
            _copy(original, library, backup, private, expected)
            db.execute("""INSERT OR IGNORE INTO tpb_originals(book_id,path,issue_cv,sha)
                          VALUES (?,?,?,?)""", (key, filename, cv, expected))
            db.connection.commit()
            # Recheck linkage after the copy and journal commit.
            associations = db.execute('SELECT issue_id FROM issues_files WHERE file_id=?',
                                      (file_id,)).fetchall()
            if [r[0] for r in associations] != [issue_id]:
                continue
            _remove(original, library, expected)
            db.execute('DELETE FROM issues_files WHERE file_id=? AND issue_id=?', (file_id, issue_id))
            db.execute("""DELETE FROM files WHERE id=? AND NOT EXISTS
                          (SELECT 1 FROM issues_files WHERE file_id=?) AND NOT EXISTS
                          (SELECT 1 FROM volume_files WHERE file_id=?)""", (file_id, file_id, file_id))
            db.connection.commit()


def restore(db, book, source, private, recovered):
    key = book['id']
    row = _manifest(db, key)
    if not row:
        return  # Legacy, private-only assembly never moved any native files.
    volume_id = db.execute('SELECT id FROM volumes WHERE comicvine_id=?',
                           (book['series_cv'],)).fetchone()[0]
    _, root = _folder(db, volume_id)
    # Restore actual original containers before removing the public collection.
    restored = set()
    for original in db.execute('SELECT * FROM tpb_originals WHERE book_id=?', (key,)).fetchall():
        if original['issue_cv'] not in book['issues']:
            continue
        path = Path(original['path'])
        path.relative_to(root)
        if path.parent.resolve() != path.parent:
            raise ValueError('Unsafe original folder')
        path.parent.mkdir(parents=True, exist_ok=True)
        _copy(private / 'originals' / original['sha'], private, path, root, original['sha'])
        _bind(db, path, [original['issue_cv']])
        restored.add(original['issue_cv'])
    for cv in book['issues']:
        if cv in restored:
            continue
        native = db.execute('SELECT volume_id,issue_number FROM issues WHERE comicvine_id=?', (cv,)).fetchone()
        if not native:
            continue
        folder, library = _folder(db, native[0])
        # A matching individual file in the correct series is already available.
        from backend.features.tpb.library import resolve
        item = resolve(db, [cv])[cv]
        rows = db.execute("""SELECT f.filepath,f.id FROM files f JOIN issues_files m ON f.id=m.file_id
                             JOIN issues i ON i.id=m.issue_id WHERE i.comicvine_id=?
                             AND NOT EXISTS(SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)""",
                          (cv,)).fetchall()
        if any(r[1] in item['file_ids'] and folder in Path(r[0]).parents for r in rows):
            continue
        number = re.sub(r'[^0-9A-Za-z.\-]', '_', native[1])
        target = folder / f'Issue #{number} [CV{cv}].cbz'
        digest = recovered[cv]['sha']
        _copy(archive_path(private, source.sha, cv), private, target, library, digest)
        _bind(db, target, [cv])
        if native[0] == volume_id:
            # Retire these precise reconstructed CBZs on a subsequent assembly.
            backup_dir = private / 'originals'
            backup_dir.mkdir(mode=0o700, exist_ok=True)
            _copy(target, library, backup_dir / digest, private, digest)
            db.execute('INSERT OR IGNORE INTO tpb_originals VALUES (?,?,?,?)',
                       (key, str(target), cv, digest))
    db.connection.commit()
    # The private assembled archive still exists and all recovered files
    # were verified before withdrawing the publicly visible TPB.
    _remove(Path(row['path']), root, row['sha'])
    db.execute('DELETE FROM files WHERE filepath=?', (row['path'],))
    db.execute('UPDATE tpb_publications SET active=0 WHERE book_id=?', (key,))
    db.connection.commit()


def managed_paths(db):
    return {r[0] for r in db.execute('SELECT path FROM tpb_publications WHERE active=1')}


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
