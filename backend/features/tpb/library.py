"""Read-only Kapowarr adapter for Pullbox's maps.catalog and pending_match.

Adapted from Pullbox (Adam and contributors, GPL-3.0-or-later).
See docs/tpb/PORTING_MAP.md. Never dispatch work or change monitoring here.
"""

import os
import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from sqlite3 import Cursor
from typing import Dict, Iterable, Optional

from backend.base.definitions import FileConstants
from backend.features.tpb.books import positive
from backend.features.tpb.storage import memberships


def issue_kind(series: str, number: str, special: Optional[str]) -> str:
    if special in ('tpb', 'hard-cover', 'omnibus', 'one-shot'):
        return special
    marker = re.search(r'\b(annual|special)\s*$', series, re.I) or re.match(
        r'^(annual|special)\b', number, re.I)
    return marker[1].lower() if marker else 'issue'


COLLECTION_LABEL = re.compile(
    r'\b(tpb|trade paperback|omnibus|hard[ -]?cover|hc|compendium|collection|'
    r'collected|vol(ume)?\.?\s*(\d+|one|two|three))\b', re.I)
COLLECTION_DESCRIPTION = re.compile(
    r'\b(collects|collecting|reprints|reprinting|trade paperback)\b', re.I)


def volume_kind(db, volume_id: int, series: str, number: str,
                special: Optional[str]) -> str:
    """Native Kapowarr labels any older one-issue run 'tpb', which also catches
    real one-shots (e.g. "TMNT: Alpha"). Treat those as individual issues unless
    the metadata says it is a collection or the user locked that choice."""
    kind = issue_kind(series, number, special)
    if kind != 'tpb':
        return kind
    description, locked = db.execute(
        'SELECT description, special_version_locked FROM volumes WHERE id=?',
        (volume_id,)).fetchone()
    titles = [r[0] for r in db.execute(
        'SELECT title FROM issues WHERE volume_id=? LIMIT 2', (volume_id,)).fetchall()]
    if (locked or len(titles) != 1
            or COLLECTION_LABEL.search(series)
            or COLLECTION_LABEL.search(titles[0] or '')
            or COLLECTION_DESCRIPTION.search(description or '')):
        return kind
    return 'one-shot'


def reference_cv(db: Cursor, ref: dict) -> int:
    """CV is authoritative. Never substitute a different run for a missing ID."""
    fields = {'series_name', 'year', 'number', 'kind'}
    if not isinstance(ref, dict) or ref.keys() - fields - {'comicvine_id'}:
        raise ValueError('Invalid issue reference')
    if 'comicvine_id' in ref:
        return positive(ref['comicvine_id'])
    if (ref.keys() != fields or not all(isinstance(ref[k], str)
                                       and 0 < len(ref[k].strip()) <= 255
                                       for k in ('series_name', 'number', 'kind'))
            or ref['kind'] not in ('issue', 'annual', 'special', 'one-shot')):
        raise ValueError('Specify series_name, year, number and kind')
    rows = db.execute("""
        SELECT i.comicvine_id, v.title, i.issue_number, v.special_version, v.id
        FROM volumes v JOIN issues i ON i.volume_id = v.id
        WHERE v.year = ? AND v.title = ? COLLATE NOCASE
          AND i.issue_number = ? COLLATE NOCASE
    """, (positive(ref['year'], 9999), ref['series_name'].strip(),
          ref['number'].strip()))
    matches = [cv for cv, title, num, special, vid in rows
               if volume_kind(db, vid, title, num, special) == ref['kind']]
    if len(matches) != 1:
        raise ValueError('Unknown or ambiguous issue, use its ComicVine ID')
    return matches[0]


def valid_individual_file(filepath: str, folder: str) -> bool:
    """Only report physical media under the issue's own configured root."""
    if not filepath or not folder:
        return False
    try:
        path, root = Path(filepath), Path(folder)
        if not root.is_absolute() or not filepath.lower().endswith(
                FileConstants.CONTENT_EXTENSIONS):
            return False
        path.relative_to(root)
        return (root.resolve(strict=True) == root
                and path.resolve(strict=True) == path and path.is_file()
                and path.stat().st_size > 0 and os.access(path, os.R_OK))
    except (OSError, ValueError, RuntimeError):
        return False


