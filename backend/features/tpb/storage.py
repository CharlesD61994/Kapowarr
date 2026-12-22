"""Locate verified library TPBs and legacy private artifacts."""

from collections import OrderedDict
import json
import os
import re
from pathlib import Path
from threading import Lock
from time import monotonic

from backend.base.logging import LOGGER
from backend.features.tpb.archive import MAX_BYTES, _open_library_file, checksum, stamp

_verified = OrderedDict()
_verify_lock = Lock()
_hash_lock = Lock()


def _store():
    """Where confirmed signatures survive a restart, next to the database."""
    from backend.internals.db import DBConnection
    file = DBConnection.default_file
    return Path(file).parent / 'tpb-verified.json' if file else None


def _saved():
    try:
        data = json.loads(_store().read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (AttributeError, OSError, ValueError):
        return {}


def _save(path, current, sha):
    store = _store()
    if store is None:
        return
    data = _saved()
    data.pop(str(path), None)
    data[str(path)] = [list(current), sha]
    try:
        partial = store.with_suffix('.partial')
        partial.write_text(json.dumps(dict(list(data.items())[-2000:])), encoding='utf-8')
        os.replace(partial, store)
    except OSError:
        LOGGER.warning('Could not remember a verified TPB signature')


def db_path(db):
    return db.execute('PRAGMA database_list').fetchone()[2]


def private_root(db):
    location = db_path(db)
    if not location:
        raise ValueError('Assembly requires a persistent database')
    root = Path(location).parent / 'tpb'
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError('Unsafe staging directory')
    for row in db.execute('SELECT folder FROM root_folders'):
        library = Path(row[0]).resolve()
        if root == library or library in root.parents or root in library.parents:
            raise ValueError('TPB storage overlaps a library root')
    return root


def archive_path(root, sha, cv=None):
    if not re.fullmatch('[0-9a-f]{64}', sha):
        raise ValueError('Invalid artifact identifier')
    return root / (sha + (f'-{int(cv)}' if cv is not None else '') + '.cbz')


def unchanged(path, version, sha):
    """The stat signature is a fast path, not a persistent content identity.

    Docker's recursive chown on startup changes ctime even for unchanged files.
    Confirm changed signatures by hashing the pinned file, once per signature.
    Never recover ownership from a filename alone.
    """
    try:
        current = stamp(path)
        if current == version:
            return True
        if current[2] != version[2] or current[2] > MAX_BYTES:
            return False
        key = (str(path), tuple(current), sha)
        with _verify_lock:
            if key in _verified:
                return _verified[key]
        # One hash at a time: parallel page requests wait instead of reading
        # the same large file twice.
        with _hash_lock:
            with _verify_lock:
                if key in _verified:
                    return _verified[key]
            valid = _saved().get(str(path)) == [list(current), sha]
            if not valid:
                started = monotonic()
                with _open_library_file(path, path.parent) as handle:
                    valid = checksum(handle) == sha
                if stamp(path) != current:
                    return False
                LOGGER.info(f'Verified TPB file {path.name} in {monotonic() - started:.1f}s')
                if valid:
                    _save(path, current, sha)
            with _verify_lock:
                _verified[key] = valid
                while len(_verified) > 512:
                    _verified.popitem(last=False)
        return valid
    except (OSError, RuntimeError, ValueError, TypeError, IndexError):
        return False


def locate(db, sha, root=None):
    root = root or private_root(db)
    rows = db.execute('SELECT path,stamp FROM tpb_publications WHERE sha=? AND active=1', (sha,)).fetchall()
    for row in rows:
        path = Path(row[0])
        if unchanged(path, json.loads(row[1]), sha):
            return path
    legacy = archive_path(root, sha)
    return legacy if legacy.exists() or not rows else Path(rows[0][0])


def recovered_path(root, sha, cv, info):
    return Path(info['path']) if info.get('path') else archive_path(root, sha, cv)


def memberships(db, ids):
    """A stored definition alone is never proof of ownership (Pullbox ownership.py)."""
    found, checked = {}, {}
    root = None
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        marks = ','.join('?' for _ in batch)
        rows = db.execute(f"""
            SELECT p.issue_cv, a.book_id, a.sha, a.stamp
            FROM tpb_parts p JOIN tpb_builds a USING(book_id,revision)
            WHERE p.issue_cv IN ({marks}) ORDER BY p.book_id, p.revision DESC
        """, batch).fetchall()
        if rows and root is None:
            try:
                root = private_root(db)
            except (ValueError, OSError, RuntimeError):
                return {}
        for cv, key, sha, version in rows:
            if sha not in checked:
                checked[sha] = unchanged(locate(db, sha, root), json.loads(version), sha)
            if checked[sha]:
                found.setdefault(cv, {})[sha] = key
    return found


def jobs(db, series_cv):
    result = {}
    for row in db.execute("""
        SELECT j.* FROM tpb_jobs j JOIN tpb_books b ON b.id=j.book_id
        WHERE b.series_cv=? AND b.revision=j.revision
    """, (series_cv,)):
        job = dict(row)
        job.pop('staged')
        job['checks'] = json.loads(job['checks'])
        result[job['book_id']] = job
    return result


def builds(db, series_cv):
    result = {}
    rows = db.execute("""
        SELECT a.* FROM tpb_builds a JOIN tpb_books b ON b.id=a.book_id
        WHERE b.series_cv=? AND b.revision=a.revision
    """, (series_cv,)).fetchall()
    if rows:
        root = private_root(db)
        for row in rows:
            sha = row['sha']
            result[row['book_id']] = dict(
                sha256=sha, verified=unchanged(locate(db, sha, root), json.loads(row['stamp']), sha),
                recovered=[int(cv) for cv, info in json.loads(row['recovered']).items()
                           if unchanged(recovered_path(root, sha, cv, info), info['stamp'], info['sha'])])
            build = result[row['book_id']]
            publication = db.execute('SELECT * FROM tpb_publications WHERE book_id=? AND active=1',
                                     (row['book_id'],)).fetchone()
            build['published'] = bool(publication and publication['sha'] == sha and
                                      unchanged(Path(publication['path']), json.loads(publication['stamp']), sha))
            if build['published']:
                build['needs_finalization'] = archive_path(root, sha).exists() or bool(db.execute(
                    'SELECT 1 FROM tpb_originals WHERE book_id=?', (row['book_id'],)).fetchone())
                build['retained'] = sum(Path(r[0]).is_file() for r in db.execute(
                    '''SELECT DISTINCT f.filepath FROM tpb_members m
                       JOIN tpb_books b ON b.id=m.book_id
                       JOIN issues i ON i.comicvine_id=m.issue_cv
                       JOIN volumes v ON v.id=i.volume_id
                       JOIN issues_files l ON l.issue_id=i.id JOIN files f ON f.id=l.file_id
                       WHERE m.book_id=? AND NOT EXISTS
                           (SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)''',
                    (row['book_id'],)).fetchall())
            if not build['verified']:
                path = locate(db, sha, root)
                build['problem'] = ('Archive missing' if not path.exists() and not path.is_symlink()
                                    else 'Archive checksum changed or file is unsafe')
    return result

