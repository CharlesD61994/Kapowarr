"""Persistent, single-writer TPB operations outside Kapowarr's task handler.

Adapted from Pullbox worker.py, ownership.py and archive.py (Adam and
contributors, GPL-3.0-or-later). See docs/tpb/PORTING_MAP.md.
"""

import json
import logging
import re
import sqlite3
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from zipfile import BadZipFile

from backend.features.tpb import archive, publication, komga
from backend.features.tpb.books import Conflict, positive, read_books
from backend.features.tpb.covers import get_cover
from backend.features.tpb.library import resolve, source_root
from backend.features.tpb.service import _series
from backend.features.tpb.storage import (archive_path, builds, db_path, memberships,
                                          private_root, unchanged, locate, recovered_path)

_guard = Lock()
_running = set()
log = logging.getLogger(__name__)


def enqueue(db, volume_id, book_id, action, approvals=None):
    if action == 'retire':
        if (not isinstance(approvals, list) or not 1 <= len(approvals) <= 500
                or any(not isinstance(a, dict) or set(a) not in ({'file_id','token'},{'file_id','token','allow_unverified'})
                       or ('allow_unverified' in a and a['allow_unverified'] is not True)
                       or type(a['file_id']) is not int or a['file_id'] <= 0
                       or not isinstance(a['token'], str) or not re.fullmatch('[0-9a-f]{64}',a['token'])
                       for a in approvals)
                or len({a['file_id'] for a in approvals}) != len(approvals)):
            raise ValueError('Review and confirm individual issue files first')
    if action not in ('check', 'assemble', 'disassemble', 'publish', 'retire') or (
            book_id is None and action != 'assemble'):
        raise ValueError('Unknown TPB action')
    if book_id is not None:
        positive(book_id)
    path = db_path(db)
    db.execute('SAVEPOINT tpb_enqueue')
    try:
        db.execute('UPDATE tpb_jobs SET status=status WHERE 0')
        books = read_books(db, _series(db, volume_id), book_id)
        if not books:
            raise LookupError('No TPBs found')
        queued = []
        skipped = []
        artifacts = builds(db, books[0]['series_cv']) if book_id is None else {}
        for book in books:
            key, rev = book['id'], book['revision']
            if db.execute("""
                SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')
            """, (key,)).fetchone():
                if book_id is not None:
                    raise Conflict('TPB operation already in progress')
                continue
            if action in ('disassemble','publish','retire') and not db.execute("""
                SELECT 1 FROM tpb_builds WHERE book_id=? AND revision=?
            """, (key, rev)).fetchone():
                raise Conflict('No verified assembly to restore')
            if action == 'assemble':
                row = db.execute('SELECT metadata FROM tpb_details WHERE book_id=?', (key,)).fetchone()
                meta = json.loads(row[0]) if row else {}
                built = artifacts.get(key, {})
                if meta.get('missing_extras'):
                    reason = 'Review and confirm every extra issue and its reading order before assembly'
                elif meta.get('confidence') == 'estimated':
                    reason = 'Review estimated boundaries before assembly'
                elif built.get('verified') and built.get('published') and len(built['recovered']) != len(book['issues']):
                    reason = 'Already assembled'
                elif not all(v['owned'] for v in resolve(db, book['issues']).values()):
                    reason = 'Missing local issues'
                else:
                    reason = None
                if reason:
                    if book_id is not None:
                        raise Conflict(reason)
                    skipped.append(dict(id=key, title=book['title'], reason=reason))
                    continue
            db.execute('DELETE FROM tpb_cover_updates WHERE book_id=?', (key,))
            db.execute("""
                INSERT OR REPLACE INTO tpb_jobs(book_id, revision, action, status, total, checks)
                VALUES (?, ?, ?, 'queued', ?, ?)
            """, (key, rev, action, len(approvals) if action == 'retire' else len(book['issues']),
                  json.dumps(approvals) if action == 'retire' else '[]'))
            queued.append(key)
    except BaseException:
        db.execute('ROLLBACK TO tpb_enqueue')
        raise
    finally:
        db.execute('RELEASE tpb_enqueue')
    db.connection.commit()
    if queued:
        _start(path)
    return {'queued': queued, 'skipped': skipped} if book_id is None else {'queued': queued}


def resume(db):
    """Called once during application startup, before accepting requests."""
    db.execute("UPDATE tpb_jobs SET status='queued', progress=0 WHERE status='running'")
    db.connection.commit()
    if db.execute("SELECT 1 FROM tpb_jobs WHERE status='queued'").fetchone():
        _start(db_path(db))


