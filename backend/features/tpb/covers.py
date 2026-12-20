"""Opt-in ISBN cover preview and immutable selected cover per book revision.

Image checks and PRH high-resolution variants adapted from Tankarr
cover_search.py (Vitoronzo De Francesco and contributors, GPL-3.0-only).
"""
import base64
from collections import OrderedDict
import hashlib
from io import BytesIO
from threading import Lock
from time import monotonic

from PIL import Image, ImageOps

from backend.features.tpb import catalog
from backend.features.tpb.books import Conflict, positive, require_editable
from backend.features.tpb.service import _series

LIMIT = 8 * 1024**2
_lock = Lock()
_pending = OrderedDict()


def inspect_image(data):
    if not 0 < len(data) <= 20 * 1024**2:
        raise ValueError('Cover exceeds size limit')
    try:
        with Image.open(BytesIO(data)) as image:
            w, h = image.size
            if (w * h > 30_000_000 or image.format not in ('JPEG', 'PNG', 'WEBP', 'TIFF')
                    or getattr(image, 'n_frames', 1) != 1):
                raise ValueError('Unsupported cover image')
            image.load()
            image = ImageOps.exif_transpose(image).convert('RGB')
            w, h = image.size
            if w < 256 or h < 384 or not .4 < w / h < 1.2 or all(lo == hi for lo, hi in image.getextrema()):
                raise ValueError('Placeholder or invalid cover')
            # Preserve native dimensions, never upscale or carry arbitrary image metadata.
            out = BytesIO()
            image.save(out, 'JPEG', quality=94, subsampling=0)
            result = out.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('Unreadable cover image') from None
    if len(result) > LIMIT:
        raise ValueError('Converted cover exceeds size limit')
    return result, w, h


def find(isbn):
    """Exact ISBN of a distributor-confirmed paperback; never guess from title."""
    isbn = catalog.code(isbn)
    products, _ = catalog.lookup(isbn)
    if not any(p['distributor'] and p['edition'] == 'paperback' for p in products):
        raise ValueError('No distributor-confirmed paperback for this ISBN')
    best = None
    for variant in ('tif', 'm', 'd'):
        url = f'https://images.penguinrandomhouse.com/cover/{variant}/{isbn}?alt=none'
        try:
            data, w, h = inspect_image(catalog.read(url, limit=20 * 1024**2))
        except ValueError as exc:
            if 'HTTP 429' in str(exc) or 'cooling down' in str(exc) or 'unavailable' in str(exc) or 'HTTP 403' in str(exc):
                raise
            continue
        if best is None or w * h > best[1] * best[2]:
            best = (data, w, h, url)
        if w >= 1000 and h >= 1500:
            break
    if best is None:
        raise ValueError('No usable publisher cover found. Existing cover unchanged.')
    return best


def _book(db, volume_id, book_id):
    row = db.execute('SELECT id, revision, isbn FROM tpb_books WHERE id=? AND series_cv=?',
                     (positive(book_id), _series(db, volume_id))).fetchone()
    if row is None:
        raise LookupError('TPB not found')
    return row


def preview(db, volume_id, book_id):
    key, revision, isbn = _book(db, volume_id, book_id)
    require_editable(db, key)
    data, width, height, source = find(isbn)
    sha = hashlib.sha256(data).hexdigest()
    # Store only a short-lived candidate, never change an existing cover on lookup.
    identity = (db.execute('PRAGMA database_list').fetchone()[2], key, revision, isbn, sha)
    with _lock:
        _pending[identity] = (monotonic() + 600, data, width, height, source)
        while len(_pending) > 6:
            _pending.popitem(last=False)
    return dict(revision=revision, isbn=isbn, sha256=sha, width=width, height=height,
                quality='HD' if width >= 1000 and height >= 1500 else 'Standard',
                source=source, jpeg=base64.b64encode(data).decode('ascii'))


def select(db, volume_id, book_id, body):
    if not isinstance(body, dict) or set(body) != {'revision', 'sha256'}:
        raise ValueError('Select a reviewed cover')
    revision, sha = positive(body['revision']), body['sha256']
    if not isinstance(sha, str) or len(sha) != 64:
        raise ValueError('Invalid cover checksum')
    key, current, isbn = _book(db, volume_id, book_id)
    if revision != current:
        raise Conflict('Book changed. Look up the cover again.')
    identity = (db.execute('PRAGMA database_list').fetchone()[2], key, revision, isbn, sha)
    with _lock:
        candidate = _pending.get(identity)
    if not candidate or candidate[0] < monotonic():
        raise Conflict('Cover preview expired. Look up the cover again.')
    _, data, width, height, source = candidate
    db.execute('SAVEPOINT tpb_cover')
    try:
        db.execute('UPDATE tpb_books SET revision=revision WHERE id=?', (key,))
        if tuple(_book(db, volume_id, book_id)) != (key, current, isbn):
            raise Conflict('Book changed. Look up the cover again.')
        require_editable(db, key)
        existing = db.execute('SELECT sha FROM tpb_covers WHERE book_id=? AND revision=?', (key, revision)).fetchone()
        if existing and existing[0] == sha:
            return {'revision': revision}
        db.execute('INSERT OR IGNORE INTO tpb_cover_assets(sha,data) VALUES (?,?)', (sha, data))
        if db.execute('SELECT data FROM tpb_cover_assets WHERE sha=?', (sha,)).fetchone()[0] != data:
            raise ValueError('Stored cover asset is corrupt')
        db.execute('UPDATE tpb_books SET revision=revision+1 WHERE id=?', (key,))
        db.execute('''INSERT INTO tpb_covers(book_id,revision,isbn,sha,width,height,source)
                      VALUES (?,?,?,?,?,?,?)''', (key, revision+1, isbn, sha, width, height, source))
        return {'revision': revision+1}
    except BaseException:
        db.execute('ROLLBACK TO tpb_cover')
        raise
    finally:
        db.execute('RELEASE tpb_cover')


def get_cover(db, book_id, revision, isbn):
    row = db.execute('SELECT c.sha,a.data FROM tpb_covers c LEFT JOIN tpb_cover_assets a ON a.sha=c.sha WHERE book_id=? AND revision=? AND isbn=?',
                     (book_id, revision, isbn)).fetchone()
    if row is None:
        return None
    if row[1] is None or len(row[1]) > LIMIT or hashlib.sha256(row[1]).hexdigest() != row[0]:
        raise ValueError('Selected cover is missing or corrupt')
    return row[1]


def current(db, volume_id, book_id):
    key, revision, isbn = _book(db, volume_id, book_id)
    data = get_cover(db, key, revision, isbn)
    if data is None:
        raise LookupError('No selected cover')
    return data
