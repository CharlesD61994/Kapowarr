"""Manual TPBs. Resolve from the native library on every read and preview."""

import json
from dataclasses import asdict
from sqlite3 import Cursor
from typing import List, Optional

from backend.features.tpb.books import (Conflict, Definition, positive, read_books,
                                        save_book)
from backend.features.tpb.library import extra_requirements, reference_cv, resolve
from backend.features.tpb.storage import builds, jobs


def _series(db: Cursor, volume_id: int) -> int:
    row = db.execute('SELECT comicvine_id FROM volumes WHERE id = ?',
                     (positive(volume_id),)).fetchone()
    if not row:
        raise LookupError('Volume not found')
    return row[0]


def _describe(book: dict, items: dict) -> dict:
    members = [items[cv] for cv in book['issues']]
    return dict(book, issues=members, owned_count=sum(i['owned'] for i in members),
                individual_count=sum(bool(i['file_ids']) for i in members))


def shelf(db: Cursor, volume_id: int, book_id: Optional[int] = None) -> List[dict]:
    if book_id is not None:
        positive(book_id)
    books = read_books(db, _series(db, volume_id), book_id)
    if book_id is not None and not books:
        raise LookupError('TPB not found')
    items = resolve(db, (cv for book in books for cv in book['issues']))
    if not books:
        return []
    tasks, artifacts = jobs(db, books[0]['series_cv']), builds(db, books[0]['series_cv'])
    selected_covers = {row[0]: dict(width=row[1], height=row[2]) for row in db.execute("""
        SELECT c.book_id,c.width,c.height FROM tpb_covers c JOIN tpb_books b
        ON b.id=c.book_id AND b.revision=c.revision AND b.isbn=c.isbn WHERE b.series_cv=?
    """, (books[0]['series_cv'],))}
    details = {row[0]: json.loads(row[1]) for row in db.execute("""
        SELECT d.book_id,d.metadata FROM tpb_details d JOIN tpb_books b
        ON b.id=d.book_id WHERE b.series_cv=?
    """, (books[0]['series_cv'],))}
    for book in books:
        book.update(details.get(book['id'], {}))
        if book['id'] in selected_covers:
            book['cover'] = selected_covers[book['id']]
        if book['id'] in tasks:
            book['job'] = tasks[book['id']]
        if book['id'] in artifacts:
            book['build'] = artifacts[book['id']]
    result = []
    for book in books:
        described = _describe(book, items)
        if book.get('missing_extras'):
            described['extra_requirements'] = extra_requirements(db, book)
        result.append(described)
    return result


def manual_book(db: Cursor, volume_id: int, data: dict, *, preview: bool,
                book_id: Optional[int] = None) -> dict:
    fields = {'title', 'volume', 'isbn', 'issues'}
    if book_id is not None:
        fields.update(('revision', 'extra_choices'))
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValueError('Invalid book fields')
    refs = data.get('issues')
    if not isinstance(refs, list) or not 1 <= len(refs) <= 500:
        raise ValueError('Select 1 to 500 issues')
    book = Definition(_series(db, volume_id), data.get('title'),
                      tuple(reference_cv(db, ref) for ref in refs),
                      data.get('volume'), data.get('isbn', ''))
    items = resolve(db, book.issues)
    if any(i['issue_id'] is None and not i['verified_tpb_ids'] for i in items.values()):
        raise ValueError('Issue not in the library')
    if any(i.get('kind') in ('tpb', 'hard-cover', 'omnibus') for i in items.values()):
        raise ValueError('Collection requires a verified issue index')
    result = _describe(asdict(book), items)
    if not preview:
        revision = data.get('revision')
        db.execute('SAVEPOINT tpb_manual')
        try:
            db.execute('UPDATE tpb_books SET revision=revision WHERE 0')
            if book_id is not None and 'extra_choices' in data:
                info = db.execute('SELECT metadata FROM tpb_details WHERE book_id=?', (book_id,)).fetchone()
                metadata = json.loads(info[0]) if info else {}
                required = extra_requirements(db, metadata)
                choices = data['extra_choices']
                if (not required or not isinstance(choices, list) or len(choices) != len(required)
                        or any(type(cv) is not int for cv in choices) or len(set(choices)) != len(choices)
                        or any(cv not in book.issues or cv not in {o['comicvine_id'] for o in r['matches']}
                               for cv, r in zip(choices, required))):
                    raise Conflict('Confirm every extra issue and its series before saving')
                metadata.pop('missing_extras', None)
                # Explicit operator review, not a publisher-certified page order.
                metadata['confidence'] = 'manual'
                db.execute('UPDATE tpb_details SET metadata=? WHERE book_id=?',
                           (json.dumps(metadata), book_id))
            result['id'] = save_book(db, book, book_id, revision)
            result['revision'] = (revision or 0) + 1
        except BaseException:
            db.execute('ROLLBACK TO tpb_manual')
            raise
        finally:
            db.execute('RELEASE tpb_manual')
    return result

