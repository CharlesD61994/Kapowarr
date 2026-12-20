import sqlite3
import unittest

from backend.features.tpb.books import (SCHEMA, Conflict, Definition, read_books,
                                        save_book)
from backend.internals.db import DB_SCHEMA


class BookTests(unittest.TestCase):
    def setUp(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        con.row_factory = sqlite3.Row
        self.db = con.cursor()
        self.db.executescript('PRAGMA foreign_keys = ON;' + DB_SCHEMA + SCHEMA)
        self.book = Definition(10, ' Crossroads ', (901, 601), isbn='0-306-40615-2')

    def test_upgrade_restart_and_shared_members(self):
        first = save_book(self.db, self.book)
        save_book(self.db, Definition(20, 'Another book', (601,), volume=2))
        self.db.executescript(DB_SCHEMA + SCHEMA)
        self.assertEqual(read_books(self.db, 10), [
            dict(id=first, series_cv=10, title='Crossroads', volume=None,
                 isbn='9780306406157', revision=1, issues=[901, 601])
        ])
        self.db.execute('DELETE FROM tpb_books WHERE id = ?', (first,))
        self.assertEqual(read_books(self.db, 20)[0]['issues'], [601])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_stale_edit_and_wrong_parent(self):
        key = save_book(self.db, self.book)
        update = Definition(10, 'Revised', (601, 901))
        save_book(self.db, update, key, 1)
        with self.assertRaises(Conflict):
            save_book(self.db, self.book, key, 1)
        with self.assertRaises(Conflict):
            save_book(self.db, Definition(11, 'Other', (601,)), key, 2)
        saved = read_books(self.db, 10)[0]
        self.assertEqual((saved['revision'], saved['issues']), (2, [601, 901]))

    def test_interrupted_replacement_rolls_back_only_this_book(self):
        key = save_book(self.db, self.book)
        before = read_books(self.db, 10)
        self.db.execute("""CREATE TRIGGER stop BEFORE INSERT ON tpb_members
            WHEN NEW.position = 1 BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        self.db.execute("INSERT INTO config VALUES ('test', 1)")
        with self.assertRaises(sqlite3.IntegrityError):
            save_book(self.db, Definition(10, 'Broken', (1, 2)), key, 1)
        self.db.connection.commit()
        self.assertEqual(read_books(self.db, 10), before)
        self.assertEqual(self.db.execute('SELECT value FROM config').fetchone()[0], 1)

    def test_validation(self):
        for issues in ((), (1, 1), (True,), (-1,), tuple(range(1, 502))):
            with self.assertRaises(ValueError):
                Definition(10, 'Title', issues)
        for field in (dict(volume=0), dict(isbn='9780306406158'),
                      dict(isbn='0306406153'), dict(isbn=None)):
            with self.assertRaises(ValueError):
                Definition(10, 'Title', (1,), **field)