def source_root(db, file_id, filepath, folder, shared):
    if valid_individual_file(filepath, folder):
        return folder
    if shared:
        # A crossover archive can reside under another linked series' root.
        roots = db.execute("""
            SELECT DISTINCT r.folder FROM issues_files m
            JOIN issues i ON m.issue_id=i.id JOIN volumes v ON i.volume_id=v.id
            JOIN root_folders r ON r.id=v.root_folder WHERE m.file_id=?
        """, (file_id,)).fetchall()
        for row in roots:
            if valid_individual_file(filepath, row[0]):
                return row[0]
    return None


def _coverage(entries: list, number: float) -> str:
    """download_queue stores calculated numbers or an inclusive pair."""
    state = 'none'
    for entry in entries:
        try:
            values = [float(n) for n in (entry or '').split(',')]
            if len(values) in (1, 2) and values[0] <= number <= values[-1]:
                return 'queued'
            if len(values) > 2 or values[0] > values[-1]:
                state = 'unknown'
        except ValueError:
            state = 'unknown'
    return state


def record_release_dates(db, issues):
    """Retain ComicVine store dates separately from the user's native date preference."""
    # Older native migrations may refresh metadata before TPB schema setup.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tpb_release_dates'").fetchone():
        return
    dated, undated = [], []
    for issue in issues:
        if 'store_date' not in issue:
            continue
        cv, day = issue['comicvine_id'], issue.get('store_date')
        try:
            date.fromisoformat(day)
        except (TypeError, ValueError):
            undated.append((cv,))
        else:
            dated.append((cv,day))
    db.executemany('DELETE FROM tpb_release_dates WHERE issue_cv=?',undated)
    db.executemany("""INSERT INTO tpb_release_dates VALUES (?,?)
        ON CONFLICT(issue_cv) DO UPDATE SET store_date=excluded.store_date""",dated)

def upcoming(release_date, today=None):
    """A known future release must not trigger a search before its date."""
    try:
        return date.fromisoformat(release_date) > (today or datetime.now(ZoneInfo('America/Toronto')).date())
    except (TypeError, ValueError):
        return False


def resolve(db: Cursor, ids: Iterable[int]) -> Dict[int, dict]:
    """Batch by unique issue CV, without filtering on parent or monitoring."""
    ids = list(dict.fromkeys(ids))
    result: Dict[int, dict] = {}
    if not ids:
        return result
    queue = defaultdict(list)
    for volume_id, bounds in db.execute(
            'SELECT volume_id, covered_issues FROM download_queue'):
        queue[volume_id].append(bounds)
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        placeholders = ','.join('?' for _ in batch)
        rows = db.execute(f"""
            SELECT i.comicvine_id, i.id AS issue_id, i.volume_id, i.issue_number,
                   i.calculated_issue_number, i.monitored, i.title AS issue_title, COALESCE(d.store_date,i.date) AS release_date, d.store_date, v.title, v.year,
                   v.special_version, v.monitored AS series_monitored,
                   r.folder, f.filepath, f.id AS file_id,
                   EXISTS(SELECT 1 FROM issues_files other
                          WHERE other.file_id = f.id AND other.issue_id <> i.id)
                   AS shared
            FROM issues i JOIN volumes v ON v.id = i.volume_id
            JOIN root_folders r ON r.id = v.root_folder
            LEFT JOIN tpb_release_dates d ON d.issue_cv=i.comicvine_id
            LEFT JOIN issues_files link ON link.issue_id = i.id
            LEFT JOIN files f ON f.id = link.file_id
            WHERE i.comicvine_id IN ({placeholders})
            ORDER BY i.comicvine_id, f.id
        """, batch).fetchall()
        for row in rows:
            cv = row['comicvine_id']
            if cv not in result:
                result[cv] = dict(
                    comicvine_id=cv, issue_id=row['issue_id'],
                    volume_id=row['volume_id'], series_name=row['title'],
                    year=row['year'], number=row['issue_number'],
                    title=row['issue_title'], release_date=row['release_date'],
                    release_date_kind='store' if row['store_date'] else 'catalog', upcoming=upcoming(row['release_date']),
                    kind=volume_kind(db, row['volume_id'], row['title'],
                                     row['issue_number'], row['special_version']),
                    monitored=bool(row['monitored']),
                    series_monitored=bool(row['series_monitored']),
                    acquisition=_coverage(queue[row['volume_id']],
                                          row['calculated_issue_number']),
                    file_ids=[], shared_file_ids=[], owned=False,
                    verified_tpb_ids=[])
            item = result[cv]
            if source_root(db, row['file_id'], row['filepath'], row['folder'], row['shared']):
                item['owned'] = True
                key = 'shared_file_ids' if row['shared'] else 'file_ids'
                item[key].append(row['file_id'])
    for cv in ids:
        if cv not in result:
            result[cv] = dict(comicvine_id=cv, issue_id=None, monitored=None,
                              series_monitored=None, acquisition='unknown',
                              file_ids=[], shared_file_ids=[], owned=False,
                              verified_tpb_ids=[])
    for cv, sources in memberships(db, ids).items():
        result[cv]['verified_tpb_ids'] = sorted(set(sources.values()))
        result[cv]['owned'] = True
    return result



