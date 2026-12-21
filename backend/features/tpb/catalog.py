"""Exact-ISBN, review-only proposals. No broad title search or acquisition.

Publisher header and explicit contents adapted from Pullbox discovery_sources.py
and catalog_scan.py (Adam and contributors, GPL-3.0-or-later). See PORTING_MAP.
"""
from collections import OrderedDict
from datetime import datetime
from html.parser import HTMLParser
from http.client import HTTPException
import json
import re
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from backend.features.tpb.books import isbn_checksum
from backend.features.tpb.library import volume_kind, series_key
from backend.features.tpb.service import _series

MIRRORS = ('prhcomics.com', 'www.penguinrandomhouseretail.com', 'prhinternationalsales.com')
HOSTS = set(MIRRORS) | {'openlibrary.org', 'www.googleapis.com', 'images.penguinrandomhouse.com', 'images.randomhouse.com', 'covers.openlibrary.org'}
_guard = Lock()
_cache = OrderedDict()
_cooldown = {}


def _cover_redirect(origin, target):
    # The only off-provider redirect is a known Open Library cover ZIP member.
    # No arbitrary archive URLs, hosts, ports, or query parameters.
    host_pattern = r'(?:archive\.org|(?:ia|dn)[0-9]{3,8}\.us\.archive\.org)'
    if not (origin.netloc == 'covers.openlibrary.org' or re.fullmatch(host_pattern, origin.netloc)):
        return False
    if not re.fullmatch(host_pattern, target.netloc):
        return False
    member_path = (r'(?:l_covers_([0-9]{4})/l_covers_\1_[0-9]{2}\.zip/[0-9]{10}-L\.jpg'
                   r'|olcovers([0-9]{1,6})/olcovers\2-L\.zip/[0-9]{1,10}-L\.jpg)')
    if not target.query and re.fullmatch(r'/(?:download|[0-9]{1,3}/items)/' + member_path, target.path):
        return True
    if target.path != '/view_archive.php' or target.netloc == 'archive.org':
        return False
    try:
        pairs = parse_qsl(target.query, strict_parsing=True, max_num_fields=2)
    except ValueError:
        return False
    params = dict(pairs)
    return (len(pairs) == 2 and set(params) == {'archive', 'file'} and
            bool(re.fullmatch(r'/[0-9]{1,3}/items/' + member_path, params['archive'] + '/' + params['file'])))


class SafeRedirect(HTTPRedirectHandler):
    max_redirections = 3
    max_repeats = 1

    def redirect_request(self, req, fp, status, msg, headers, newurl):
        origin, target = urlsplit(req.full_url), urlsplit(newurl)
        aliases = {'images.penguinrandomhouse.com', 'images.randomhouse.com'}
        if (target.scheme != 'https' or target.fragment
                or (not (target.netloc in HOSTS and (origin.netloc == target.netloc or
                                                    {origin.netloc, target.netloc} <= aliases))
                    and not _cover_redirect(origin, target))):
            raise ValueError('Unsafe provider redirect')
        return super().redirect_request(req, fp, status, msg, headers, newurl)


def read(url, limit=4 * 1024**2, timeout=5):
    """Fixed HTTPS providers only; bounded same-provider redirects, no proxies, cookies or credentials."""
    target = urlsplit(url)
    if (target.scheme != 'https' or target.netloc not in HOSTS or target.fragment
            or target.username or target.password):
        raise ValueError('Unsupported catalog URL')
    host = target.netloc
    with _guard:
        if _cooldown.get(host, 0) > monotonic():
            raise ValueError('Provider cooling down')
    deadline = monotonic() + timeout
    req = Request(url, headers={'User-Agent': 'Kapowarr TPB ISBN lookup', 'Accept-Encoding': 'identity'})
    try:
        with build_opener(ProxyHandler({}), SafeRedirect()).open(req, timeout=timeout) as response:
            if int(response.headers.get('Content-Length') or 0) > limit:
                raise ValueError('Response exceeds size limit')
            result = bytearray()
            while True:
                block = response.read1(min(65536, limit + 1 - len(result)))
                result.extend(block)
                if len(result) > limit:
                    raise ValueError('Response exceeds size limit')
                if monotonic() > deadline:
                    raise ValueError('Provider response timed out')
                if not block:
                    return bytes(result)
    except HTTPError as exc:
        if exc.code == 429:
            with _guard:
                _cooldown[host] = monotonic() + 120
        raise ValueError(f'Provider HTTP {exc.code}') from None
    except (URLError, OSError, TimeoutError, HTTPException):
        raise ValueError('Provider unavailable') from None


def norm(value):
    return ' '.join(re.findall(r'\w+', value.casefold()))


