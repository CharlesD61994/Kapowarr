"""Manual TPBs. Resolve from the native library on every read and preview."""

import json
import re
from dataclasses import asdict
from sqlite3 import Cursor
from typing import List, Optional

from backend.features.tpb.books import (Conflict, Definition, positive, read_books,
                                        save_book)
from backend.features.tpb.library import extra_requirements, reference_cv, resolve, series_key, record_release_dates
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
    selected_covers = {row[0]: dict(width=row[1], height=row[2], sha=row[3]) for row in db.execute("""
        SELECT c.book_id,c.width,c.height,c.sha FROM tpb_covers c JOIN tpb_books b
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
    if preview:
        fields.add('pending_issues')
    if book_id is not None:
        fields.update(('revision', 'extra_choices', 'pending_issues', 'dropped_extras'))
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValueError('Invalid book fields')
    refs = data.get('issues')
    if not isinstance(refs, list) or not 1 <= len(refs) <= 500:
        raise ValueError('Select 1 to 500 issues')
    book = Definition(_series(db, volume_id), data.get('title'),
                      tuple(reference_cv(db, ref) for ref in refs),
                      data.get('volume'), data.get('isbn', ''))
    items = resolve(db, book.issues)
    # An imported book may already list issues whose series is not added yet.
    # Keeping those must not prevent adding others.
    known = {row[0] for row in db.execute("""
        SELECT m.issue_cv FROM tpb_members m JOIN tpb_books b ON b.id=m.book_id
        WHERE b.series_cv=?
    """, (book.series_cv,))}
    absent = [cv for cv, i in items.items()
              if i['issue_id'] is None and not i['verified_tpb_ids'] and cv not in known]
    if absent:
        raise ValueError('Issue not in the library: ComicVine ' + ', '.join(map(str, absent[:5])))
    if any(i.get('kind') in ('tpb', 'hard-cover', 'omnibus') for i in items.values()):
        raise ValueError('Collection requires a verified issue index')
    result = _describe(asdict(book), items)
    if preview and data.get('pending_issues'):
        labels = data['pending_issues']
        if (not isinstance(labels, list) or len(labels) > 500 or
                any(not isinstance(label, str) or not label.strip() or len(label) > 255 or ';' in label
                    for label in labels) or len('; '.join(labels)) > 4000):
            raise ValueError('Invalid pending issues')
        labels = '; '.join(dict.fromkeys(labels))
        result['missing_extras'] = labels
        result['extra_requirements'] = extra_requirements(db, dict(series_cv=book.series_cv, missing_extras=labels))
    if not preview:
        revision = data.get('revision')
        db.execute('SAVEPOINT tpb_manual')
        try:
            db.execute('UPDATE tpb_books SET revision=revision WHERE 0')
            pending = data.get('pending_issues', [])
            if (not isinstance(pending, list) or len(pending) > 100 or
                    any(not isinstance(label, str) or len(label) > 255 or
                        not re.fullmatch(r'[^;\n]+\s+#\s*\d{1,6}', label) for label in pending)):
                raise ValueError('Use Series (year) #number for pending issues')
            metadata = None
            if book_id is not None and ('extra_choices' in data or pending):
                info = db.execute('SELECT position,metadata FROM tpb_details WHERE book_id=?', (book_id,)).fetchone()
                metadata = json.loads(info[1]) if info else {}
                if 'extra_choices' in data:
                    required = extra_requirements(db, dict(metadata, series_cv=book.series_cv))
                    choices = data['extra_choices']
                    chosen = [cv for cv in choices if cv is not None] if isinstance(choices, list) else []
                    if (not required or not isinstance(choices, list) or len(choices) != len(required)
                            or any(type(cv) is not int for cv in chosen) or len(set(chosen)) != len(chosen)
                            or any(cv is not None and (cv not in book.issues or cv not in
                                    {o['comicvine_id'] for o in r['matches']}) for cv, r in zip(choices, required))):
                        raise Conflict('Confirm the exact issue and series before saving')
                    dropped = data.get('dropped_extras', [])
                    if (not isinstance(dropped, list) or any(not isinstance(x, str) for x in dropped)
                            or set(dropped) - {r['label'] for r in required}
                            or any(cv is not None and r['label'] in dropped for cv, r in zip(choices, required))):
                        raise Conflict('Extra issues changed. Refresh the TPB.')
                    metadata['missing_extras'] = '; '.join(
                        r['label'] for cv,r in zip(choices,required) if cv is None and r['label'] not in dropped)
                labels = [x.strip() for x in metadata.get('missing_extras', '').split(';') if x.strip()]
                labels = list(dict.fromkeys(labels + pending))
                if len('; '.join(labels)) > 4000:
                    raise ValueError('Too many pending issues')
                if labels:
                    metadata['missing_extras'] = '; '.join(labels)
                else:
                    metadata.pop('missing_extras', None)
                metadata['confidence'] = 'manual'
            result['id'] = save_book(db, book, book_id, revision)
            if metadata is not None:
                position = info[0] if info else 500
                db.execute('INSERT OR REPLACE INTO tpb_details(book_id,position,metadata) VALUES (?,?,?)',
                           (book_id, position, json.dumps(metadata)))
            result['revision'] = (revision or 0) + 1
        except BaseException:
            db.execute('ROLLBACK TO tpb_manual')
            raise
        finally:
            db.execute('RELEASE tpb_manual')
    return result



def resolve_extra(db, volume_id, book_id, data, *, automatic=False):
    """Register an exact TPB dependency without monitoring a complete run.

    A user must explicitly choose when the catalog has ambiguous editions or
    a different start year. Membership/order still requires boundary review.
    """
    from asyncio import run
    from backend.base.definitions import MonitorScheme, SpecialVersion
    from backend.base.custom_exceptions import VolumeAlreadyAdded
    from backend.implementations.comicvine import ComicVine
    from backend.implementations.volumes import Library
    from backend.implementations.file_matching import scan_files

    if not isinstance(data, dict) or set(data) - {'label', 'series_cv'} or not isinstance(data.get('label'), str):
        raise ValueError('Select a missing TPB issue')
    book = shelf(db, volume_id, book_id)[0]
    req = next((r for r in book.get('extra_requirements', []) if r['label'] == data['label']), None)
    if not req or not req['number']:
        raise ValueError('This issue needs a valid series name and issue number')
    selected = data.get('series_cv')
    if selected is not None:
        positive(selected)
    parent = db.execute('SELECT comicvine_id,title,year FROM volumes WHERE id=?', (volume_id,)).fetchone()
    parent_run = (series_key(parent[1]) == series_key(req['series_name']) and
                  (req['year'] is None or req['year'] == parent[2]))
    if automatic and req['year'] is None and not parent_run:
        return {'pending': True, 'message': 'Confirm the series year to enable automatic monitoring.'}
    if req['item'] and selected is None and (not parent_run or req['item']['volume_id'] == volume_id):
        return {'item': req['item']}
    def choice(cv, name, year):
        return dict(series_cv=cv, series_name=name, year=year)
    def canonicalize(series_name, year):
        # An explicitly selected different run becomes the canonical pending
        # reference. Do not remove it or change the confirmed reading order.
        if req['year'] != year and selected is not None:
            row = db.execute('SELECT metadata FROM tpb_details WHERE book_id=?', (book_id,)).fetchone()
            if not row:
                raise Conflict('Extra issues changed. Refresh the TPB.')
            raw = row[0]
            info = json.loads(raw)
            canonical = series_name + (f" ({year})" if year else "") + f" #{req['number']}"
            labels = [x.strip() for x in info.get('missing_extras', '').split(';') if x.strip()]
            if req['label'] not in labels:
                raise Conflict('Extra issues changed. Refresh the TPB.')
            info['missing_extras'] = '; '.join(canonical if x == req['label'] else x for x in labels)
            db.execute('UPDATE tpb_details SET metadata=? WHERE book_id=? AND metadata=?',
                       (json.dumps(info), book_id, raw))
            if db.rowcount != 1:
                raise Conflict('Extra issues changed. Refresh the TPB.')
    def finish(item, year):
        canonicalize(item['series_name'], year)
        return {'item': item}
    local = []
    for item in req['matches']:
        cv = db.execute('SELECT comicvine_id FROM volumes WHERE id=?', (item['volume_id'],)).fetchone()[0]
        local.append((cv, item))
        if selected == cv:
            return finish(item, item['year'])
    # Match the actual native metadata, never a similarly named unrelated run.
    # A local alternative is useful even if the remote provider is unavailable.
    if local and selected is None and not parent_run and not automatic:
        return {'choices': [choice(cv, item['series_name'], item['year']) for cv, item in local]}
    cv_api = ComicVine()
    if parent_run and selected is None:
        candidates = [dict(comicvine_id=parent[0], title=parent[1], year=parent[2])]
    elif automatic:
        # Prefer the already-known exact run, even if it has no issues yet.
        candidates = [dict(comicvine_id=cv,title=title,year=year)
                      for cv,title,year in db.execute(
                          "SELECT comicvine_id,title,year FROM volumes WHERE year=? "
                          "AND COALESCE(special_version,'') NOT IN ('tpb','hard-cover','omnibus')",
                          (req['year'],)).fetchall()
                      if series_key(title) == series_key(req['series_name'])]
        if not candidates:
            # Exact year only; even a unique older annual is not a substitute.
            candidates = [v for v in run(cv_api.search_volumes(req['series_name']))
                          if series_key(v['title']) == series_key(req['series_name'])
                          and v['year'] == req['year'] and not v.get('translated')]
    else:
        candidates = [v for v in run(cv_api.search_volumes(req['series_name']))
                      if series_key(v['title']) == series_key(req['series_name']) and not v.get('translated')]
    candidates = list({v['comicvine_id']: v for v in candidates}.values())
    if selected is None:
        exact = [v for v in candidates if req['year'] is None or v['year'] == req['year']]
        if len(exact) != 1 or (req['year'] is None and not parent_run and 'Catalog lists:' in (book.get('evidence') or '')):
            if not candidates:
                return {'pending': True, 'message': 'Not listed in ComicVine yet. Kept as a required issue.'}
            return {'choices': [choice(v['comicvine_id'], v['title'], v['year']) for v in exact or candidates]}
        candidate = exact[0]
    else:
        candidate = next((v for v in candidates if v['comicvine_id'] == selected), None)
        if not candidate:
            raise ValueError('Selected series is not an exact title match')
    cv = candidate['comicvine_id']
    metadata = run(cv_api.fetch_volume(cv))
    if series_key(metadata['title']) != series_key(req['series_name']) or metadata['comicvine_id'] != cv or (automatic and req['year'] is not None and metadata['year'] != req['year']):
        raise ValueError('Catalog returned a different series')
    matching = [i for i in metadata['issues'] or [] if str(i['issue_number']) == req['number']]
    if len(matching) != 1:
        if selected is not None:
            canonicalize(metadata['title'], metadata['year'])
        if automatic or parent_run or selected is not None:
            return {'pending': True, 'message': 'Issue not listed for this run yet. Kept as a required issue.'}
        others = [v for v in candidates if v['comicvine_id'] != cv]
        if selected is None and others:
            return {'choices': [choice(v['comicvine_id'], v['title'], v['year']) for v in others]}
        raise LookupError('This series run does not contain the requested issue. Check its start year.')
    issue = matching[0]
    # Native Kapowarr assumes an older single-issue run is a TPB. A clearly
    # named special/annual is a standalone issue, not a collected edition.
    special = (SpecialVersion.ONE_SHOT if re.search(r'\bspecial(?:\s+\(?\d{4}\)?)?$', metadata['title'], re.I)
               else SpecialVersion.NORMAL if re.search(r'\bannual(?:\s+\(?\d{4}\)?)?$', metadata['title'], re.I)
               else None)
    if re.search(r'\b(?:omnibus|hardcover|hard.cover|trade paperback|vol(?:ume)?\.?\s+\d+)\b',
                 metadata['title'], re.I):
        special = None
    existing = db.execute('SELECT id FROM volumes WHERE comicvine_id=?', (cv,)).fetchone()
    if existing:
        target = existing[0]
        # An already-added run may not have had a metadata refresh yet.
        db.execute("""INSERT OR IGNORE INTO issues
            (volume_id,comicvine_id,issue_number,calculated_issue_number,title,date,description,monitored)
            VALUES (?,?,?,?,?,?,?,0)""", (target, issue['comicvine_id'], issue['issue_number'],
            issue['calculated_issue_number'], issue['title'], issue['date'], issue['description']))
        if special is not None:
            db.execute("UPDATE volumes SET special_version=?,special_version_locked=1 WHERE id=? AND special_version='tpb' AND NOT special_version_locked",
                       (special.value, target))
        scan_files(target, del_unmatched_files=False)
    else:
        root = db.execute('SELECT root_folder FROM volumes WHERE id=?', (volume_id,)).fetchone()[0]
        try:
            target = Library.add(cv, root, False, MonitorScheme.NONE, False,
                                 metadata=metadata, reference_only=True, special_version=special)
        except VolumeAlreadyAdded:
            # Another request added the same run. Repeat safely.
            raise Conflict('Series already added. Tap search again to resolve the issue.')
    record_release_dates(db, [issue])
    item = resolve(db, [issue['comicvine_id']])[issue['comicvine_id']]
    if item['issue_id'] is None or item['volume_id'] != target or item.get('kind') in ('tpb','hard-cover','omnibus'):
        raise Conflict('Could not resolve the individual issue in the selected series')
    return finish(item, metadata['year'])
