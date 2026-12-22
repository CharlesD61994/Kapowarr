"""Opt-in ISBN cover preview and immutable selected cover per book revision.

Image checks and PRH high-resolution variants adapted from Tankarr
cover_search.py (Vitoronzo De Francesco and contributors, GPL-3.0-only).
"""
import base64
from collections import OrderedDict
import hashlib
import json
import re
from html.parser import HTMLParser
from io import BytesIO
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image, ImageOps

from backend.features.tpb import catalog
from backend.features.tpb.books import Conflict, positive
from backend.features.tpb.storage import archive_path, db_path, private_root, unchanged, locate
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


def _read(url, deadline, **kwargs):
    remaining = deadline - monotonic()
    if remaining < .25:
        raise ValueError('Cover search time limit reached')
    return catalog.read(url, timeout=min(5, remaining), **kwargs)


def find(isbn, products=None, deadline=None):
    """Prefer the publisher's native high-resolution image, then exact-edition art."""
    isbn = catalog.code(isbn)
    deadline = deadline or monotonic() + 22
    if products is None:
        products, _ = catalog.lookup(isbn, deadline=deadline)
    paperbacks = [p for p in products if p['edition'] == 'paperback']
    if not paperbacks:
        raise ValueError('No confirmed English paperback for this ISBN')
    urls = []
    if any(p['distributor'] for p in paperbacks):
        urls.extend(f'https://images.penguinrandomhouse.com/cover/{variant}/{isbn}?alt=none'
                    for variant in ('tif', 'm', 'd'))
    for product in paperbacks:
        if not product['distributor']:
            urls.extend(f'https://covers.openlibrary.org/b/id/{c}-L.jpg?default=false'
                        for c in product.get('cover_ids', [])[:2])
            urls.append(f'https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false')
    best, blocked, failures = None, set(), []
    urls = list(dict.fromkeys(urls))
    for index, url in enumerate(urls):
        host = urlsplit(url).netloc
        if host not in blocked and monotonic() < deadline:
            try:
                data, w, h = inspect_image(_read(url, deadline, limit=20 * 1024**2))
            except (ValueError, OSError) as exc:
                failures.append(str(exc))
                if any(marker in str(exc) for marker in ('HTTP 429', 'cooling down', 'unavailable', 'HTTP 403')):
                    blocked.add(host)
            else:
                if best is None or w * h > best[1] * best[2]:
                    best = (data, w, h, url)
                if w >= 1000 and h >= 1500:
                    break
        if (index == len(urls) - 1 and not any(p['distributor'] is False for p in paperbacks)
                and monotonic() < deadline):
            # PRH metadata often supplies complete contents but the image host can
            # be unavailable. Verify an Open Library *edition*, not a work cover.
            try:
                u = f'https://openlibrary.org/isbn/{isbn}.json'
                edition = catalog.open_edition(_read(u, deadline), isbn, u)
                if edition:
                    paperbacks.append(edition)
                    urls.extend(f'https://covers.openlibrary.org/b/id/{c}-L.jpg?default=false'
                                for c in edition['cover_ids'][:2])
                    urls.append(f'https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false')
            except (ValueError, TypeError, AttributeError, OSError):
                pass
    if best is None:
        reason = (' (' + failures[-1] + ')' if failures else '')
        raise ValueError('No usable edition cover found' + reason + '. Existing cover unchanged.')
    return best


def _title(value):
    return re.sub(r'\bvol\b', 'volume', catalog.norm(value))


def edition_titles(series, book):
    """Exact title aliases, not substring or character-name matching."""
    title = book['title']
    numbered = book['volume']
    # A short arc title ("Supercorp") requires its parent series name.
    names = {title} if (' ' + _title(series) + ' ') in (' ' + _title(title) + ' ') else set()
    names.add(series + ': ' + title)
    if numbered:
        names.add(f'{series} Vol. {numbered}: {title}')
        names.add(f'{series} Vol. {numbered} {title}')
        if _title(title).startswith(_title(series) + ' '):
            short = title[len(series):].lstrip(' :–—-')
            names.add(f'{series} Vol. {numbered}: {short}')
    return {_title(name) for name in names}


