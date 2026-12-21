"""Durable, library-scoped Komga reconciliation after TPB file changes."""
import logging
from pathlib import Path, PurePosixPath
from threading import Lock
from time import time
from urllib.parse import unquote, urlsplit

import requests

log = logging.getLogger(__name__)
_lock = Lock()


def valid_url(value):
    try:
        p = urlsplit(value)
        return bool(p.scheme in ('http', 'https') and p.hostname and not p.username
                    and not p.password and not p.query and not p.fragment and
                    not any(c.isspace() for c in value))
    except ValueError:
        return False


def config(db):
    d = dict(db.execute("SELECT key,value FROM config WHERE key LIKE 'komga_%'").fetchall())
    if not d.get('komga_sync_enabled') or not all(d.get('komga_' + k) for k in
                                                  ('base_url', 'api_key', 'library', 'local_root')):
        return None
    if not valid_url(d['komga_base_url']) or not Path(d['komga_local_root']).is_absolute():
        return None
    return d


def mark_changed(db, book_id):
    db.execute("""INSERT INTO tpb_komga_pending(volume_id,generation,last_scan,last_error)
        SELECT id,1,0,'' FROM volumes WHERE comicvine_id=(SELECT series_cv FROM tpb_books WHERE id=?)
        OR id IN (SELECT i.volume_id FROM issues i JOIN tpb_members m ON m.issue_cv=i.comicvine_id
                  WHERE m.book_id=?)
        ON CONFLICT(volume_id) DO UPDATE SET generation=generation+1,last_scan=0,last_error=''""",
               (book_id, book_id))
    db.connection.commit()


def mark_new_issue_files(db, volume_id):
    """Queue reconciliation when a later issue is imported into a collected series."""
    if not config(db):
        return
    db.execute("""INSERT INTO tpb_komga_pending(volume_id,generation,last_scan,last_error)
        SELECT v.id,1,0,'' FROM volumes v WHERE v.id=? AND EXISTS (
            SELECT 1 FROM tpb_books b JOIN tpb_publications p ON p.book_id=b.id
            WHERE p.active=1 AND b.series_cv=v.comicvine_id)
        ON CONFLICT(volume_id) DO UPDATE SET generation=generation+1,last_scan=0,last_error=''""",
               (volume_id,))
    # The native scan commits this with its file bindings.


def seed(db):
    for (book_id,) in db.execute('SELECT book_id FROM tpb_publications WHERE active=1').fetchall():
        mark_changed(db, book_id)


def has_pending(db):
    return bool(config(db) and db.execute('SELECT 1 FROM tpb_komga_pending LIMIT 1').fetchone())


def _relative(path, root):
    try:
        return Path(path).relative_to(root).as_posix()
    except (ValueError, TypeError):
        return None


def expected_numbers(db, volume_ids, root):
    """Only exact, present native files; never use list indexes or guess filenames."""
    result = {}
    for vid in volume_ids:
        for filepath, number, sort in db.execute("""SELECT f.filepath,i.issue_number,i.calculated_issue_number
            FROM issues i JOIN issues_files m ON m.issue_id=i.id JOIN files f ON f.id=m.file_id
            WHERE i.volume_id=? AND NOT EXISTS (SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)
            AND NOT EXISTS (SELECT 1 FROM issues_files other WHERE other.file_id=f.id AND other.issue_id<>i.id)
            AND NOT EXISTS (SELECT 1 FROM volume_files vf WHERE vf.file_id=f.id)""", (vid,)):
            relative = _relative(filepath, root)
            if relative and Path(filepath).is_file() and not Path(filepath).is_symlink() and sort is not None:
                result[relative] = {'number': str(number), 'numberSort': sort,
                                    'numberLock': True, 'numberSortLock': True}
        for filepath, volume, first, stamp, sha in db.execute("""SELECT p.path,b.volume,
            (SELECT MIN(i.calculated_issue_number) FROM tpb_members m JOIN issues i ON i.comicvine_id=m.issue_cv
             WHERE m.book_id=b.id AND i.volume_id=v.id),p.stamp,p.sha
            FROM tpb_publications p JOIN tpb_books b ON b.id=p.book_id
            JOIN volumes v ON v.comicvine_id=b.series_cv WHERE v.id=? AND p.active=1""", (vid,)):
            import json
            from backend.features.tpb.storage import unchanged
            relative = _relative(filepath, root)
            if relative and first is not None and unchanged(Path(filepath), json.loads(stamp), sha):
                result[relative] = {'number': f'TPB {volume}' if volume else 'TPB',
                                    'numberSort': first, 'numberLock': True, 'numberSortLock': True}
    return result


