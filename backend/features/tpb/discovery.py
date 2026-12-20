"""Conservative, resumable catalog discovery; never writes book definitions.

ISBN hints from the Pullbox approach (Adam and contributors, GPL-3.0-or-later).
An ISBN or title alone is not evidence of collected issues or a series run.
"""
import hashlib
import json
import re
from time import monotonic
from urllib.parse import urlencode

from backend.features.tpb import catalog
from backend.features.tpb.books import Conflict, read_books
from backend.features.tpb.covers import _Links
from backend.features.tpb.library import resolve
from backend.features.tpb.service import _series

SOURCES = ('publisher:1', 'google:0', 'publisher:2', 'open:1', 'google:20', 'publisher:3')
LIMIT = 60
SKIP = re.compile(r'\b(?:dc finest|omnibus|compendium|deluxe edition|box set|absolute edition)\b', re.I)


def _hints(source, title, year, deadline):
    provider, page = source.split(':')
    params = {}
    if provider == 'publisher':
        path = '/' if page == '1' else f'/page/{page}/'
        url = 'https://prhcomics.com' + path + '?' + urlencode({'s': title})
    elif provider == 'google':
        params = dict(q='intitle:"' + title + '"', maxResults=20, startIndex=page,
                      langRestrict='en', printType='books', orderBy='newest')
        url = 'https://www.googleapis.com/books/v1/volumes?' + urlencode(params)
    else:
        url = 'https://openlibrary.org/search.json?' + urlencode(dict(
            title=title, fields='title,isbn,first_publish_year', limit=20, page=page, lang='en'))
    raw = catalog.read(url, timeout=min(5, max(.25, deadline-monotonic())))
    if provider == 'publisher':
        return _Links(raw).codes[:24]
    found = []
    obj = json.loads(raw)
    if provider == 'google':
        for item in obj.get('items', [])[:20]:
            info = item.get('volumeInfo', {})
            name = str(info.get('title', '')) + ' ' + str(info.get('subtitle', ''))
            date = str(info.get('publishedDate', ''))[:4]
            if SKIP.search(name) or (year and date.isdigit() and int(date) < year):
                continue
            found.extend(i.get('identifier') for i in info.get('industryIdentifiers', [])
                         if i.get('type') in ('ISBN_10', 'ISBN_13'))
    else:
        for doc in obj.get('docs', [])[:20]:
            first = doc.get('first_publish_year')
            if SKIP.search(str(doc.get('title', ''))) or (year and type(first) is int and first < year):
                continue
            found.extend(doc.get('isbn', [])[:3])
    return found


def _new(rejected=()):
    return dict(sources=list(SOURCES), hints=[], seen=[], products=[], notices=[],
                rejected=list(rejected), started=False)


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
    ids = set()
    for c in data['candidates']:
        if not _relevant(db, volume_id, data['series'], data['year'], c):
            continue
        key = _id(c)
        if key in ids or key in state['rejected'] or c['isbn'] in existing_isbns:
            continue
        if all(len(r['matches']) == 1 for r in c['refs']) and tuple(
                r['matches'][0]['comicvine_id'] for r in c['refs']) in existing_members:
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
    return dict(data, candidates=sorted(candidates, key=order),
                started=state['started'], more=bool(state['sources'] or state['hints']),
                scanned=len(state['seen']), queued=len(state['hints']),
                rejected=len(state['rejected']))


def review(db, volume_id):
    raw = _load(db, _series(db, volume_id))
    return _review(db, volume_id, json.loads(raw) if raw else _new())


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
        if action == 'restart':
            state = _new(state['rejected'])
        state['started'] = True
        title, year = db.execute('SELECT title,year FROM volumes WHERE id=?', (volume_id,)).fetchone()
        deadline = monotonic() + 15
        # One bounded listing plus a small number of individually checked ISBNs.
        # A provider failure is reported, not retried indefinitely.
        if state['sources'] and len(state['hints']) < 12 and len(state['seen']) < LIMIT:
            source = state['sources'].pop(0)
            try:
                for hint in _hints(source, title, year, deadline):
                    try:
                        isbn = catalog.code(hint)
                    except (ValueError, TypeError):
                        continue
                    if isbn not in state['hints'] and isbn not in state['seen']:
                        state['hints'].append(isbn)
                    if len(state['seen']) + len(state['hints']) >= LIMIT:
                        break
            except (ValueError, OSError, TypeError, AttributeError, KeyError):
                state['notices'].append(source.split(':')[0] + ': catalog search unavailable or rate limited')
        for _ in range(3):
            if not state['hints'] or monotonic() > deadline - 5:
                break
            isbn = state['hints'].pop(0)
            products, notices = catalog.lookup(isbn, deadline=deadline)
            state['seen'].append(isbn)
            for p in products:
                if p['edition'] == 'paperback' and p['distributor'] and p['contents'] and not SKIP.search(p['title']):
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
