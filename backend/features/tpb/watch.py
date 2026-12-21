"""Watch required TPB issues, without broadening the native series monitor.

A pending label is an acquisition requirement, not permission to guess its
series or position in the archive. Only confirmed CV IDs or exact run years
are eligible. The native search pipeline handles downloads.
"""
import json
import logging
from time import time

from backend.features.tpb.library import extra_requirements, resolve
from backend.features.tpb.service import resolve_extra

log = logging.getLogger(__name__)

# Limit the work of each scheduled run and rotate through large shelves.
MAX_CHECKS = 12
ELIGIBLE = """FROM tpb_books b JOIN volumes v ON v.comicvine_id=b.series_cv
    LEFT JOIN tpb_details d ON d.book_id=b.id
    WHERE NOT EXISTS (SELECT 1 FROM tpb_publications p WHERE p.book_id=b.id AND p.active=1)
      AND NOT EXISTS (SELECT 1 FROM tpb_jobs j WHERE j.book_id=b.id
                      AND j.status IN ('queued','running'))
      AND (d.metadata IS NULL OR COALESCE(json_extract(d.metadata,'$.confidence'),'')<>'estimated')"""


def has_pending(db):
    return bool(db.execute("SELECT 1 " + ELIGIBLE + """ AND (
        COALESCE(json_extract(d.metadata,'$.missing_extras'),'')<>''
        OR EXISTS (SELECT 1 FROM tpb_members m JOIN issues i ON i.comicvine_id=m.issue_cv
                   WHERE m.book_id=b.id AND i.volume_id<>v.id
                   AND NOT EXISTS (SELECT 1 FROM issues_files f WHERE f.issue_id=i.id)))
        LIMIT 1""").fetchone())


def _targets(db):
    for key, vid, series, rev, raw in db.execute(
            'SELECT b.id,v.id,b.series_cv,b.revision,d.metadata ' + ELIGIBLE).fetchall():
        metadata = json.loads(raw) if raw else {}
        for cv, in db.execute("""SELECT m.issue_cv FROM tpb_members m JOIN issues i
                ON i.comicvine_id=m.issue_cv WHERE m.book_id=? AND i.volume_id<>?""",
                (key, vid)).fetchall():
            yield (key, vid, rev, 'cv:' + str(cv), cv)
        for req in extra_requirements(db, dict(metadata, series_cv=series)):
            if req['watchable'] and req['number']:
                yield (key, vid, rev, 'label:' + req['label'], req)


def _still_required(db, key, revision, reference):
    row = db.execute("""SELECT b.revision,d.metadata FROM tpb_books b
        LEFT JOIN tpb_details d ON d.book_id=b.id WHERE b.id=?
        AND NOT EXISTS (SELECT 1 FROM tpb_publications p WHERE p.book_id=b.id AND p.active=1)""",
        (key,)).fetchone()
    if not row or row[0] != revision:
        return False
    meta = json.loads(row[1]) if row[1] else {}
    if meta.get('confidence') == 'estimated':
        return False
    if reference.startswith('cv:'):
        return bool(db.execute('SELECT 1 FROM tpb_members WHERE book_id=? AND issue_cv=?',
                               (key, int(reference[3:]))).fetchone())
    return reference[6:] in [x.strip() for x in meta.get('missing_extras','').split(';')]


def run(db, *, search, stopping=lambda: False, resolve_pending=resolve_extra):
    """Return native download task results. Retry missing issues on later ticks."""
    checks = {(key, ref): checked for key, ref, checked in db.execute(
        'SELECT book_id,reference,checked FROM tpb_watch_checks')}
    targets = sorted(_targets(db), key=lambda t: (checks.get((t[0],t[3]),0),t[0],t[3]))
    downloads, seen = [], set()
    processed = 0
    for key, parent, rev, ref, value in targets:
        if stopping() or processed >= MAX_CHECKS:
            break
        if not _still_required(db, key, rev, ref):
            continue
        # Already known items are cheap to check, without contacting ComicVine.
        item = (resolve(db,[value])[value] if isinstance(value,int) else value['item'])
        if item and (item['owned'] or item.get('upcoming') or item.get('acquisition') != 'none'):
            continue
        processed += 1
        db.execute("""INSERT INTO tpb_watch_checks VALUES (?,?,?)
            ON CONFLICT(book_id,reference) DO UPDATE SET checked=excluded.checked""",
            (key,ref,int(time())))
        db.connection.commit()
        try:
            if item is None and not isinstance(value,int):
                item = resolve_pending(db, parent, key, {'label':value['label']}, automatic=True).get('item')
                db.connection.commit()
            if not item or not item.get('issue_id') or item['comicvine_id'] in seen:
                continue
            # Resolve again after adding the exact reference, avoid duplicates
            # and future-dated releases even when the source series is unmonitored.
            cv = item['comicvine_id']
            item = resolve(db,[cv])[cv]
            if (item['owned'] or item.get('upcoming') or item['acquisition'] != 'none'
                    or not _still_required(db,key,rev,ref)):
                continue
            seen.add(cv)
            results = search(item['volume_id'],item['issue_id'],explicit=True)
            latest = resolve(db,[cv])[cv]
            if (_still_required(db,key,rev,ref) and not stopping() and not latest['owned']
                    and not latest.get('upcoming') and latest['acquisition'] == 'none'):
                downloads.extend((r['link'], r['indexer_id'],item['volume_id'],item['issue_id'])
                                 for r in results)
        except Exception:
            log.exception('TPB required issue check failed for book %s (%s)',key,ref)
            db.connection.rollback()
    return downloads