def series_key(name):
    # Annuals may include the publication year in their actual CV title.
    # The caller must still require the exact run year for automatic matching.
    name = re.sub(r'\s+\d{4}\s+annual$', ' Annual', name, flags=re.I)
    name = re.sub(r'\s+annual\s+\(?\d{4}\)?$', ' Annual', name, flags=re.I)
    return " ".join(re.findall(r"\w+", name.casefold()))


def extra_requirements(db, metadata):
    """Resolve portable extra references without guessing a run or reading order.

    A mismatched year can be reviewed explicitly (e.g. a resumed series).
    Unparseable notes remain unresolved rather than disappearing.
    """
    raw = metadata.get('missing_extras') or ''
    if not isinstance(raw, str):
        return []
    requirements = []
    parent = db.execute("SELECT title,year,comicvine_id FROM volumes WHERE comicvine_id=?",
                        (metadata.get('series_cv'),)).fetchone()
    for label in dict.fromkeys(x.strip() for x in raw.split(';') if x.strip()):
        m = re.fullmatch(r'(.+?)\s*#\s*(\d{1,6})', label)
        options = []
        year = None
        name = label
        number = ''
        if m:
            name, number = m.groups()
            run = re.fullmatch(r'(.+?)\s*\((\d{4})\)', name)
            if run:
                name, year = run[1], int(run[2])
            if year is None:
                annual = re.fullmatch(r'(.+?)\s+(\d{4})\s+annual', name, flags=re.I)
                if not annual:
                    annual = re.fullmatch(r'(.+?\s+annual)\s+(\d{4})', name, flags=re.I)
                if annual:
                    year = int(annual[2])
                    name = annual[1] if annual[1].lower().endswith(' annual') else annual[1] + ' Annual'
            same_parent = bool(parent and series_key(name) == series_key(parent[0]) and
                               (year is None or year == parent[1]))
            if same_parent:
                year = parent[1]
            rows = db.execute("""
                SELECT i.comicvine_id, v.title, v.year, i.issue_number, v.special_version, v.comicvine_id, v.id
                FROM volumes v JOIN issues i ON i.volume_id=v.id
                WHERE i.issue_number=? COLLATE NOCASE
            """, (number,)).fetchall()
            rows = [row for row in rows if series_key(row[1]) == series_key(name)]
            if len(rows) <= 100:
                options = [dict(comicvine_id=cv, series_name=title, year=run_year,
                                number=num, exact_year=year is None or year == run_year)
                           for cv, title, run_year, num, special, series_cv, vid in rows
                           if (not same_parent or series_cv == parent[2]) and volume_kind(db, vid, title, num, special) not in ('tpb','hard-cover','omnibus')]
        exact = [o for o in options if o['exact_year']]
        # The current series can have an older homonym with the same number.
        # New ISBN drafts store the target run year; keep a missing issue pending.
        # Catalog evidence without a run year is not enough to resolve an annual.
        confirmed_year = year is not None or 'Catalog lists:' not in (metadata.get('evidence') or '')
        requirements.append(dict(label=label, series_name=name, year=year, number=number, pending=not exact,
                                 watchable=bool(year), matches=options, selected_cv=exact[0]['comicvine_id'] if len(exact) == 1 and confirmed_year else None))
    items = resolve(db, (o['comicvine_id'] for r in requirements for o in r['matches']))
    for requirement in requirements:
        requirement['matches'] = [dict(items[o['comicvine_id']], exact_year=o['exact_year'])
                                  for o in requirement['matches']]
        requirement['item'] = items.get(requirement['selected_cv'])
    return requirements
