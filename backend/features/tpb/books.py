"""Versioned, ordered book definitions, independent of native row lifetimes.

Adapted from Pullbox models/tpb.py and services/tpb/maps.py (Adam and
contributors, GPL-3.0-or-later). See docs/tpb/PORTING_MAP.md.
"""

import re
from dataclasses import dataclass
from sqlite3 import Cursor
from typing import List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS tpb_books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_cv INTEGER NOT NULL CHECK (series_cv > 0),
    title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 230),
    volume INTEGER CHECK (volume BETWEEN 1 AND 999999),
    isbn TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0)
);
CREATE INDEX IF NOT EXISTS tpb_series ON tpb_books(series_cv);
CREATE TABLE IF NOT EXISTS tpb_members (
    book_id INTEGER NOT NULL REFERENCES tpb_books(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position BETWEEN 0 AND 499),
    issue_cv INTEGER NOT NULL CHECK (issue_cv > 0),
    PRIMARY KEY (book_id, position),
    UNIQUE (book_id, issue_cv)
);
CREATE INDEX IF NOT EXISTS tpb_issue ON tpb_members(issue_cv);
CREATE TABLE IF NOT EXISTS tpb_details (
    book_id INTEGER PRIMARY KEY REFERENCES tpb_books(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tpb_cover_assets (
    sha TEXT PRIMARY KEY,
    data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS tpb_covers (
    book_id INTEGER NOT NULL REFERENCES tpb_books(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    isbn TEXT NOT NULL,
    sha TEXT NOT NULL REFERENCES tpb_cover_assets(sha),
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(book_id, revision)
);
CREATE TABLE IF NOT EXISTS tpb_jobs (
    book_id INTEGER PRIMARY KEY REFERENCES tpb_books(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL,
    error TEXT,
    checks TEXT NOT NULL DEFAULT '[]',
    staged TEXT
);
CREATE TABLE IF NOT EXISTS tpb_cover_updates (
    book_id INTEGER PRIMARY KEY REFERENCES tpb_books(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    isbn TEXT NOT NULL,
    sha TEXT NOT NULL REFERENCES tpb_cover_assets(sha),
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tpb_imports (
    book_id INTEGER PRIMARY KEY REFERENCES tpb_books(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    path TEXT NOT NULL,
    stamp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tpb_publications (
    book_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    sha TEXT NOT NULL,
    stamp TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS tpb_originals (
    book_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    issue_cv INTEGER NOT NULL,
    sha TEXT NOT NULL,
    PRIMARY KEY(book_id,path)
);
CREATE TABLE IF NOT EXISTS tpb_builds (
    book_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    sha TEXT NOT NULL,
    stamp TEXT NOT NULL,
    recovered TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(book_id, revision)
);
CREATE TABLE IF NOT EXISTS tpb_parts (
    book_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    issue_cv INTEGER NOT NULL,
    PRIMARY KEY(book_id, revision, issue_cv),
    FOREIGN KEY(book_id, revision) REFERENCES tpb_builds(book_id, revision)
);
CREATE INDEX IF NOT EXISTS tpb_parts_issue ON tpb_parts(issue_cv);
CREATE TABLE IF NOT EXISTS tpb_release_dates (
    issue_cv INTEGER PRIMARY KEY REFERENCES issues(comicvine_id) ON DELETE CASCADE,
    store_date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tpb_watch_checks (
    book_id INTEGER NOT NULL REFERENCES tpb_books(id) ON DELETE CASCADE,
    reference TEXT NOT NULL,
    checked INTEGER NOT NULL,
    PRIMARY KEY(book_id, reference)
);
CREATE TABLE IF NOT EXISTS tpb_issue_placement (
    series_cv INTEGER NOT NULL,
    issue_cv INTEGER NOT NULL,
    book_id INTEGER NOT NULL REFERENCES tpb_books(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK(side IN ('before','after')),
    PRIMARY KEY(series_cv,issue_cv)
);
CREATE TABLE IF NOT EXISTS tpb_komga_pending (
    volume_id INTEGER PRIMARY KEY REFERENCES volumes(id) ON DELETE CASCADE,
    generation INTEGER NOT NULL DEFAULT 1,
    last_scan INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT ''
);
"""


class Conflict(Exception):
    """A stale revision or a conflicting definition."""


def positive(value: int, limit: int = 2**53 - 1) -> int:
    if type(value) is not int or not 1 <= value <= limit:
        raise ValueError('Expected a positive integer')
    return value


def isbn_checksum(value: str) -> str:
    """Pullbox Book.isbn_checksum with ASCII-only input and no Pydantic."""
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('Invalid ISBN')
    code = re.sub(r'[\s-]', '', value.upper())
    if not code:
        return ''
    if re.fullmatch(r'[0-9]{9}[0-9X]', code):
        if sum((10 - i) * (10 if n == 'X' else int(n))
               for i, n in enumerate(code)) % 11:
            raise ValueError('Invalid ISBN-10')
        code = '978' + code[:9]
        code += str(-sum(int(n) * (1 + 2 * (i % 2))
                         for i, n in enumerate(code)) % 10)
    if not re.fullmatch(r'97[89][0-9]{10}', code) or sum(
        int(n) * (1 + 2 * (i % 2)) for i, n in enumerate(code)
    ) % 10:
        raise ValueError('Invalid ISBN-13')
    return code


@dataclass(frozen=True)
class Definition:
    series_cv: int
    title: str
    issues: Tuple[int, ...]
    volume: Optional[int] = None
    isbn: str = ''

    def __post_init__(self) -> None:
        positive(self.series_cv)
        if self.volume is not None:
            positive(self.volume, 999999)
        if (not isinstance(self.title, str) or '\x00' in self.title
                or not 1 <= len(self.title.strip()) <= 230):
            raise ValueError('Invalid title')
        object.__setattr__(self, 'title', self.title.strip())
        object.__setattr__(self, 'isbn', isbn_checksum(self.isbn))
        if not 1 <= len(self.issues) <= 500:
            raise ValueError('Expected 1 to 500 issues')
        if len({positive(i) for i in self.issues}) != len(self.issues):
            raise ValueError('Duplicate issue')


def read_books(db: Cursor, series_cv: int, book_id: Optional[int] = None) -> List[dict]:
    rows = db.execute("""
        SELECT b.*, m.issue_cv FROM tpb_books b
        JOIN tpb_members m ON m.book_id = b.id
        WHERE b.series_cv = ? AND (? IS NULL OR b.id = ?)
        ORDER BY COALESCE((SELECT position FROM tpb_details WHERE book_id=b.id), 500),
                 b.id, m.position
    """, (series_cv, book_id, book_id))
    books: List[dict] = []
    for row in rows:
        if not books or books[-1]['id'] != row['id']:
            book = dict(row)
            del book['issue_cv']
            book['issues'] = []
            books.append(book)
        books[-1]['issues'].append(row['issue_cv'])
    return books


def require_editable(db, book_id):
    if db.execute("""
        SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')
    """, (book_id,)).fetchone():
        raise Conflict('Wait for the active TPB operation')
    if db.execute("""
        SELECT 1 FROM tpb_builds a JOIN tpb_books b
        ON a.book_id=b.id AND a.revision=b.revision
        WHERE b.id=? AND a.recovered='{}'
    """, (book_id,)).fetchone():
        raise Conflict('Disassemble the current TPB before changing its boundaries')


def save_book(db: Cursor, book: Definition, book_id: Optional[int] = None,
              revision: Optional[int] = None) -> int:
    """Keep all writes inside a savepoint. Kapowarr commits on Flask teardown."""
    values = (book.title, book.volume, book.isbn, book.series_cv)
    db.execute('SAVEPOINT tpb_save')
    try:
        if book.volume is not None and db.execute("""
            SELECT 1 FROM tpb_books WHERE series_cv=? AND volume=?
            AND id IS NOT ?
        """, (book.series_cv, book.volume, book_id)).fetchone():
            raise Conflict('Duplicate TPB volume')
        if book_id is None:
            db.execute("""
                INSERT INTO tpb_books(title, volume, isbn, series_cv)
                VALUES (?, ?, ?, ?)
            """, values)
            book_id = db.lastrowid
        else:
            require_editable(db, book_id)
            db.execute("""
                UPDATE tpb_books SET title = ?, volume = ?, isbn = ?,
                    revision = revision + 1
                WHERE series_cv = ? AND id = ? AND revision = ?
            """, values + (positive(book_id), positive(revision)))
            if db.rowcount != 1:
                raise Conflict('Book changed, reload before editing')
            # Metadata-only or boundary edits retain the selected art for the same ISBN.
            db.execute('''INSERT INTO tpb_covers(book_id,revision,isbn,sha,width,height,source)
                          SELECT book_id,revision+1,isbn,sha,width,height,source
                          FROM tpb_covers WHERE book_id=? AND revision=? AND isbn=?''',
                       (book_id, revision, book.isbn))
            db.execute('DELETE FROM tpb_members WHERE book_id = ?', (book_id,))

        db.executemany("""
            INSERT INTO tpb_members(book_id, position, issue_cv) VALUES (?, ?, ?)
        """, ((book_id, pos, cv) for pos, cv in enumerate(book.issues)))
        return book_id
    except BaseException:
        db.execute('ROLLBACK TO tpb_save')
        raise
    finally:
        db.execute('RELEASE tpb_save')