def remote_relative(url, root):
    """Komga returns file URLs; reject other protocols and relative traversal."""
    if not isinstance(url, str) or not isinstance(root, str):
        return None
    def path(value):
        p = urlsplit(value)
        if p.scheme and (p.scheme != 'file' or p.netloc not in ('', 'localhost')):
            return None
        x = PurePosixPath(unquote(p.path) if p.scheme else value)
        return x if x.is_absolute() and '..' not in x.parts else None
    a, b = path(url), path(root)
    if a is None or b is None:
        return None
    try:
        return a.relative_to(b).as_posix()
    except ValueError:
        return None


def sync(db, scan_only=False):
    """Scan quickly, then poll/reconcile asynchronously; retry on temporary errors."""
    cfg = config(db)
    if not cfg or not _lock.acquire(blocking=False):
        return
    batch = []
    try:
        batch = db.execute('SELECT volume_id,generation,last_scan FROM tpb_komga_pending').fetchall()
        if not batch:
            return
        now = int(time())
        session = requests.Session()
        session.trust_env = False
        session.headers['X-API-Key'] = cfg['komga_api_key']
        base = cfg['komga_base_url'].rstrip('/') + '/api/v1'
        def req(method, endpoint, **kwargs):
            r = session.request(method, base + endpoint, timeout=(5, 12), allow_redirects=False, **kwargs)
            if not 200 <= r.status_code < 300:
                raise ValueError('Komga HTTP ' + str(r.status_code))
            return r
        try:
            libraries = req('GET', '/libraries').json()
            matches = [l for l in libraries if l['id'] == cfg['komga_library'] or
                       l['name'].casefold() == cfg['komga_library'].casefold()]
            if len(matches) != 1:
                raise ValueError('Komga library unavailable or ambiguous')
            lib = matches[0]
            from urllib.parse import quote
            lid = quote(str(lib['id']), safe='')
            # Validate the local/remote mapping before scanning or writing metadata.
            local = Path(cfg['komga_local_root'])
            if not local.is_dir() or not remote_relative(lib['root'], lib['root']):
                raise ValueError('Komga library root is unavailable')
            if any(not r[2] or now-r[2] >= 900 for r in batch):
                req('POST', '/libraries/' + lid + '/scan')
                db.executemany('UPDATE tpb_komga_pending SET last_scan=?,last_error=\'\' WHERE volume_id=? AND generation=?',
                               [(now, r[0], r[1]) for r in batch])
                db.connection.commit()
                log.info('Komga comics library scan requested')
                return
            if scan_only:
                return
            expected = expected_numbers(db, [r[0] for r in batch], local)
            seen, changes = set(), {}
            for page in range(100):
                data = req('GET', '/books', params={'library_id':lib['id'], 'page':page, 'size':250}).json()
                for book in data['content']:
                    if book.get('libraryId') != lib['id'] or book.get('deleted'):
                        continue
                    relative = remote_relative(book.get('url'), lib['root'])
                    if relative not in expected:
                        continue
                    desired = expected[relative]
                    seen.add(relative)
                    if any(book.get('metadata', {}).get(k) != v for k,v in desired.items()):
                        changes[book['id']] = desired
                if data.get('last') is True or page + 1 >= data.get('totalPages', 1):
                    break
            else:
                raise ValueError('Komga library listing exceeded limit')
            for bid, metadata in changes.items():
                req('PATCH', '/books/' + quote(str(bid), safe='') + '/metadata', json=metadata)
            if seen != set(expected):
                raise ValueError('Waiting for Komga to index all affected files')
            db.executemany('DELETE FROM tpb_komga_pending WHERE volume_id=? AND generation=?',
                           [(r[0],r[1]) for r in batch])
            db.connection.commit()
            log.info('Komga comics library synchronized (%s book numbers updated)', len(changes))
        finally:
            session.close()
    except Exception as exc:
        # Do not include URLs, credentials, or response bodies in logs.
        reason = str(exc) if type(exc) is ValueError and str(exc).startswith(('Komga ', 'Waiting for Komga')) else 'Komga connection or response error'
        log.warning('%s; will retry', reason)
        db.executemany('UPDATE tpb_komga_pending SET last_error=? WHERE volume_id=? AND generation=?',
                       [(reason,r[0],r[1]) for r in batch])
        db.connection.commit()
    finally:
        _lock.release()
