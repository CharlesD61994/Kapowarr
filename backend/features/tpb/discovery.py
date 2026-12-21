"""Conservative, resumable catalog discovery; never writes book definitions.

ISBN hints from the Pullbox approach (Adam and contributors, GPL-3.0-or-later).
An ISBN or title alone is not evidence of collected issues or a series run.
"""
import hashlib
import json
import re
from time import monotonic
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit, parse_qs

from backend.features.tpb import catalog
from backend.features.tpb.books import Conflict, read_books
from backend.features.tpb.covers import _Links
from backend.features.tpb.library import resolve
from backend.features.tpb.service import _series

SOURCES = ('author:1', 'publisher:1', 'open:1', 'publisher-vol:1', 'open-vol:1',
           'publisher-vol:2', 'open-vol:2', 'publisher-vol:3', 'open-vol:3', 'google:0', 'open:2')
LIMIT = 60
SCAN_VERSION = 2
SKIP = re.compile(r'\b(?:dc finest|omnibus|compendium|deluxe edition|box set|absolute edition)\b', re.I)


class _SearchForm(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.token = ''
        self.feed(raw.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'input' and values.get('name') == '_wpnonce-search':
            token = values.get('value') or ''
            if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', token):
                self.token = token


_search_token = ('', 0)


def _publisher_listing(title, page, deadline):
    # Pullbox reads the public WordPress search form before submitting it.
    # Cache only its anonymous form field, never credentials or challenge cookies.
    global _search_token
    token, expiry = _search_token
    if not token or expiry < monotonic():
        html = catalog.read('https://prhcomics.com/', limit=12 * 1024**2, timeout=min(10, max(.25, deadline-monotonic())))
        token = _SearchForm(html).token
        if token:
            _search_token = (token, monotonic() + 600)
    params = {'s': title}
    if token:
        params['_wpnonce-search'] = token
    path = '/' if page == '1' else f'/page/{page}/'
    return 'https://prhcomics.com' + path + '?' + urlencode(params)


class _AuthorLinks(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.ids = []
        self.feed(raw.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        url = urlsplit(dict(attrs).get('href') or '')
        if url.netloc not in ('', 'prhcomics.com') or url.path.rstrip('/') not in ('/author', 'author'):
            return
        for value in parse_qs(url.query).get('authorid', []):
            if re.fullmatch(r'[0-9]{1,12}', value) and value not in self.ids:
                self.ids.append(value)


def _hints(source, title, year, deadline, seed=None, details=None):
    provider, page = source.split(':')
    target = int(page) if provider in ('publisher-vol', 'open-vol') else None
    query_title = f'{title} Vol. {target}' if target else title
    if target:
        provider = provider.split('-')[0]
        page = '1'
    params = {}
    if provider == 'author':
        if not seed:
            return []
        raw = catalog.read('https://prhcomics.com/book/?isbn=' + catalog.code(seed),
                           limit=8 * 1024**2, timeout=min(10, max(.25, deadline-monotonic())))
        authors = _AuthorLinks(raw).ids
        if not authors:
            return []
        url = 'https://prhcomics.com/author/?' + urlencode({'authorid': authors[0]})
    elif provider == 'publisher':
        url = _publisher_listing(query_title, page, deadline)
    elif provider == 'google':
        params = dict(q='intitle:"' + title + '"', maxResults=20, startIndex=page,
                      langRestrict='en', printType='books', orderBy='newest')
        url = 'https://www.googleapis.com/books/v1/volumes?' + urlencode(params)
    else:
        query = 'title:"' + query_title.replace('"', '') + '" language:eng'
        if year:
            query += f' publish_year:[{year} TO *]'
        url = 'https://openlibrary.org/search.json?' + urlencode(dict(
            q=query, fields='title,subtitle,isbn,first_publish_year,publish_year', limit=40,
            page=page, lang='en', sort='new'))
    raw = catalog.read(url, limit=12 * 1024**2 if provider in ('publisher', 'author') else 4 * 1024**2, timeout=min(10, max(.25, deadline-monotonic())))
    found = []

    def remember(value, name, published=''):
        if not isinstance(name, str):
            return
        name = ' '.join(name.split())
        series_name = catalog.norm(title)
        normalized = re.sub(r'^(?:book cover (?:of |for )?|cover (?:of |for )?)', '', catalog.norm(name))
        # Reject unrelated recommendation cards and broad provider results
        # BEFORE spending an exact-edition request on their ISBNs.
        if not (normalized == series_name or normalized.startswith(series_name + ' ')):
            return
        if SKIP.search(name) or len(name) > 230:
            return
        if target:
            match = re.match(re.escape(series_name) + r' vol(?:ume)? (\d+)\b', normalized)
            if match and int(match[1]) != target:
                return
        try:
            isbn = catalog.code(value)
        except (ValueError, TypeError):
            return
        if isbn not in found:
            found.append(isbn)
        if details is not None:
            details.setdefault(isbn, dict(title=name, isbn=isbn, source=url, published=str(published)[:10]))

    if provider in ('publisher', 'author'):
        for value, name in _Links(raw).labels:
            remember(value, name)
        return found[:24]
    obj = json.loads(raw)
    if provider == 'google':
        for item in obj.get('items', [])[:20]:
            info = item.get('volumeInfo', {})
            name = str(info.get('title', '')) + ' ' + str(info.get('subtitle', ''))
            date = str(info.get('publishedDate', ''))[:4]
            if year and date.isdigit() and int(date) < year:
                continue
            for ident in info.get('industryIdentifiers', []):
                if ident.get('type') in ('ISBN_10', 'ISBN_13'):
                    remember(ident.get('identifier'), name, info.get('publishedDate', ''))
    else:
        for doc in obj.get('docs', [])[:40]:
            # ISBN edition metadata still has to prove format and contents.
            name = str(doc.get('title', '')) + ' ' + str(doc.get('subtitle') or '')
            for value in doc.get('isbn', [])[:6]:
                remember(value, name, doc.get('first_publish_year', ''))
    return found[:30]


def _new(rejected=()):
    return dict(scan_version=SCAN_VERSION, sources=list(SOURCES), hints=[], seen=[], products=[], notices=[],
                rejected=list(rejected), started=False, provider_results={}, known=[], retries={}, hint_metadata={})


def _load(db, series_cv):
    row = db.execute('SELECT state FROM tpb_discovery WHERE series_cv=?', (series_cv,)).fetchone()
    return row[0] if row else None


def _id(candidate):
    return hashlib.sha256(json.dumps([candidate['isbn'], candidate['title'],
                                    candidate['statement']], ensure_ascii=False).encode()).hexdigest()


def _relevant(db, volume_id, series, year, candidate):
    if not candidate['usable'] or not candidate['distributor'] or SKIP.search(candidate['title']):
        return False
    published = candidate.get('published', '')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', published or ''):
        return False
    if year and int(published[:4]) < year:
        return False
    for ref in candidate['refs']:
        if catalog.norm(ref['series_name']) != catalog.norm(series):
            continue
        if ref['year'] is not None:
            if ref['year'] == year:
                return True
            continue
        # Bare titles/numbers cannot tie a recent reprint of an older run to
        # the current run. Require a plausible date of a real parent issue.
        # If the parent run is not explicit, the user still confirms its ID.
        if any(m['parent'] for m in ref['matches']):
            day = db.execute('SELECT date FROM issues WHERE volume_id=? AND issue_number=?',
                             (volume_id, ref['number'])).fetchone()
            if day and day[0] and str(day[0])[:4].isdigit():
                if 0 <= int(published[:4]) - int(str(day[0])[:4]) <= 4:
                    return True
            elif year and 0 <= int(published[:4]) - year <= 4:
                return True
    return False


def _review(db, volume_id, state):
    parent = _series(db, volume_id)
    data = catalog.propose_products(db, volume_id, state['products'], state['notices'])
    books = read_books(db, parent)
    # Existing definitions are never replaced by discovery. Preserve genuine
    # overlaps between different editions, but suppress identical contents.
    existing_isbns = {b['isbn'] for b in books if b['isbn']}
    existing_members = {tuple(b['issues']) for b in books}
    candidates = []
    review_candidates = []
    known = set(state.get('known', [])) & existing_isbns
    matched_books = set()
    ids = set()
    review_isbns = set()
    for c in data['candidates']:
        if c['isbn'] in existing_isbns:
            known.add(c['isbn'])
            continue
        key = _id(c)
        if key in ids or key in state['rejected']:
            continue
        if not _relevant(db, volume_id, data['series'], data['year'], c):
            # Only verified edition metadata with a narrowly matching title may
            # appear in the separate manual-review list. Never invent issues.
            title = catalog.norm(c['title'])
            series_name = catalog.norm(data['series'])
            published = c.get('published', '')
            year = data['year']
            plausible = (c.get('volume') is not None or title.startswith(series_name + ' '))
            if (c['isbn'] not in review_isbns and plausible and not SKIP.search(c['title'])
                    and c['edition'] == 'paperback'
                    and c.get('publisher') and re.match(r'^\d{4}', published or '')
                    and (not year or year <= int(published[:4]) <= year + 6)):
                review_isbns.add(c['isbn'])
                review_candidates.append(dict(c, id=key, usable=False))
            continue
        if c['refs'] and all(len(r['matches']) == 1 for r in c['refs']) and tuple(
                r['matches'][0]['comicvine_id'] for r in c['refs']) in existing_members:
            matched_books.add(c['isbn'])
            continue
        ids.add(key)
        candidates.append(dict(c, id=key))
    matches = resolve(db, (m['comicvine_id'] for c in candidates for r in c['refs'] for m in r['matches']))
    for c in candidates:
        for r in c['refs']:
            for m in r['matches']:
                m['owned'] = matches[m['comicvine_id']]['owned']
    def order(c):
        numbers = [int(r['number']) for r in c['refs'] if any(m['parent'] for m in r['matches'])]
        return (min(numbers) if numbers else 10**9, c['published'], c['title'])
    suggested = {c['isbn'] for c in candidates}
    review_candidates = [c for c in review_candidates if c['isbn'] not in suggested]
    # Listing metadata can still be useful if all exact-edition providers
    # fail. Show it distinctly; never infer format, run, or issue membership.
    review_isbns = {c['isbn'] for c in review_candidates}
    for isbn, hint in state.get('hint_metadata', {}).items():
        if (isbn in state['seen'] and isbn not in suggested | review_isbns | existing_isbns
                and state['provider_results'].get('isbn:' + isbn) == 'No exact edition available'
                and not any(p['isbn'] == isbn for p in state['products'])):
            review_candidates.append(dict(hint, edition='unknown', usable=False,
                                          listing_only=True, volume=None))
    return dict(data, candidates=sorted(candidates, key=order),
                review_candidates=review_candidates, already_saved=len(known | matched_books),
                failed_isbns=sum(1 for k,v in state.get('provider_results', {}).items()
                                 if k.startswith('isbn:') and v.startswith('No exact')),
                started=state['started'], more=bool(state['sources'] or state['hints']),
                scanned=len(state['seen']), queued=len(state['hints']),
                provider_results=state.get('provider_results', {}),
                rejected=len(state['rejected']))


def review(db, volume_id):
    raw = _load(db, _series(db, volume_id))
    state = json.loads(raw) if raw else _new()
    if state.get('scan_version') != SCAN_VERSION:
        state = _new(state.get('rejected', []))
    return _review(db, volume_id, state)


def advance(db, volume_id, body):
    parent = _series(db, volume_id)
    if not isinstance(body, dict) or body.get('action') not in ('scan', 'restart', 'reject', 'restore'):
        raise ValueError('Invalid discovery action')
    action = body['action']
    if set(body) != ({'action', 'id'} if action == 'reject' else {'action'}):
        raise ValueError('Invalid discovery action')
    raw = _load(db, parent)
    state = json.loads(raw) if raw else _new()
    if action == 'reject':
        if body['id'] not in {c['id'] for c in _review(db, volume_id, state)['candidates']}:
            raise ValueError('Suggestion no longer available')
        state['rejected'].append(body['id'])
    elif action == 'restore':
        state['rejected'] = []
    else:
        if action == 'restart' or state.get('scan_version') != SCAN_VERSION or not state['started']:
            state = _new(state['rejected'])
            volumes = {b['volume'] for b in read_books(db, parent) if b['volume']}
            if volumes:
                # Prioritize gaps and the next book, not the whole publisher.
                targets = [n for n in range(1, min(max(volumes)+4, 100)) if n not in volumes][:3]
                state['sources'] = list(SOURCES[:3]) + [
                    f'{provider}-vol:{n}' for n in targets for provider in ('publisher','open')
                ] + ['google:0', 'open:2']
        state['started'] = True
        title, year = db.execute('SELECT title,year FROM volumes WHERE id=?', (volume_id,)).fetchone()
        state.setdefault('known', [])
        state.setdefault('retries', {})
        state.setdefault('hint_metadata', {})
        known_isbns = {b['isbn'] for b in read_books(db, parent) if b['isbn']}
        deadline = monotonic() + 22
        # One bounded listing plus a small number of individually checked ISBNs.
        # A provider failure is reported, not retried indefinitely.
        if state['sources'] and len(state['hints']) < 12 and len(state['seen']) < LIMIT:
            source = state['sources'].pop(0)
            try:
                seed = next((b['isbn'] for b in read_books(db, parent) if b['isbn']), None)
                details = {}
                hints = _hints(source, title, year, deadline, seed=seed, details=details)
                for isbn in hints:
                    try:
                        normalized = catalog.code(isbn)
                    except (ValueError, TypeError):
                        continue
                    if normalized in details and len(state['hint_metadata']) < LIMIT:
                        state['hint_metadata'].setdefault(normalized, details[normalized])
                state.setdefault('provider_results', {})[source] = f'{len(hints)} series-matched ISBN hints'
                for hint in hints:
                    try:
                        isbn = catalog.code(hint)
                    except (ValueError, TypeError):
                        continue
                    if isbn in known_isbns:
                        if isbn not in state['known']:
                            state['known'].append(isbn)
                        continue
                    if isbn not in state['hints'] and isbn not in state['seen']:
                        state['hints'].append(isbn)
                    if len(state['seen']) + len(state['hints']) >= LIMIT:
                        break
            except (ValueError, OSError, TypeError, AttributeError, KeyError) as exc:
                # Report the actual request failure, once per provider/reason.
                reason = str(exc) if isinstance(exc, ValueError) else 'Invalid catalog response'
                if len(reason) > 180:
                    reason = 'Invalid catalog response'
                state.setdefault('provider_results', {})[source] = reason
                notice = source.split(':')[0] + ': ' + reason
                if notice not in state['notices']:
                    state['notices'].append(notice)
        # Listings and product lookups get separate bounded time budgets.
        # Do not spend a product's whole budget on the preceding listing.
        if monotonic() > deadline - 12:
            lookup_count = 0
        else:
            lookup_count = 2
        for _ in range(lookup_count):
            if not state['hints'] or monotonic() > deadline - 12:
                break
            isbn = state['hints'].pop(0)
            if isbn in known_isbns:
                if isbn not in state['known']:
                    state['known'].append(isbn)
                continue
            products, notices = catalog.lookup(isbn, deadline=deadline)
            if not products and any('time limit' in n or 'timed out' in n for n in notices) and not state['retries'].get(isbn):
                state['retries'][isbn] = 1
                state['hints'].append(isbn)
                break
            state['seen'].append(isbn)
            state['provider_results']['isbn:' + isbn] = (
                'Exact edition with contents' if any(p['contents'] for p in products) else
                'Exact edition without contents' if products else 'No exact edition available')
            for p in products:
                if p['edition'] == 'paperback' and not SKIP.search(p['title']):
                    state['products'].append(p)
            for notice in notices:
                if notice not in state['notices']:
                    state['notices'].append(notice)
        if len(state['seen']) >= LIMIT:
            state['sources'] = state['hints'] = []
            state['notices'].append('Scan limit reached. Use ISBN lookup for additional editions.')
    # No network calls while holding a write lock. Do not overwrite a newer
    # scan/rejection from a different browser request.
    db.execute('SAVEPOINT tpb_discover')
    try:
        db.execute('INSERT OR IGNORE INTO tpb_discovery(series_cv,state) VALUES (?,?)', (parent, raw or ''))
        if db.execute('SELECT state FROM tpb_discovery WHERE series_cv=?', (parent,)).fetchone()[0] != (raw or ''):
            raise Conflict('Discovery changed in another request. Refresh results.')
        db.execute('UPDATE tpb_discovery SET state=? WHERE series_cv=?', (json.dumps(state), parent))
    except BaseException:
        db.execute('ROLLBACK TO tpb_discover')
        raise
    finally:
        db.execute('RELEASE tpb_discover')
    return _review(db, volume_id, state)
