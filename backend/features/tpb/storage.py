"""Only registered, unchanged private TPBs can be reused as issue sources."""

import json
import re
from pathlib import Path

from backend.features.tpb.archive import stamp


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


def unchanged(path, version):
    try:
        return stamp(path) == version
    except (OSError, RuntimeError, ValueError):
        return False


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
                checked[sha] = unchanged(archive_path(root, sha), json.loads(version))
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
                sha256=sha, verified=unchanged(archive_path(root, sha), json.loads(row['stamp'])),
                recovered=[int(cv) for cv, info in json.loads(row['recovered']).items()
                           if unchanged(archive_path(root, sha, cv), info['stamp'])])
    return result
