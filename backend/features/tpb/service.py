"""Manual TPBs. Resolve from the native library on every read and preview."""

import json
from dataclasses import asdict
from sqlite3 import Cursor
from typing import List, Optional

from backend.features.tpb.books import (Definition, positive, read_books,
                                        save_book)
from backend.features.tpb.library import reference_cv, resolve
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
    return [_describe(book, items) for book in books]


def manual_book(db: Cursor, volume_id: int, data: dict, *, preview: bool,
                book_id: Optional[int] = None) -> dict:
    fields = {'title', 'volume', 'isbn', 'issues'}
    if book_id is not None:
        fields.add('revision')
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
        result['id'] = save_book(db, book, book_id, revision)
        result['revision'] = (revision or 0) + 1
    return result