def code(value):
    result = isbn_checksum(value)
    if not result:
        raise ValueError('Enter an ISBN-10 or ISBN-13')
    return result


class Page(HTMLParser):
    """Keep visible H1 and paragraph boundaries; skip scripts and recommendations."""
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.parts, self.headings = [], []
        self.hidden = 0
        self.heading = None
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ('head', 'script', 'style', 'noscript'):
            self.hidden += 1
        if self.hidden:
            return
        if tag == 'h1':
            self.heading = (len(self.parts), [])
        if tag in ('p', 'div', 'br', 'h1', 'h2', 'li', 'td', 'section'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('head', 'script', 'style', 'noscript') and self.hidden:
            self.hidden -= 1
            return
        if self.hidden:
            return
        if tag == 'h1' and self.heading is not None:
            self.headings.append((self.heading[0], ' '.join(' '.join(self.heading[1]).split())))
            self.heading = None
        if tag in ('p', 'div', 'h1', 'h2', 'li', 'td', 'section'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(' '.join(data.split()))
            if self.heading is not None:
                self.heading[1].append(data)


def statements(text):
    return list(dict.fromkeys(' '.join(m.split()) for m in re.findall(
        r'\b(?:Collects|Collecting|Collected issues)[: \t]+((?:[^.!?\n]|\.(?=\s*\d|[A-Z]\.|\s+[A-Z][\w-]*\s+#)){1,1200})(?=[.!\n]|$)', text, re.I)))


def parse_contents(series, line):
    """All-or-nothing list, preserving source order and explicit run years.

    Partial issues, ambiguous prose, unnumbered material, duplicate issues and
    unsupported numbering require manual editing, never inferred ranges.
    """
    current, year = series, None
    refs = []
    # Distributor descriptions sometimes end a precise issue list with a
    # short marketing suffix. Accept only this narrow, non-issue wording.
    line = re.sub(r",\s*the (?:full|complete) [\w :’'-]{1,80} story$", '', line, flags=re.I)
    line = re.sub(r'^the best[- ]?selling\s+', '', line.strip(), flags=re.I)
    line = re.sub(r'\s+issues?\s+(?=#)', ' ', line, flags=re.I)
    line = re.sub(r'(?<=\d)\s*,\s*and\s+', ', ', line, flags=re.I)
    for part in re.split(r'(?<=\d)\s*(?:;|,|\band\b|&)\s*', line, flags=re.I):
        if '#' not in part:
            # An explicitly named, year-specific annual is a single annual
            # rather than an unnamed section or a partial issue.
            if re.fullmatch(r'.+?\s+\d{4}\s+annual', part, re.I):
                part += ' #1'
            part = re.sub(r'(?<=\))\s+(?=\d{1,6}(?:\s*[–—-]\s*\d{1,6})?$)', ' #', part)
        if refs and re.fullmatch(r'\d+(?:\s*[-–—]\s*\d+)?', part):
            part = '#' + part
        m = re.fullmatch(r'(?:(.+?)\s+)?#\s*(\d{1,6})\s*(?:[-–—−]\s*#?\s*(\d{1,6}))?', part)
        if not m:
            return []
        name = (m[1] or '').strip()
        if name and norm(name) not in ('issue', 'issues'):
            if '#' in name or re.search(r'\b(?:material from|selected stories|parts? of|excerpts? from|stories from|backup stories|bonus material)\b', name, re.I):
                return []
            run = re.fullmatch(r'(.+?)\s*\((\d{4})\)', name)
            current, year = (run[1], int(run[2])) if run else (name, None)
            annual = re.fullmatch(r'(.+?)\s+(\d{4})\s+annual', current, re.I)
            if annual:
                if year is not None and year != int(annual[2]):
                    return []
                current, year = annual[1] + ' Annual', int(annual[2])
        lo, hi = int(m[2]), int(m[3] or m[2])
        if not current or not 0 <= hi - lo < 100 or len(refs) + hi - lo + 1 > 500:
            return []
        refs.extend(dict(series_name=current, year=year, number=str(n)) for n in range(lo, hi + 1))
    if len({(norm(r['series_name']), r['year'], r['number']) for r in refs}) != len(refs):
        return []
    return refs


def parse_product(raw, isbn, url):
    page = Page(raw.decode('utf-8', errors='replace'))
    for start, title in page.headings:
        if not 1 <= len(title) <= 230:
            continue
        body = page.parts[start:]
        end = next((i for i, part in enumerate(body)
                    if norm(part) in ('more from this series', 'related books', 'related titles', 'you may also like')), len(body))
        body = body[:end]
        header = ' '.join(' '.join(body).split())[:1400]
        if re.search(r'\b(?:language\s*:\s*(?!english\b|en\b)[a-z]+|(?:french|german|spanish|italian) edition)\b', header, re.I):
            continue
        match = re.search(r'\b(Trade Paperback|Paperback|Softcover|Hardcover|Hardback|Ebook)\b'
                          r'(.{0,500}?)\b(?:On sale|Published on|Available on)\s+'
                          r'([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\s*\|[^|]{0,80}\|\s*(97[89]\d{10})\b',
                          header, re.I)
        if not match or match[4] != isbn:
            continue
        published = None
        for fmt in ('%b %d, %Y', '%B %d, %Y'):
            try:
                published = datetime.strptime(match[3], fmt).date().isoformat()
                break
            except ValueError:
                pass
        if not published:
            continue
        edition = ('paperback' if norm(match[1]) in ('trade paperback', 'paperback', 'softcover')
                   else 'hardcover' if norm(match[1]) in ('hardcover', 'hardback') else 'ebook')
        # The distributor's imprint must be visible in the exact edition header.
        publisher = match[2].strip(' |·–-')[:200]
        lines = statements('\n'.join(' '.join(s.split()) for s in ' '.join(body).split('\n')))
        return dict(title=title, isbn=isbn, publisher=publisher, published=published,
                    edition=edition, source=url, contents=lines, distributor=True)
    return None


def open_edition(raw, isbn, url):
    """Open Library edition-level data, never the work or a similar title."""
    obj = json.loads(raw)
    codes = []
    for value in obj.get('isbn_13', []) + obj.get('isbn_10', []):
        try:
            codes.append(code(value))
        except ValueError:
            pass
    if isbn not in codes or norm(obj.get('physical_format', '')) not in ('paperback', 'trade paperback', 'softcover'):
        return None
    if {lang.get('key', '').split('/')[-1] for lang in obj.get('languages', [])} not in ({'eng'}, {'en'}):
        return None
    title = ' '.join(filter(None, (obj.get('title'), obj.get('subtitle'))))
    if not 1 <= len(title) <= 230:
        return None
    date = ''
    for fmt in ('%B %d, %Y', '%b %d, %Y', '%Y-%m-%d', '%d %B %Y'):
        try:
            date = datetime.strptime(obj.get('publish_date', ''), fmt).date().isoformat()
            break
        except ValueError:
            pass
    desc = obj.get('description', '')
    if isinstance(desc, dict):
        desc = desc.get('value', '')
    return dict(title=title, isbn=isbn, publisher=', '.join(obj.get('publishers', []))[:200],
                edition='paperback', published=date, source=url,
                contents=statements(desc), distributor=False,
                cover_ids=[c for c in obj.get('covers', []) if type(c) is int and 0 < c < 10**12][:3])


def fallback_product(raw, isbn, url):
    """Google Books metadata is a hint, not paperback or contents proof."""
    obj = json.loads(raw)
    for item in obj.get('items', [])[:10]:
        info = item.get('volumeInfo', {})
        codes = []
        for ident in info.get('industryIdentifiers', []):
            try:
                codes.append(code(ident.get('identifier')))
            except ValueError:
                pass
        if isbn not in codes or info.get('language', 'en') != 'en' or not isinstance(info.get('title'), str):
            continue
        title = info['title'] + (': ' + info['subtitle'] if isinstance(info.get('subtitle'), str) else '')
        if not 1 <= len(title) <= 230:
            continue
        return dict(title=title, isbn=isbn, publisher=str(info.get('publisher', ''))[:200],
                    published=str(info.get('publishedDate', ''))[:10], edition='unknown',
                    source=url, contents=[], distributor=False)
    return None


def lookup(isbn, deadline=None):
    isbn = code(isbn)
    with _guard:
        cached = _cache.get(isbn)
        if cached and cached[0] > monotonic():
            return cached[1]
    products, notices = [], []

    def fetch(url):
        if deadline is None:
            return read(url, limit=8 * 1024**2, timeout=9)
        remaining = deadline - monotonic()
        if remaining < .25:
            raise ValueError('Search time limit reached')
        return read(url, limit=8 * 1024**2, timeout=min(9, remaining))

    # One explicit ISBN, no search expansion. Keep different contents for review.
    for host in MIRRORS:
        if (host == MIRRORS[-1] or deadline is not None) and any(p['contents'] for p in products):
            break
        url = f'https://{host}/book/?isbn={isbn}'
        try:
            item = parse_product(fetch(url), isbn, url)
            if not item:
                notices.append(f'{host}: No exact edition header found')
            if item and not any((p['title'], p['edition'], p['contents']) ==
                                (item['title'], item['edition'], item['contents']) for p in products):
                products.append(item)
        except (ValueError, OSError) as exc:
            notices.append(f'{host}: {exc}')
    if not any(p['contents'] for p in products):
        url = f'https://openlibrary.org/isbn/{isbn}.json'
        try:
            item = open_edition(fetch(url), isbn, url)
            if item:
                products.append(item)
        except (ValueError, TypeError, AttributeError, KeyError, OSError):
            notices.append('Open Library: no usable response')
    if not products:
        url = 'https://www.googleapis.com/books/v1/volumes?' + urlencode({'q': 'isbn:' + isbn, 'maxResults': 5})
        try:
            product = fallback_product(fetch(url), isbn, url)
            if product:
                products.append(product)
        except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
            notices.append('Google Books: no usable response')
    result = products, notices
    with _guard:
        # A request that ran out of its batch budget is not a negative lookup.
        if products or not any('time limit' in n or 'timed out' in n for n in notices):
            _cache[isbn] = (monotonic() + (3600 if products else 90), result)
        while len(_cache) > 64:
            _cache.popitem(last=False)
    return result


def propose(db, volume_id, isbn):
    isbn = code(isbn)
    products, notices = lookup(isbn)
    return propose_products(db, volume_id, products, notices, isbn)


def propose_products(db, volume_id, products, notices=(), isbn=None):
    parent = _series(db, volume_id)
    series, year = db.execute('SELECT title, year FROM volumes WHERE id=?', (volume_id,)).fetchone()
    candidates = []
    for product in products:
        if isbn is not None and product['isbn'] != isbn:
            continue
        title = product['title']
        numbered = re.fullmatch(r'(.+?)\s+vol(?:ume)?\.?\s*0*(\d+)(?:\s*[:\-–—]\s*(.+))?', title, re.I)
        volume = int(numbered[2]) if numbered and norm(numbered[1]) == norm(series) else None
        if volume and volume <= 999999 and numbered[3]:
            title = numbered[3]
        elif not volume or volume > 999999:
            volume = None
        for statement in product['contents'] or ['']:
            refs = parse_contents(series if volume is not None else '', statement) if statement else []
            for ref in refs:
                options = []
                # A bare reference to the current series is always scoped to
                # this run, including numbers not yet in the native catalog.
                if norm(ref['series_name']) == norm(series):
                    ref['current_run_year'] = year
                    if ref['year'] is None or ref['year'] == year:
                        ref['year'] = year
                        ref['parent_run'] = True
                # Exact names and issue tokens; no active/monitored or owned filtering.
                names = [ref['series_name']]
                annual = re.fullmatch(r'(.+?)\s+annual', ref['series_name'], re.I)
                if annual and ref['year']:
                    base_name, annual_year = annual[1], ref['year']
                    names.extend([f'{base_name} {annual_year} Annual',
                                  f'{base_name} Annual {annual_year}',
                                  f'{base_name} Annual ({annual_year})'])
                placeholders = ','.join('?' for _ in names)
                rows = db.execute(f'''SELECT i.comicvine_id, v.comicvine_id AS series_cv,
                    v.title, v.year, i.issue_number, i.date, v.special_version, v.id
                    FROM volumes v JOIN issues i ON v.id=i.volume_id
                    WHERE v.title COLLATE NOCASE IN ({placeholders}) AND i.issue_number=? COLLATE NOCASE
                    LIMIT 101''', (*names, ref['number'])).fetchall()
                for row in rows:
                    cv, series_cv, name, run, number, day, special, vid = row
                    if ref.get('parent_run') and series_cv != parent:
                        continue
                    if ref['year'] is not None and ref['year'] != run:
                        continue
                    if product['published'] and day and day > product['published']:
                        continue
                    if product['published'] and run and str(run) > product['published'][:4]:
                        continue
                    if volume_kind(db, vid, name, number, special) in ('tpb', 'hard-cover', 'omnibus'):
                        continue
                    options.append(dict(comicvine_id=cv, series_cv=series_cv, series_name=name,
                                        year=run, number=number, parent=series_cv == parent))
                # If a title has too many matches, do not truncate to an apparently unique match.
                ref['matches'] = options if len(rows) <= 100 else []
                ref['pending'] = not ref['matches']
            candidates.append(dict(product, title=title, volume=volume, statement=statement,
                                   refs=refs, usable=product['edition'] == 'paperback' and bool(refs),
                                   contents_usable=product['edition'] in ('paperback','hardcover') and bool(refs)))
    parent_numbers = {str(cv): int(n) for cv, n in db.execute(
        'SELECT comicvine_id,issue_number FROM issues WHERE volume_id=? LIMIT 5001', (volume_id,))
        if re.fullmatch(r'\d{1,6}', n)}
    return dict(isbn=isbn, series=series, year=year, candidates=candidates, notices=notices,
                parent_numbers=parent_numbers)
