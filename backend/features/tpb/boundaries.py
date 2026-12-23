"""Pullbox maps.resolve, stable_id and operator preview adapted for Kapowarr.

Pullbox (Adam and contributors, GPL-3.0-or-later) and Tankarr operator_map
(Vitoronzo De Francesco and contributors, GPL-3.0-only), see PORTING_MAP.md.
"""

import hashlib
import json
import re
from dataclasses import asdict
from datetime import date
from sqlite3 import Cursor

from backend.features.tpb.books import Conflict, Definition, positive, read_books, require_editable, save_book
from backend.features.tpb.library import extra_requirements, issue_kind, reference_cv, resolve
from backend.features.tpb.service import _describe, _series

TEXT_FIELDS = {'publisher', 'language', 'edition', 'publisher_cover', 'summary',
               'confidence', 'evidence', 'missing_extras', 'published'}
FIELDS = TEXT_FIELDS | {'book_id', 'collection_cv', 'creators', 'volume', 'title',
                        'issues', 'issue_range', 'isbn'}
ROLES = {'Writer', 'Penciller', 'Inker', 'Colorist', 'CoverArtist', 'Editor', 'Letterer'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def stable_id(isbn, collection_cv=None, title=''):
    seed = (('isbn', isbn) if isbn else ('cv', collection_cv) if collection_cv
            else ('title', ' '.join(re.findall(r'\w+', title.casefold()))))
    return 1_000_000 + int(digest(seed)[:12], 16)


def _metadata(raw, book):
    info = {k: v for k, v in raw.items() if k not in
            ('issues', 'issue_range', 'title', 'isbn', 'volume') and v is not None}
    # Accept the portable TPB labels used by existing Pullbox/hand-written maps.
    if isinstance(info.get('edition'), str):
        edition = info['edition'].strip().lower().replace('-', ' ')
        info['edition'] = {
            'tpb': 'paperback', 'trade paperback': 'paperback', 'softcover': 'paperback',
            'hard cover': 'hardcover', 'hc': 'hardcover',
        }.get(edition, edition)
    extras = info.get('missing_extras')
    if isinstance(extras, list):
        if len(extras) > 500 or any(not isinstance(x, str) or not x.strip() for x in extras):
            raise ValueError('Invalid missing_extras')
        info['missing_extras'] = '; '.join(extras)
    for key in TEXT_FIELDS & info.keys():
        if not isinstance(info[key], str) or len(info[key]) > 4000:
            raise ValueError('Invalid ' + key)
    if info.get('confidence', 'manual') not in ('verified', 'manual', 'estimated'):
        raise ValueError('Invalid confidence')
    if info.get('confidence') == 'verified' and not info.get('evidence', '').strip():
        raise ValueError('Include the source for verified boundaries')
    if info.get('edition', 'paperback') not in (
            'paperback', 'hardcover', 'deluxe', 'omnibus', 'compendium', 'variant'):
        raise ValueError('Invalid edition')
    if not re.fullmatch('[a-z]{2}', info.get('language', 'en')):
        raise ValueError('Invalid language')
    if 'published' in info:
        date.fromisoformat(info['published'])
    creators = info.get('creators', {})
    if (not isinstance(creators, dict) or creators.keys() - ROLES
            or any(not isinstance(v, str) or len(v) > 4000 for v in creators.values())):
        raise ValueError('Invalid creators')
    if 'collection_cv' in info:
        positive(info['collection_cv'])
    if 'book_id' in info and positive(info['book_id']) < 1_000_000:
        raise ValueError('Invalid Pullbox book_id')
    if not book.volume and 'book_id' not in info:
        info['book_id'] = stable_id(book.isbn, info.get('collection_cv'), book.title)
    return info


def _reference(db, ref):
    if not isinstance(ref, dict):
        raise ValueError('Expected an issue reference')
    if ref.get('comicvine_id') is not None:
        if ref.keys() - {'comicvine_id', 'number', 'issue_id', 'series_id', 'series_name'}:
            raise ValueError('Unknown Pullbox reference field')
        return positive(ref['comicvine_id'])
    if ref.get('issue_id') is not None or ref.get('series_id') is not None:
        raise ValueError('Replace Pullbox local IDs with a ComicVine issue ID')
    return reference_cv(db, {k: v for k, v in ref.items() if v is not None})


def _definitions(db, volume_id, series_cv, data):
    if isinstance(data, dict) and set(data) == {'books'}:
        data = data['books']
    if not isinstance(data, list) or len(data) > 500:
        raise ValueError('Expected up to 500 books')
    series_name, series_year = db.execute('SELECT title, year FROM volumes WHERE id=?', (volume_id,)).fetchone()
    numbers = {}
    for row in db.execute("""
        SELECT i.comicvine_id, i.issue_number, v.title, v.special_version
        FROM issues i JOIN volumes v ON v.id=i.volume_id WHERE v.id=?
    """, (volume_id,)):
        cv, number, title, special = row
        if issue_kind(title, number, special) == 'issue':
            numbers[number] = cv if number not in numbers else None

    latest = max((int(n) for n in numbers if re.fullmatch(r'\d{1,6}', n)), default=-1)
    seen_ids, volumes = set(), set()
    count = 0
    for position, raw in enumerate(data, 1):
        try:
            if not isinstance(raw, dict) or raw.keys() - FIELDS:
                raise ValueError('Invalid or unknown book fields')
            refs, bounds = raw.get('issues', []), raw.get('issue_range')
            if not isinstance(refs, list) or bool(refs) == (bounds is not None):
                raise ValueError('Specify ordered issues or one inclusive issue_range')
            pending = []
            if bounds is not None:
                if (not isinstance(bounds, list) or len(bounds) != 2 or
                        any(type(n) is not int for n in bounds) or
                        not 0 <= bounds[1] - bounds[0] < 500):
                    raise ValueError('Invalid range (maximum 500 issues)')
                ids = []
                for n in range(bounds[0], bounds[1] + 1):
                    number = str(n)
                    if number in numbers and numbers[number] is not None:
                        ids.append(numbers[number])
                    elif number not in numbers and n > latest and series_year and ids:
                        # A future tail belongs to the selected native run, not
                        # another volume with the same title or issue number.
                        pending.append(f'{series_name} ({series_year}) #{number}')
                    else:
                        raise ValueError(f'Unknown or ambiguous #{n}. Specify exact ComicVine IDs')
                if pending:
                    raw = dict(raw)
                    extras = raw.get('missing_extras', '')
                    if extras is None:
                        extras = ''
                    if isinstance(extras, str):
                        extras = [x.strip() for x in extras.split(';') if x.strip()]
                    if not isinstance(extras, list) or any(not isinstance(x, str) for x in extras):
                        raise ValueError('Invalid missing_extras')
                    raw['missing_extras'] = list(dict.fromkeys(pending + extras))
            else:
                ids = [_reference(db, r) for r in refs]
            count += len(ids) + len(pending)
            if count > 5000:
                raise ValueError('Maximum 5,000 issue references per map')
            book = Definition(series_cv, raw.get('title'), tuple(ids),
                              raw.get('volume'), raw.get('isbn') or '')
            info = _metadata(raw, book)
            if book.volume:
                if book.volume in volumes:
                    raise ValueError('Duplicate TPB volume')
                volumes.add(book.volume)
            if 'book_id' in info:
                if info['book_id'] in seen_ids:
                    raise ValueError('Duplicate collection identity')
                seen_ids.add(info['book_id'])
            yield book, info
        except (ValueError, TypeError) as exc:
            # Say which book to fix: nothing is saved until all of them pass.
            title = raw.get('title') if isinstance(raw, dict) else None
            name = f' ({title[:60]})' if isinstance(title, str) and title else ''
            raise ValueError(f'Book {position}{name}: {exc}') from None


def _portable(book, info):
    result = dict(info, title=book['title'], volume=book['volume'], isbn=book['isbn'],
                  issues=[{'comicvine_id': i} for i in book['issues']])
    if not book['volume'] and 'book_id' not in result:
        # Unnumbered native books can share a title. Keep a stable address.
        result['book_id'] = stable_id('', title='kapowarr ' + str(book['id']))
    return result


def _existing(db, series_cv):
    info = {row[0]: json.loads(row[1]) for row in db.execute("""
        SELECT d.book_id, d.metadata FROM tpb_details d JOIN tpb_books b
        ON b.id=d.book_id WHERE b.series_cv=?
    """, (series_cv,))}
    return [(book, _portable(book, info.get(book['id'], {})))
            for book in read_books(db, series_cv)]


def export_map(db: Cursor, volume_id: int) -> dict:
    return {'books': [raw for _, raw in _existing(db, _series(db, volume_id))]}


def _key(raw):
    return raw.get('book_id') or raw['volume']


def _blocked(db, existing, rows, removed):
    """Name the TPBs that would make confirmation fail, with the reason."""
    result = []
    def check(book, edited):
        try:
            if edited:
                require_editable(db, book['id'])
            elif db.execute(
                    "SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')",
                    (book['id'],)).fetchone():
                raise Conflict('Wait for the active TPB operation')
        except Conflict as exc:
            result.append(dict(title=book['title'], reason=str(exc)))
    for book in removed:
        check(book, True)
    for row in rows:
        previous = existing.get(_key(row))
        if previous and previous[1] != row:
            check(previous[0], any(previous[1][k] != row[k] for k in ('title', 'volume', 'isbn', 'issues')))
    return result


def boundaries(db: Cursor, volume_id: int, data, token=None) -> dict:
    """Replace only the selected shelf, after re-resolving the reviewed snapshot."""
    series_cv = _series(db, volume_id)
    old = _existing(db, series_cv)
    existing = {_key(raw): (book, raw) for book, raw in old}
    if len(existing) != len(old):
        raise Conflict('Resolve duplicate volume numbers before importing')
    proposed = list(_definitions(db, volume_id, series_cv, data))
    # Importing bibliographic metadata must not invalidate a completed archive
    # or change its revision. Match by the shelf's stable collection identity.
    preserved = {}
    adjusted = []
    for book, info in proposed:
        row = _portable(asdict(book), info)
        previous = existing.get(_key(row))
        if previous:
            current, before = previous
            if tuple(current['issues']) == book.issues:
                built = db.execute(
                    "SELECT 1 FROM tpb_builds WHERE book_id=? AND revision=? AND recovered='{}'",
                    (current['id'], current['revision'])).fetchone()
                if built:
                    original = Definition(series_cv, current['title'], book.issues,
                                          current['volume'], current['isbn'])
                    # Do not change the title/ISBN embedded in an assembled archive.
                    if original != book:
                        preserved[_key(row)] = 'Existing assembled title and ISBN preserved'
                    book = original
                    info = {**{k: v for k, v in before.items() if k in FIELDS - {'title','isbn','volume','issues','issue_range'}}, **info}
        adjusted.append((book, info))
    proposed = adjusted
    items = resolve(db, (cv for book, _ in proposed for cv in book.issues))
    for book, _ in proposed:
        if any(items[cv].get('kind') in ('tpb', 'omnibus', 'hard-cover') for cv in book.issues):
            raise ValueError(f'{book.title}: a collection cannot be used as a single issue')
    rows = [_portable(asdict(book), info) for book, info in proposed]
    keys = {_key(row) for row in rows}
    removed = [book for book, raw in old if _key(raw) not in keys]
    # Only what saving depends on: a download moving or a monitoring change
    # between preview and confirmation must not reject the draft.
    identities = {cv: [i['issue_id'], i.get('volume_id'), i.get('kind')] for cv, i in items.items()}
    snapshot = digest([series_cv, old, rows, identities])
    if token is None:
        preview = []
        for (book, info), row in zip(proposed, rows):
            previous = existing.get(_key(row))
            change = 'Add' if previous is None else 'Keep' if previous[1] == row else 'Update'
            preview.append(dict(_describe(asdict(book), items), change=change,
                                notice=preserved.get(_key(row), ''),
                                extra_requirements=extra_requirements(db, dict(info, series_cv=series_cv)), **info))
        kept = [_key(raw) for _, raw in old if _key(raw) in keys]
        return dict(token=snapshot, books=preview, removed=[b['title'] for b in removed],
                    blocked=_blocked(db, existing, rows, removed),
                    reordered=kept != [_key(row) for row in rows if _key(row) in existing])
    if token != snapshot:
        raise Conflict('Series or draft changed. Preview again')

    db.execute('SAVEPOINT tpb_map')
    try:
        # Acquire the writer before rechecking the shelf, without holding it during I/O.
        db.execute('UPDATE tpb_books SET revision=revision WHERE 0')
        if old != _existing(db, series_cv) or series_cv != _series(db, volume_id):
            raise Conflict('Book boundaries changed. Preview again')
        for book in removed:
            require_editable(db, book['id'])
            db.execute('DELETE FROM tpb_books WHERE id=?', (book['id'],))
        for row in rows:
            previous = existing.get(_key(row))
            if previous and previous[1]['volume'] != row['volume']:
                require_editable(db, previous[0]['id'])
                db.execute('UPDATE tpb_books SET volume=NULL WHERE id=?', (previous[0]['id'],))
        changed = []
        for position, ((book, info), row) in enumerate(zip(proposed, rows)):
            previous = existing.get(_key(row))
            if previous is None:
                key = save_book(db, book)
                changed.append(key)
            else:
                current, before = previous
                key = current['id']
                if before != row and db.execute(
                        "SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')",
                        (key,)).fetchone():
                    raise Conflict('Wait for the active TPB operation: ' + current['title'])
                if any(before[k] != row[k] for k in ('title', 'volume', 'isbn', 'issues')):
                    save_book(db, book, key, current['revision'])
                if before != row:
                    changed.append(key)
            db.execute("""
                INSERT OR REPLACE INTO tpb_details(book_id, position, metadata)
                VALUES (?, ?, ?)
            """, (key, position, json.dumps(info)))
        if rows != export_map(db, volume_id)['books']:
            raise Conflict('Saved map did not match preview')
    except BaseException:
        db.execute('ROLLBACK TO tpb_map')
        raise
    finally:
        db.execute('RELEASE tpb_map')
    return {'saved': len(rows), 'changed': changed}

