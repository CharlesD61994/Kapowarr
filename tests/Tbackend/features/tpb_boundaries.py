"""Ported range and concurrent preview scenarios from Pullbox and Tankarr."""

import sqlite3

from backend.features.tpb.boundaries import boundaries
from Tbackend.features.tpb_library import LibraryFixture


class BoundariesTests(LibraryFixture):
    path = '/boundaries'

    def setUp(self):
        super().setUp()
        self.map = {'books': [
            dict(title='First', volume=1, issue_range=[1, 1]),
            dict(title='Event', book_id=1234567, confidence='verified',
                 evidence='Contents', language='fr', publisher='Test',
                 edition='deluxe', published='2024-03-19', isbn='9780306406157',
                 creators={'Writer': 'A. Example'}, collection_cv=800001,
                 issues=[{'comicvine_id': 502}, {'comicvine_id': 501}])]}

    def preview(self, data):
        return self.request('POST', self.path, data)

    def apply(self, data):
        return self.request('PUT', self.path, dict(map=data, token=self.preview(data)['token']))

    def test_portable_range_and_order_round_trip(self):
        self.db.execute("""INSERT INTO issues
            (comicvine_id,volume_id,issue_number,calculated_issue_number)
            VALUES (600,1,'2',2)""")
        self.map['books'][0]['issue_range'] = [1, 2]
        preview = self.preview(self.map)
        self.assertEqual(self.request(), [])
        self.assertEqual(preview['books'][1]['individual_count'], 2)
        self.apply(self.map)
        exported = self.request(suffix=self.path)
        self.assertEqual(exported['books'][0]['issues'], [
            dict(comicvine_id=501), dict(comicvine_id=600)])
        self.assertEqual(exported['books'][1], dict(self.map['books'][1], volume=None))
        self.apply(exported['books'][::-1])
        self.assertEqual(self.request(suffix=self.path)['books'], exported['books'][::-1])
        self.assertEqual([b['id'] for b in self.request()], [2, 1])
        self.assertEqual(self.request()[0]['revision'], 1)

    def test_malformed_and_foreign_ids_rejected_without_partial_changes(self):
        self.apply(self.map)
        before = self.request()
        for invalid in (dict(issues=[dict(issue_id=1, series_id=1, number='1')]),
                        dict(issue_range=[1, 2]), dict(issue_range=[3, 1]),
                        dict(issue_range=[0, 500]), dict(issue_range=[True, 2]),
                        dict(issues=[dict(comicvine_id=501)], issue_range=[1, 1]),
                        dict(issues=[dict(comicvine_id=501)] * 2),
                        dict(volume=1, issue_range=[1, 1]),
                        dict(confidence='verified', issue_range=[1, 1]),
                        dict(isbn='123', issue_range=[1, 1])):
            self.request('POST', self.path, self.map['books'] + [
                dict(invalid, title='Rejected')], 400)
        self.assertEqual(self.request(), before)

    def test_stale_draft_and_shelf(self):
        token = self.preview(self.map)['token']
        self.request('PUT', self.path, dict(map=[], token=token), 409)
        self.request('POST', '', self.draft, 201)
        self.request('PUT', self.path, dict(map=self.map, token=token), 409)
        self.assertEqual(self.preview(self.map)['removed'], ['Crossroads'])
        self.request('PUT', self.path, dict(map=[]), 400)
        self.assertEqual(len(self.request()), 1)

    def test_atomic_map_and_pending_cv(self):
        self.apply([dict(title='Pending', issues=[{'comicvine_id': 999}])])
        before = self.request()
        self.assertEqual(before[0]['owned_count'], 0)
        token = self.preview(self.map)['token']
        self.db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON tpb_books
            WHEN NEW.title='Event' BEGIN SELECT RAISE(ABORT,'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            boundaries(self.db, 1, self.map, token)
        self.db.connection.commit()
        self.assertEqual(self.request(), before)


    def test_superman_portable_format_and_missing_extras(self):
        # Same field shapes as the user's portable Superman map.
        for n in range(2, 41):
            self.db.execute("""INSERT INTO issues
                (comicvine_id,volume_id,issue_number,calculated_issue_number)
                VALUES (?,1,?,?)""", (600+n, str(n), n))
        data = {'books': [
            dict(title='Supercorp', volume=1, issue_range=[1,5], edition='TPB',
                 isbn='9781779527967', publisher='DC Comics', language='en', published='2024-11-19'),
            dict(title='The Chained', volume=2, issue_range=[6,12], edition='TPB', isbn='9781779525048'),
            dict(title='House of Brainiac', issue_range=[13,15], edition='TPB', isbn='9781779527561',
                 missing_extras=['Action Comics (1938) #1064', 'Superman: House of Brainiac Special #1']),
            dict(title='The Dark Path', volume=3, issue_range=[16,18], edition='TPB', isbn='9781779528537',
                 missing_extras=['Knight Terrors: Superman (2023) #1', 'Knight Terrors: Superman (2023) #2']),
            dict(title='Rise of the Superwoman', volume=4, issue_range=[19,23], edition='TPB', isbn='9781799501817'),
            dict(title='Love and Mercy', volume=5, issue_range=[24,27], edition='TPB', isbn='9781799503316'),
            dict(title='DC K.O. Superman', volume=6, issue_range=[28,35], edition='TPB'),
            dict(title='Reign of the Superboys - Prime Time', volume=7, issue_range=[36,40], edition='TPB',
                 isbn='9781799510154')]}
        self.request('POST', '', dict(title='Supercorp', volume=1, isbn='9781779527967',
                    issues=[dict(comicvine_id=cv) for cv in (501,602,603,604,605)]), 201)
        self.apply(data)
        books = self.request()
        self.assertEqual(len(books), 8)
        self.assertEqual(books[0]['revision'], 1)
        self.assertEqual(books[0]['edition'], 'paperback')
        self.assertIn('Action Comics', books[2]['missing_extras'])
        self.assertEqual(books[5]['issues'][0]['number'], '24')
        self.assertEqual(books[6]['isbn'], '')
        self.assertEqual(books[7]['issues'][-1]['number'], '40')
        self.apply(self.request(suffix=self.path))
        self.assertEqual([b['revision'] for b in self.request()], [1]*8)