def _start(path):
    with _guard:
        if path not in _running:
            _running.add(path)
            Thread(target=_drain, args=(path,), name='tpb-worker', daemon=True).start()


def _persist(db, sql, params=()):
    """Job state must not be lost because another writer holds the database:
    a job left 'running' blocks its book until the next restart.
    """
    delay = 1
    while True:
        try:
            return db.execute(sql, params)
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc) and 'busy' not in str(exc):
                raise
            log.warning('Database busy; retrying TPB job update in %ss', delay)
            sleep(delay)
            delay = min(delay * 2, 30)


def _drain(path):
    con = None
    try:
        con = sqlite3.connect(path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        db = con.cursor()
        db.execute('PRAGMA foreign_keys=ON')
        while True:
            with _guard:
                row = _persist(db, """
                    SELECT * FROM tpb_jobs WHERE status='queued' ORDER BY book_id LIMIT 1
                """).fetchone()
                if not row:
                    _running.remove(path)
                    return
            key = row['book_id']
            _persist(db, "UPDATE tpb_jobs SET status='running' WHERE book_id=?", (key,))
            try:
                _execute(db, row)
            except Exception as exc:
                log.exception('TPB operation failed for book %s', key)
                message = str(exc) if type(exc) is ValueError else 'Archive operation failed'
                if con.in_transaction:
                    con.rollback()
                _persist(db, "UPDATE tpb_jobs SET status='failed', error=? WHERE book_id=?",
                           (message[:200], key))
            else:
                if row['action'] != 'check':
                    try:
                        komga.mark_changed(db, key)
                    except Exception:
                        log.exception('Could not queue Komga synchronization for book %s', key)
                _persist(db, """
                    UPDATE tpb_jobs SET status='done', progress=total, staged=NULL
                    WHERE book_id=? AND status='running'
                """, (key,))
                if row['action'] != 'check':
                    try:
                        komga.sync(db, scan_only=True)
                    except Exception:
                        log.exception('Komga scan request failed for book %s', key)
    except BaseException:
        with _guard:
            _running.discard(path)
        raise
    finally:
        if con is not None:
            con.close()


def _select_sources(db, root, ids, progress):
    """Prefer a unique individual file, then an indexed shared or private CBZ."""
    items = resolve(db, ids)
    registered = memberships(db, ids)
    files = {}
    ids_by_file = list({fid for item in items.values()
                        for fid in item['file_ids'] + item['shared_file_ids']})
    for offset in range(0, len(ids_by_file), 500):
        batch = ids_by_file[offset:offset + 500]
        marks = ','.join('?' for _ in batch)
        for row in db.execute(f"""
            SELECT f.id, i.comicvine_id, f.filepath, r.folder FROM files f
            JOIN issues_files m ON f.id=m.file_id JOIN issues i ON i.id=m.issue_id
            JOIN volumes v ON v.id=i.volume_id JOIN root_folders r ON r.id=v.root_folder
            WHERE f.id IN ({marks})
        """, batch):
            files[row[0], row[1]] = (Path(row[2]), Path(row[3]))

    cache, selected, refs, checks = {}, [], [], []
    for index, cv in enumerate(ids, 1):
        item = items[cv]
        result = dict(comicvine_id=cv, owned=item['owned'], usable=False,
                      reason='No usable local file')
        candidates = []
        for fid in item['file_ids'] + item['shared_file_ids']:
            path, folder = files[fid, cv]
            shared = fid in item['shared_file_ids']
            allowed = source_root(db, fid, str(path), str(folder), shared)
            if allowed:
                candidates.append((path, Path(allowed), None if shared else cv, None))
        for sha in registered.get(cv, {}):
            path = locate(db, sha, root)
            candidates.append((path, path.parent, None, sha))
        sources = []
        for path, folder, individual, expected in candidates:
            if sources and (individual is None or sources[0].indexed):
                break
            try:
                cache_key = (path, folder, individual, expected)
                if cache_key not in cache:
                    cache[cache_key] = archive.inspect_source(path, folder, individual, expected)
                source = cache[cache_key]
                if cv not in source.entries:
                    raise ValueError('ComicVine ID missing from verified index')
                sources.append(source)
            except (ValueError, BadZipFile, OSError, KeyError, IndexError, TypeError,
                    RuntimeError, SyntaxError) as exc:
                result['reason'] = str(exc)[:150] if type(exc) is ValueError else \
                    'Unreadable comic file, download the issue again'
        if len(sources) > 1 and not any(s.indexed for s in sources):
            # Copies with the same pages in the same order are not a choice.
            # Publication retires the extra copy once the TPB is verified.
            pages = {tuple(p['sha256'] for p in s.entries[cv]['pages']) for s in sources}
            if len(pages) == 1:
                sources = sources[:1]
        if len(sources) == 1:
            source = sources[0]
            selected.append(source)
            result.update(usable=True, reason='Indexed pages' if source.indexed else 'Individual ' + source.path.suffix.lstrip('.').upper())
            if item['issue_id'] is None:
                refs.append(_source_ref(source, cv, item))
            else:
                refs.append(dict(comicvine_id=cv, issue_id=item['issue_id'],
                                 series_id=item['volume_id'], number=item['number'],
                                 series_name=item['series_name'], year=item['year'],
                                 kind=item['kind']))
        elif sources:
            result['reason'] = 'Two different files: open Details, then Files, and delete one'
        checks.append(result)
        progress(index)
    seen = {}
    for source, result in zip(selected, [c for c in checks if c['usable']]):
        identity = tuple(source.version[:2])
        if not source.indexed and identity in seen:
            for check in (seen[identity], result):
                check.update(usable=False, reason='Same unindexed file for several issues')
        seen[identity] = result
    return selected, refs, checks


def _source_ref(source, cv, item):
    # Pullbox's native database IDs are unrelated to Kapowarr's IDs.
    # Rebuild from stable ComicVine identity plus the current local metadata.
    entry = source.entries[cv]
    native = entry.get('kapowarr') or {}
    ref = entry['ref']
    return dict(comicvine_id=cv, issue_id=item.get('issue_id'),
                series_id=item.get('volume_id'), number=item.get('number') or ref.get('number') or str(cv),
                series_name=item.get('series_name') or ref.get('series_name') or native.get('series_name') or 'ComicVine',
                year=item.get('year') or native.get('year'), kind=item.get('kind') or native.get('kind') or 'issue')


def _register(db, job, source, ids):
    key, rev = job['book_id'], job['revision']
    if list(source.entries) != ids or archive.stamp(source.path) != source.version:
        raise ValueError('Published index differs from the book')
    db.execute('SAVEPOINT tpb_register')
    try:
        db.execute("""
            INSERT INTO tpb_builds(book_id, revision, sha, stamp) VALUES (?, ?, ?, ?)
            ON CONFLICT(book_id, revision) DO UPDATE SET
                stamp=excluded.stamp, sha=excluded.sha,
                recovered=CASE WHEN tpb_builds.sha=excluded.sha THEN tpb_builds.recovered ELSE '{}' END
        """, (key, rev, source.sha, json.dumps(source.version)))
        db.executemany("""
            INSERT OR IGNORE INTO tpb_parts(book_id, revision, issue_cv) VALUES (?, ?, ?)
        """, ((key, rev, cv) for cv in ids))
    except BaseException:
        db.execute('ROLLBACK TO tpb_register')
        raise
    finally:
        db.execute('RELEASE tpb_register')


def _update_cover(db, job, root, series, book, ids, progress):
    """Rebuild only from the verified assembled CBZ, preserving issue bytes.

    Keep the old revision and its file accessible until the new file and index
    have been completely checked. An interruption can replay the deterministic
    archive build from the old revision.
    """
    key, rev = job['book_id'], job['revision']
    candidate = db.execute("""SELECT u.*, a.data FROM tpb_cover_updates u
                              JOIN tpb_cover_assets a ON a.sha=u.sha
                              WHERE u.book_id=? AND u.revision=?""", (key, rev)).fetchone()
    current = db.execute('SELECT sha FROM tpb_builds WHERE book_id=? AND revision=?', (key, rev)).fetchone()
    if not candidate or not current:
        raise ValueError('Cover update or assembled source is missing')
    from hashlib import sha256
    if sha256(candidate['data']).hexdigest() != candidate['sha']:
        raise ValueError('Selected cover is corrupt')
    previous_path = locate(db, current['sha'], root)
    previous = archive.inspect_source(previous_path, previous_path.parent, expected=current['sha'])
    if list(previous.entries) != ids:
        raise ValueError('Existing archive does not match the current boundaries')
    book = dict(book, isbn=candidate['isbn'])
    items = resolve(db, ids)
    refs = [_source_ref(previous, cv, items[cv]) for cv in ids]
    sha = archive.assemble(root, series, book, [previous] * len(ids), refs, progress,
                           lambda _sha: None, candidate['data'])
    path = locate(db, sha, root)
    source = archive.inspect_source(path, path.parent, expected=sha)
    if list(source.entries) != ids or any(
            [p['sha256'] for p in source.entries[cv]['pages']] !=
            [p['sha256'] for p in previous.entries[cv]['pages']] or
            source.entries[cv]['comicinfo'] != previous.entries[cv]['comicinfo'] for cv in ids):
        raise ValueError('Cover replacement would change the original issue pages')
    db.execute('SAVEPOINT tpb_cover_publish')
    try:
        db.execute('UPDATE tpb_books SET revision=revision+1,isbn=? WHERE id=? AND revision=?',
                   (candidate['isbn'], key, rev))
        if db.rowcount != 1:
            raise ValueError('Book changed during cover replacement')
        db.execute("""INSERT INTO tpb_covers(book_id,revision,isbn,sha,width,height,source)
                      VALUES (?,?,?,?,?,?,?)""",
                   (key, rev+1, candidate['isbn'], candidate['sha'], candidate['width'],
                    candidate['height'], candidate['source']))
        _register(db, dict(book_id=key, revision=rev+1), source, ids)
        db.execute('DELETE FROM tpb_cover_updates WHERE book_id=?', (key,))
        db.execute("""UPDATE tpb_jobs SET revision=?,status='running',progress=total,staged=NULL
                      WHERE book_id=? AND revision=? AND action='cover' AND status='running'""",
                   (rev+1, key, rev))
        if db.rowcount != 1:
            raise ValueError('Cover update job changed')
    except BaseException:
        db.execute('ROLLBACK TO tpb_cover_publish')
        raise
    finally:
        db.execute('RELEASE tpb_cover_publish')


def _execute(db, job):
    key, rev, action = job['book_id'], job['revision'], job['action']
    row = db.execute("""
        SELECT b.series_cv, v.title, d.metadata FROM tpb_books b
        JOIN volumes v ON v.comicvine_id=b.series_cv
        LEFT JOIN tpb_details d ON d.book_id=b.id
        WHERE b.id=? AND b.revision=?
    """, (key, rev)).fetchone()
    if not row:
        raise ValueError('Book or parent series changed')
    book = read_books(db, row[0], key)[0]
    book.update(json.loads(row[2] or '{}'))
    ids = book['issues']
    root = private_root(db)

    def progress(count):
        db.execute('UPDATE tpb_jobs SET progress=? WHERE book_id=?', (count, key))

    def staged(sha):
        if build and build[0] != sha and not repairing:
            raise ValueError('Rebuilt archive differs from the registered TPB')
        # Native scans can run while we read. Check identity, links and shared
        # status once more before publishing an individual source as one issue.
        current = resolve(db, ids)
        for cv, source, ref in zip(ids, sources, refs):
            if source.indexed:
                continue
            file_row = db.execute('SELECT id FROM files WHERE filepath=?',
                                  (str(source.path),)).fetchone()
            if (not file_row or file_row[0] not in current[cv]['file_ids']
                    or current[cv]['issue_id'] != ref['issue_id']
                    or current[cv]['volume_id'] != ref['series_id']):
                raise ValueError('Native issue associations changed during assembly')
        db.execute('UPDATE tpb_jobs SET staged=? WHERE book_id=?', (sha, key))

    if action == 'assemble' and book.get('missing_extras'):
        raise ValueError('Confirm every extra issue and its reading order before assembly')
    if action != 'check':
        root.mkdir(mode=0o700, exist_ok=True)
        archive.fsync_directory(root.parent)
        # A single TPB writer owns this private namespace, also after restart.
        for path in root.glob('.kapowarr-tpb-*.partial'):
            if re.fullmatch(r'\.kapowarr-tpb-[0-9a-f]{32}\.partial', path.name) and not path.is_symlink():
                path.unlink()
    if action == 'retire':
        try:
            remaining = publication.retire_confirmed(db, book, json.loads(job['checks']), progress)
        except Exception:
            # A later candidate can fail after an earlier one was removed.
            # Queue Komga reconciliation even for that partially completed job.
            if db.execute('SELECT progress FROM tpb_jobs WHERE book_id=?', (key,)).fetchone()[0]:
                try:
                    komga.mark_changed(db, key)
                except Exception:
                    log.exception('Could not queue Komga synchronization for book %s', key)
            raise
        db.execute("UPDATE tpb_jobs SET checks='[]',error=? WHERE book_id=?",
                   (f'TPB verified; {remaining} unconfirmed or protected file(s) retained' if remaining else None, key))
        return
    if action == 'import':
        from backend.features.tpb.migration import adopt
        adopt(db, job, book, root, progress)
        return
    if action == 'cover':
        if db.execute('SELECT 1 FROM tpb_cover_updates WHERE book_id=?', (key,)).fetchone():
            _update_cover(db, job, root, row[1], book, ids, progress)
        current = db.execute('SELECT revision FROM tpb_books WHERE id=?', (key,)).fetchone()[0]
        new_sha = db.execute('SELECT sha FROM tpb_builds WHERE book_id=? AND revision=?', (key,current)).fetchone()[0]
        path = locate(db,new_sha,root)
        source = archive.inspect_source(path, path.parent, expected=new_sha)
        publication.publish(db, book, source, root)
        return
    build = db.execute('SELECT sha,stamp FROM tpb_builds WHERE book_id=? AND revision=?',
                       (key, rev)).fetchone()
    sha = build[0] if build else job['staged']
    if action == 'disassemble' and build:
        published = db.execute('SELECT * FROM tpb_publications WHERE book_id=?', (key,)).fetchone()
        info = json.loads(db.execute('SELECT recovered FROM tpb_builds WHERE book_id=? AND revision=?', (key,rev)).fetchone()[0])
        if published and len(info) == len(ids) and all(
                info.get(str(cv), {}).get('path') and unchanged(recovered_path(root, sha, cv, info[str(cv)]), info[str(cv)]['stamp'], info[str(cv)]['sha'])
                for cv in ids):
            publication.finish_restore(db, book, sha, root)
            return
    repairing = bool(action == 'assemble' and build and
                     not unchanged(locate(db, sha, root), json.loads(build[1]), sha))
    if action == 'check' or not sha or repairing:
        if book.get('confidence') == 'estimated':
            raise ValueError('Review estimated boundaries before assembly')
        sources, refs, checks = _select_sources(
            db, root, ids, progress if action == 'check' else lambda i: None)
        db.execute('UPDATE tpb_jobs SET checks=? WHERE book_id=?', (json.dumps(checks), key))
        if not all(c['usable'] for c in checks):
            raise ValueError('Some issues have no usable source')
        if action == 'check':
            return
        cover = get_cover(db, key, rev, book['isbn'])
        if repairing:
            sha = archive.assemble(root, row[1], book, sources, refs, progress, staged, cover, repair_sha=build[0])
        else:
            sha = archive.assemble(root, row[1], book, sources, refs, progress, staged, cover)

    # A completed file alone does not establish ownership. Replay this verification
    # if the process stopped between durable install and database registration.
    try:
        path = locate(db, sha, root)
        source = archive.inspect_source(path, path.parent, expected=sha)
    except (OSError, ValueError, BadZipFile) as exc:
        raise ValueError('Archive missing or damaged. Original files and existing archive were preserved.') from exc
    _register(db, job, source, ids)
    if action in ('assemble', 'publish'):
        if action == 'publish' and build and db.execute(
                "SELECT recovered FROM tpb_builds WHERE book_id=? AND revision=?", (key, rev)).fetchone()[0] != '{}':
            raise ValueError('Reassemble the disassembled TPB first')
        retained = publication.publish(db, book, source, root)
        if isinstance(retained, list) and retained:
            db.execute('UPDATE tpb_jobs SET error=? WHERE book_id=?',
                       ('TPB verified; originals retained: ' + '; '.join(retained)[:350], key))
    if action == 'assemble' and build:
        db.execute("UPDATE tpb_builds SET recovered='{}' WHERE book_id=? AND revision=?", (key, rev))
    if action == 'disassemble':
        recovered = {}
        for index, cv in enumerate(ids, 1):
            restored_sha = archive.recover_issue(root, source, cv)
            recovered[cv] = dict(sha=restored_sha, stamp=archive.stamp(archive_path(root, sha, cv)))
            progress(index)
        result = publication.restore(db, book, source, root, recovered)
        if isinstance(result, dict):
            recovered = result
        db.execute('UPDATE tpb_builds SET recovered=? WHERE book_id=? AND revision=?',
                   (json.dumps(recovered), key, rev))

