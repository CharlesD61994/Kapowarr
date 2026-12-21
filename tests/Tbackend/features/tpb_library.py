"""Adapt Pullbox cross_series and stale_skip scenarios to Kapowarr's SQLite API."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from flask import Flask

from backend.features.tpb.books import SCHEMA
from backend.features.tpb.library import reference_cv, resolve
from backend.internals.db import DB_SCHEMA
from frontend.api import api


class LibraryFixture(unittest.TestCase):
    url = '/api/volumes/1/tpbs'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        con = sqlite3.connect(self.root / 'fixture.sqlite')
        self.addCleanup(con.close)
        con.row_factory = sqlite3.Row
        self.db = con.cursor()
        self.db.executescript('PRAGMA foreign_keys = ON;' + DB_SCHEMA + SCHEMA)
        self.paths = []
        for key, series, year in [(1, 'Superman', 2023), (2, 'Action Comics', 2016),
                                  (3, 'Action Comics', 1938)]:
            root = self.root / str(key)
            path = root / series / '1.cbz'
            path.parent.mkdir(parents=True)
            with ZipFile(path, 'w') as archive:
                archive.writestr('1.jpg', b'fixture only')
            self.paths.append(path)
            self.db.execute('INSERT INTO root_folders VALUES (?, ?)', (key, str(root)))
            self.db.execute("""INSERT INTO volumes
                (id, title, year, comicvine_id, root_folder, folder)
                VALUES (?, ?, ?, ?, ?, ?)""",
                            (key, series, year, 100 + key, key, str(path.parent)))
            self.db.execute("""INSERT INTO issues
                (id, comicvine_id, volume_id, issue_number, calculated_issue_number, monitored)
                VALUES (?, ?, ?, '1', 1, 0)""", (key, 500 + key, key))
            self.db.execute('INSERT INTO files VALUES (?, ?, ?)',
                            (key, str(path), path.stat().st_size))
            self.db.execute('INSERT INTO issues_files VALUES (?, ?, 0)', (key, key))
        con.commit()
        self.draft = dict(title='Crossroads', issues=[dict(comicvine_id=501),
                          dict(series_name='Action Comics', year=2016,
                               number='1', kind='issue')])
        app = Flask(__name__)
        app.testing = True
        app.register_blueprint(api, url_prefix='/api')
        self.client = app.test_client()
        settings = patch('frontend.api.Settings')
        settings.start().return_value.sv.api_key = 'fixture'
        self.addCleanup(settings.stop)
        database = patch('frontend.tpb.get_db', return_value=self.db)
        database.start()
        self.addCleanup(database.stop)

    def request(self, method='GET', suffix='', data=None, status=200):
        response = self.client.open(self.url + suffix, method=method,
                                    query_string={'api_key': 'fixture'}, json=data)
        self.assertEqual(response.status_code, status, response.data)
        return response.json['result']


class LibraryTests(LibraryFixture):
    def test_old_one_shot_labelled_tpb_is_an_individual_issue(self):
        self.db.execute("UPDATE volumes SET special_version='tpb' WHERE id=2")
        self.db.execute("UPDATE issues SET title='Long Way From Home' WHERE id=2")
        self.assertEqual(resolve(self.db, [502])[502]['kind'], 'one-shot')
        self.request('POST', '/preview', dict(title='Mixed', issues=[
            dict(comicvine_id=501), dict(comicvine_id=502)]))
        # Real collected editions are still refused.
        for column, value in (('description', 'Collects issues #1-6.'),
                              ('title', 'Action Comics Omnibus')):
            self.db.execute(f'UPDATE volumes SET {column}=? WHERE id=2', (value,))
            self.assertEqual(resolve(self.db, [502])[502]['kind'], 'tpb')
            self.db.execute("UPDATE volumes SET title='Action Comics', description=NULL WHERE id=2")
        self.db.execute("UPDATE issues SET title='Vol. 1' WHERE id=2")
        self.assertEqual(resolve(self.db, [502])[502]['kind'], 'tpb')

    def test_cross_series_preview_save_and_read(self):
        original = [p.read_bytes() for p in self.paths]
        before = self.db.connection.total_changes
        preview = self.request('POST', '/preview', self.draft)
        self.assertEqual(self.db.connection.total_changes, before)
        self.assertEqual(self.request(), [])
        book = self.request('POST', '', self.draft, 201)
        self.assertEqual(self.db.connection.total_changes - before, 3)
        self.assertEqual(book, dict(preview, id=1, revision=1))
        self.assertEqual(self.request(), [book])
        self.assertEqual(self.request(suffix='/1'), book)
        self.assertEqual(book['individual_count'], 2)
        action = book['issues'][1]
        self.assertEqual(action['comicvine_id'], 502)
        self.assertEqual(action['file_ids'], [2])
        self.assertTrue(action['owned'])
        self.assertFalse(action['monitored'] or action['series_monitored'])
        self.assertEqual(action['verified_tpb_ids'], [])
        self.assertNotIn(str(self.root), str(book))
        self.assertEqual([p.read_bytes() for p in self.paths], original)

    def test_edit_reorder_stale_and_wrong_volume(self):
        self.request('POST', '', self.draft, 201)
        data = dict(self.draft, revision=1, issues=self.draft['issues'][::-1])
        edited = self.request('PUT', '/1', data)
        self.assertEqual(edited['issues'][0]['comicvine_id'], 502)
        self.request('PUT', '/1', data, 409)
        self.url = '/api/volumes/2/tpbs'
        self.request(suffix='/1', status=404)
        self.request('PUT', '/1', dict(data, revision=2), 409)

    def test_shared_members_survive_native_removal_and_reimport(self):
        self.request('POST', '', self.draft, 201)
        self.request('POST', '', dict(self.draft, title='Second'), 201)
        self.db.execute('DELETE FROM issues_files WHERE issue_id=2')
        self.db.execute('DELETE FROM issues WHERE id=2')
        for book in self.request():
            self.assertIsNone(book['issues'][1]['issue_id'])
            self.assertFalse(book['issues'][1]['owned'])
        self.db.execute("""INSERT INTO issues
            (id, comicvine_id, volume_id, issue_number, calculated_issue_number)
            VALUES (5,502,2,'1',1)""")
        self.db.execute('INSERT INTO issues_files VALUES (2,5,0)')
        for book in self.request():
            self.assertEqual(book['issues'][1]['issue_id'], 5)
            self.assertEqual(book['owned_count'], 2)

    def test_queue_is_not_ownership(self):
        self.db.execute("""INSERT INTO download_queue
            (volume_id,client_type,download_link,covered_issues,source_type,source_name)
            VALUES (2,'test','test','0.5, 2.0','test','test')""")
        self.assertEqual(resolve(self.db, [502])[502]['acquisition'], 'queued')
        self.paths[1].unlink()
        item = resolve(self.db, [502])[502]
        self.assertEqual(item['acquisition'], 'queued')
        self.assertFalse(item['owned'])
        self.db.execute('UPDATE download_queue SET covered_issues = NULL')
        self.assertEqual(resolve(self.db, [502])[502]['acquisition'], 'unknown')

    def test_shared_file_requires_a_page_index(self):
        self.db.execute('INSERT INTO issues_files VALUES (1,2,0)')
        item = resolve(self.db, [501])[501]
        self.assertTrue(item['owned'])
        self.assertEqual(item['shared_file_ids'], [1])
        self.assertEqual(item['file_ids'], [])
        self.assertEqual(item['verified_tpb_ids'], [])

    def test_empty_symlink_metadata_and_paths_outside_root(self):
        path = self.paths[1]
        path.write_bytes(b'')
        self.assertFalse(resolve(self.db, [502])[502]['owned'])
        path.unlink()
        path.symlink_to(self.paths[0])
        self.assertFalse(resolve(self.db, [502])[502]['owned'])
        xml = path.with_suffix('.xml')
        xml.write_bytes(b'<ComicInfo/>')
        for candidate in (xml, path.parent):
            self.db.execute('UPDATE files SET filepath=? WHERE id=2', (str(candidate),))
            self.assertFalse(resolve(self.db, [502])[502]['owned'])
        self.db.execute('UPDATE volumes SET root_folder=1 WHERE id=3')
        self.assertFalse(resolve(self.db, [503])[503]['owned'])

    def test_strict_secondary_and_cv_precedence(self):
        ref = self.draft['issues'][1]
        self.assertEqual(reference_cv(self.db, dict(ref, comicvine_id=503)), 503)
        for delta in (dict(year=2015), dict(number='1A'), dict(kind='annual'),
                      dict(series_name='Action'), dict(year=None)):
            with self.assertRaises(ValueError):
                reference_cv(self.db, dict(ref, **delta))
        self.db.execute('UPDATE volumes SET year=2016 WHERE id=3')
        with self.assertRaises(ValueError):
            reference_cv(self.db, ref)
        data = dict(self.draft, issues=[dict(ref, comicvine_id=999)])
        self.request('POST', '', data, 400)

    def test_named_annual_and_special(self):
        for kind in ('annual', 'special'):
            series = 'Action Comics ' + kind.title()
            self.db.execute('UPDATE volumes SET title=? WHERE id=2', (series,))
            ref = dict(self.draft['issues'][1], series_name=series, kind=kind)
            self.assertEqual(reference_cv(self.db, ref), 502)
            with self.assertRaises(ValueError):
                reference_cv(self.db, dict(ref, kind='issue'))

    def test_auth_invalid_drafts_and_missing_parent(self):
        self.assertEqual(self.client.post(self.url, json=self.draft).status_code, 401)
        for draft in ({}, [], dict(self.draft, issues=[{'issue_id': 1}]),
                      dict(self.draft, issues=[{'comicvine_id': True}]),
                      dict(self.draft, issues=self.draft['issues'] * 2),
                      dict(self.draft, volume=False), dict(self.draft, title='')):
            self.request('POST', '', draft, 400)
        self.assertEqual(self.request(), [])
        self.url = '/api/volumes/99/tpbs'
        self.request(status=404)
