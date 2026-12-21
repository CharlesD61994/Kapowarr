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


def reading_order(db, volume_id):
    """Relative placements survive scans and never change native issue numbers."""
    parent = db.execute('SELECT comicvine_id FROM volumes WHERE id=?', (volume_id,)).fetchone()
    if not parent:
        raise LookupError('Series not found')
    series = parent[0]
    books = {}
    for key, title, volume, sort in db.execute("""SELECT b.id,b.title,b.volume,
        MIN(i.calculated_issue_number) FROM tpb_books b
        JOIN tpb_members m ON m.book_id=b.id
        JOIN issues i ON i.comicvine_id=m.issue_cv AND i.volume_id=?
        WHERE b.series_cv=? GROUP BY b.id""", (volume_id,series)):
        if sort is not None:
            books[key] = dict(kind='tpb', id=key, title=title,
                              number=f'TPB {volume}' if volume else 'TPB', sort=sort)
    issues = {}
    for cv, title, number, sort, native_id in db.execute("""SELECT i.comicvine_id,i.title,i.issue_number,i.calculated_issue_number,i.id
        FROM issues i WHERE i.volume_id=? AND NOT EXISTS (
            SELECT 1 FROM tpb_members m JOIN tpb_books b ON b.id=m.book_id
            WHERE b.series_cv=? AND m.issue_cv=i.comicvine_id)""", (volume_id,series)):
        if sort is not None:
            issues[cv] = dict(kind='issue', id=cv, issue_id=native_id, title=title or '', number=number, sort=sort)
    placements = {cv:(book,side) for cv,book,side in db.execute(
        'SELECT issue_cv,book_id,side FROM tpb_issue_placement WHERE series_cv=?',(series,))
        if cv in issues and book in books}
    # Allocate fractional positions within the gaps between unmoved books and
    # issues. Multiple placements sharing a gap retain their native order.
    anchors = sorted({i['sort'] for i in books.values()} |
                     {i['sort'] for cv,i in issues.items() if cv not in placements})
    gaps = {}
    for cv,(book,side) in placements.items():
        at = books[book]['sort']
        pos = anchors.index(at)
        if side == 'before':
            low, high = (anchors[pos-1] if pos else at-1), at
        else:
            low, high = at, (anchors[pos+1] if pos+1 < len(anchors) else at+1)
        gaps.setdefault((low,high), []).append((cv,side,book))
    for (low,high), group in gaps.items():
        group.sort(key=lambda x: (0 if x[1]=='after' else 1, issues[x[0]]['sort'], x[0]))
        for n,(cv,side,book) in enumerate(group,1):
            issues[cv].update(sort=low+(high-low)*n/(len(group)+1), book_id=book, side=side)
    return sorted([*books.values(),*issues.values()], key=lambda x:(x['sort'],x['kind'],x['id']))


def set_placement(db, volume_id, data):
    if not isinstance(data,dict) or set(data) != {'issue_cv','book_id','side'} or type(data['issue_cv']) is not int:
        raise ValueError('Select an uncollected issue and a TPB')
    current = reading_order(db, volume_id)
    if not any(i['kind']=='issue' and i['id']==data['issue_cv'] for i in current):
        raise ValueError('Select an uncollected issue in this series')
    series = db.execute('SELECT comicvine_id FROM volumes WHERE id=?',(volume_id,)).fetchone()[0]
    book, side = data['book_id'], data['side']
    if book is None and side is None:
        db.execute('DELETE FROM tpb_issue_placement WHERE series_cv=? AND issue_cv=?',(series,data['issue_cv']))
    else:
        if type(book) is not int or side not in ('before','after') or not any(
                i['kind']=='tpb' and i['id']==book for i in current):
            raise ValueError('Select a TPB in this series')
        db.execute("""INSERT INTO tpb_issue_placement VALUES (?,?,?,?)
            ON CONFLICT(series_cv,issue_cv) DO UPDATE SET book_id=excluded.book_id,side=excluded.side""",
                   (series,data['issue_cv'],book,side))
    db.execute("""INSERT INTO tpb_komga_pending(volume_id,generation,last_scan,last_error)
        VALUES (?,1,0,'') ON CONFLICT(volume_id) DO UPDATE
        SET generation=generation+1,last_scan=0,last_error=''""",(volume_id,))
    db.connection.commit()
    return reading_order(db,volume_id)


def expected_numbers(db, volume_ids, root):
    """Only exact, present native files; never use list indexes or guess filenames."""
    result = {}
    for vid in volume_ids:
        placement = {i['id']:i['sort'] for i in reading_order(db, vid) if i['kind']=='issue' and 'book_id' in i}
        for filepath, number, sort, cv in db.execute("""SELECT f.filepath,i.issue_number,i.calculated_issue_number,i.comicvine_id
            FROM issues i JOIN issues_files m ON m.issue_id=i.id JOIN files f ON f.id=m.file_id
            WHERE i.volume_id=? AND NOT EXISTS (SELECT 1 FROM tpb_publications p WHERE p.path=f.filepath)
            AND NOT EXISTS (SELECT 1 FROM issues_files other WHERE other.file_id=f.id AND other.issue_id<>i.id)
            AND NOT EXISTS (SELECT 1 FROM volume_files vf WHERE vf.file_id=f.id)""", (vid,)):
            relative = _relative(filepath, root)
            if relative and Path(filepath).is_file() and not Path(filepath).is_symlink() and sort is not None:
                result[relative] = {'number': str(number), 'numberSort': placement.get(cv,sort),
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