class _Links(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.codes = []
        self.labels = []
        self.current = None
        self.feed(raw.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        if tag == 'img' and self.current:
            alt = dict(attrs).get('alt') or ''
            if alt:
                self.current[1].append(alt)
        if tag != 'a':
            return
        values = dict(attrs)
        url = urlsplit(values.get('href') or '')
        self.current = None
        if url.netloc not in ('', 'prhcomics.com') or url.path.rstrip('/') not in ('', 'book', '/book'):
            return
        codes = []
        for code in parse_qs(url.query).get('isbn', []):
            try:
                codes.append(catalog.code(code))
            except ValueError:
                pass
        self.codes.extend(codes)
        self.current = (codes, [values.get('title') or ''])

    def handle_data(self, text):
        if self.current:
            self.current[1].append(text)

    def handle_endtag(self, tag):
        if tag == 'a' and self.current:
            codes, parts = self.current
            self.labels.extend((code, ' '.join(parts)) for code in codes)
            self.current = None

    def for_series(self, series):
        title = catalog.norm(series)
        preferred = [code for code, label in self.labels
                     if title in catalog.norm(label) and not any(
                         x in catalog.norm(label) for x in ('dc finest', 'omnibus', 'compendium', 'deluxe edition'))]
        return list(dict.fromkeys(preferred or self.codes))


def discover_isbns(series, book, deadline):
    """Bounded ISBN hints from PRH, Google Books, and Open Library.

    Hints are not proof. Only an individual paperback edition with an exact
    title can become a reviewable candidate.
    """
    title = book['title']
    query = title if _title(title).startswith(_title(series) + ' ') else series + ' ' + title
    if book['volume'] and not _title(title).startswith(_title(series) + ' '):
        query = series + ' Vol ' + str(book['volume']) + ' ' + title
    names = edition_titles(series, book)
    found = []
    notices = []

    def add(value):
        try:
            value = catalog.code(value)
            if value not in found:
                found.append(value)
        except (ValueError, TypeError):
            pass

    # Publisher search is useful even if Google Books is rate limited.
    try:
        url = 'https://prhcomics.com/?' + urlencode({'s': query})
        for value in _Links(_read(url, deadline)).codes[:8]:
            add(value)
    except (ValueError, OSError, TypeError):
        notices.append('Publisher search unavailable')
    try:
        url = 'https://www.googleapis.com/books/v1/volumes?' + urlencode({
            'q': 'intitle:' + query, 'maxResults': 5, 'langRestrict': 'en', 'printType': 'books'})
        raw = json.loads(_read(url, deadline))
        hints = []
        for item in raw.get('items', [])[:5]:
            info = item.get('volumeInfo', {})
            full = ' '.join(filter(None, (info.get('title'), info.get('subtitle'))))
            if _title(full) in names and info.get('language') == 'en':
                hints.extend(i.get('identifier') for i in info.get('industryIdentifiers', [])
                             if i.get('type') in ('ISBN_10', 'ISBN_13'))
        # Exact-title hints come before unfiltered publisher listing links.
        earlier = list(found)
        found.clear()
        for value in hints + earlier:
            add(value)
    except (ValueError, OSError, TypeError, AttributeError):
        notices.append('Google Books search unavailable')
    try:
        url = 'https://openlibrary.org/search.json?' + urlencode({
            'title': query, 'fields': 'title,subtitle,isbn', 'limit': 5, 'lang': 'en'})
        for doc in json.loads(_read(url, deadline)).get('docs', [])[:5]:
            if _title(' '.join(filter(None, (doc.get('title'), doc.get('subtitle'))))) in names:
                for value in doc.get('isbn', [])[:6]:
                    add(value)
    except (ValueError, OSError, TypeError, AttributeError):
        notices.append('Open Library search unavailable')
    return found[:5], notices


def _matches(product, series, book, run_year, members, info):
    if product['edition'] != 'paperback' or _title(product['title']) not in edition_titles(series, book):
        return False
    published = product.get('published', '')
    if published and run_year and published[:4] < str(run_year):
        return False
    if info.get('published') and published and info['published'][:4] != published[:4]:
        return False
    if info.get('publisher') and catalog.norm(info['publisher']) != catalog.norm(product.get('publisher', '')):
        return False
    # Reject a catalog explicitly describing another run or another contents list.
    # Unknown contents remain manual, review-only, never change boundaries.
    for line in product.get('contents', []):
        parsed = catalog.parse_contents(series, line)
        if not parsed:
            continue
        if len(parsed) != len(members):
            return False
        unmatched = list(members)
        for ref in parsed:
            options = [m for m in unmatched if catalog.norm(m[0]) == catalog.norm(ref['series_name'])
                       and str(m[2]) == ref['number'] and (ref['year'] is None or ref['year'] == m[1])]
            if len(options) != 1:
                return False
            unmatched.remove(options[0])
    return True


def _book(db, volume_id, book_id):
    series_cv = _series(db, volume_id)
    row = db.execute('SELECT id, revision, title, volume, isbn FROM tpb_books WHERE id=? AND series_cv=?',
                     (positive(book_id), series_cv)).fetchone()
    if row is None:
        raise LookupError('TPB not found')
    result = dict(zip(('id', 'revision', 'title', 'volume', 'isbn'), row))
    result['issues'] = [r[0] for r in db.execute(
        'SELECT issue_cv FROM tpb_members WHERE book_id=? ORDER BY position', (book_id,))]
    return result


def _idle(db, key):
    if db.execute("SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')", (key,)).fetchone():
        raise Conflict('Wait for the active TPB operation')


def _remember(db, book, isbn, result, label=''):
    data, width, height, source = result
    sha = hashlib.sha256(data).hexdigest()
    identity = (db_path(db) or id(db.connection), book['id'], book['revision'], isbn, sha)
    with _lock:
        _pending[identity] = (monotonic() + 900, data, width, height, source)
        while len(_pending) > 24 or sum(len(value[1]) for value in _pending.values()) > 48 * 1024**2:
            _pending.popitem(last=False)
    return dict(revision=book['revision'], isbn=isbn, sha256=sha, width=width, height=height,
                title=label, quality='HD' if width >= 1000 and height >= 1500 else 'Standard',
                source=source, jpeg=base64.b64encode(data).decode('ascii'))


def preview(db, volume_id, book_id, requested=None):
    book = _book(db, volume_id, book_id)
    _idle(db, book_id)
    isbn = catalog.code(requested) if requested else book['isbn']
    # A supplied ISBN is an explicit edition choice. No writes during lookup.
    if isbn:
        deadline = monotonic() + 25
        products, _ = catalog.lookup(isbn, deadline=deadline)
        paperbacks = [product for product in products if product['edition'] == 'paperback']
        item = _remember(db, book, isbn, find(isbn, products, deadline),
                         paperbacks[0]['title'] if paperbacks else '')
        return item
    series, year = db.execute('SELECT title,year FROM volumes WHERE id=?', (volume_id,)).fetchone()
    metadata = db.execute('SELECT metadata FROM tpb_details WHERE book_id=?', (book_id,)).fetchone()
    info = json.loads(metadata[0]) if metadata else {}
    if info.get('edition', 'paperback') != 'paperback' or info.get('language', 'en') != 'en':
        raise ValueError('Automatic cover search requires an English paperback')
    members = db.execute("""SELECT v.title,v.year,i.issue_number FROM tpb_members m
                          JOIN issues i ON i.comicvine_id=m.issue_cv
                          JOIN volumes v ON v.id=i.volume_id WHERE m.book_id=?""", (book_id,)).fetchall()
    deadline = monotonic() + 25
    codes, notices = discover_isbns(series, book, deadline)
    candidates = []
    for code in codes:
        if len(candidates) >= 3 or monotonic() >= deadline:
            break
        products, errors = catalog.lookup(code, deadline=deadline)
        relevant = [p for p in products if _matches(p, series, book, year, members, info)]
        if relevant:
            try:
                candidates.append(_remember(db, book, code, find(code, relevant, deadline), relevant[0]['title']))
            except ValueError as exc:
                notices.append(str(exc))
        elif errors:
            notices.extend(errors[:1])
    notices = list(dict.fromkeys(notices))[:6]
    return dict(candidates=candidates, notices=notices)


def upload(db, volume_id, book_id, encoded):
    """Preview the user's own image. Nothing is saved until it is selected."""
    book = _book(db, volume_id, book_id)
    _idle(db, book_id)
    if not isinstance(encoded, str) or len(encoded) > 28 * 1024**2:
        raise ValueError('Cover exceeds size limit')
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError('Unreadable cover image') from None
    data, width, height = inspect_image(data)
    return _remember(db, book, book['isbn'], (data, width, height, 'upload'))


def select(db, volume_id, book_id, body):
    if (not isinstance(body, dict) or set(body) not in ({'revision', 'sha256'}, {'revision', 'sha256', 'isbn'})):
        raise ValueError('Select a reviewed cover')
    revision, sha = positive(body['revision']), body['sha256']
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
        raise ValueError('Invalid cover checksum')
    book = _book(db, volume_id, book_id)
    key, current = book['id'], book['revision']
    isbn = body.get('isbn', book['isbn'])
    isbn = catalog.code(isbn) if isbn else ''
    if revision != current:
        raise Conflict('Book changed. Look up the cover again.')
    identity = (db_path(db) or id(db.connection), key, revision, isbn, sha)
    with _lock:
        candidate = _pending.get(identity)
    if not candidate or candidate[0] < monotonic():
        raise Conflict('Cover preview expired. Look up the cover again.')
    _, data, width, height, source = candidate
    queued = False
    db.execute('SAVEPOINT tpb_cover')
    try:
        db.execute('UPDATE tpb_books SET revision=revision WHERE id=?', (key,))
        if _book(db, volume_id, book_id) != book:
            raise Conflict('Book changed. Look up the cover again.')
        _idle(db, key)
        existing = db.execute('SELECT sha,isbn FROM tpb_covers WHERE book_id=? AND revision=?', (key, revision)).fetchone()
        if existing and tuple(existing) == (sha, isbn):
            return {'revision': revision}
        db.execute('INSERT OR IGNORE INTO tpb_cover_assets(sha,data) VALUES (?,?)', (sha, data))
        if db.execute('SELECT data FROM tpb_cover_assets WHERE sha=?', (sha,)).fetchone()[0] != data:
            raise ValueError('Stored cover asset is corrupt')
        build = db.execute('SELECT sha,stamp,recovered FROM tpb_builds WHERE book_id=? AND revision=?',
                           (key, revision)).fetchone()
        if build and len(json.loads(build['recovered'])) != len(book['issues']):
            # Preserve current assembled revision and cover until a worker commits
            # a new validated CBZ. A genuinely damaged archive must be repaired first.
            root = private_root(db)
            if not unchanged(locate(db, build['sha'], root), json.loads(build['stamp']), build['sha']):
                raise Conflict('Repair the missing or changed archive before replacing its cover')
            db.execute("""INSERT OR REPLACE INTO tpb_cover_updates
                          (book_id,revision,isbn,sha,width,height,source) VALUES (?,?,?,?,?,?,?)""",
                       (key, revision, isbn, sha, width, height, source))
            db.execute("""INSERT OR REPLACE INTO tpb_jobs(book_id,revision,action,status,total)
                          VALUES (?,?,'cover','queued',?)""", (key, revision, len(book['issues'])))
            queued = True
        else:
            db.execute('UPDATE tpb_books SET revision=revision+1,isbn=? WHERE id=?', (isbn, key))
            db.execute("""INSERT INTO tpb_covers(book_id,revision,isbn,sha,width,height,source)
                          VALUES (?,?,?,?,?,?,?)""", (key, revision+1, isbn, sha, width, height, source))
    except BaseException:
        db.execute('ROLLBACK TO tpb_cover')
        raise
    finally:
        db.execute('RELEASE tpb_cover')
    if queued:
        from backend.features.tpb.worker import _start
        db.connection.commit()
        _start(db_path(db))
        return {'revision': revision, 'queued': True}
    return {'revision': revision+1}


def get_cover(db, book_id, revision, isbn):
    row = db.execute('SELECT c.sha,a.data FROM tpb_covers c LEFT JOIN tpb_cover_assets a ON a.sha=c.sha WHERE book_id=? AND revision=? AND isbn=?',
                     (book_id, revision, isbn)).fetchone()
    if row is None:
        return None
    if row[1] is None or len(row[1]) > LIMIT or hashlib.sha256(row[1]).hexdigest() != row[0]:
        raise ValueError('Selected cover is missing or corrupt')
    return row[1]


def current(db, volume_id, book_id):
    book = _book(db, volume_id, book_id)
    data = get_cover(db, book['id'], book['revision'], book['isbn'])
    if data is None:
        raise LookupError('No selected cover')
    return data
