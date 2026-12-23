"""Ported range and concurrent preview scenarios from Pullbox and Tankarr."""

import sqlite3
from unittest.mock import AsyncMock, patch
from backend.base.definitions import MonitorScheme, SpecialVersion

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
                        dict(issue_range=[2, 3]), dict(issue_range=[3, 1]),
                        dict(issue_range=[0, 500]), dict(issue_range=[True, 2]),
                        dict(issues=[dict(comicvine_id=501)], issue_range=[1, 1]),
                        dict(issues=[dict(comicvine_id=501)] * 2),
                        dict(volume=1, issue_range=[1, 1]),
                        dict(confidence='verified', issue_range=[1, 1]),
                        dict(isbn='123', issue_range=[1, 1])):
            self.request('POST', self.path, self.map['books'] + [
                dict(invalid, title='Rejected')], 400)
        self.assertEqual(self.request(), before)

    def test_range_with_future_tail_is_saved_and_scoped_to_current_run(self):
        self.db.execute("UPDATE volumes SET title='Batman',year=2025 WHERE id=1")
        self.db.execute("UPDATE volumes SET title='Batman',year=2016 WHERE id=2")
        self.db.execute("UPDATE issues SET issue_number='15',calculated_issue_number=15 WHERE id=1")
        self.db.execute("UPDATE issues SET issue_number='17',calculated_issue_number=17 WHERE id=2")
        self.db.execute("""INSERT INTO issues
            (comicvine_id,volume_id,issue_number,calculated_issue_number,date)
            VALUES (616,1,'16',16,'2026-12-02')""")
        data = [dict(title='The Assassination of Bruce Wayne', volume=3,
                     issue_range=[15,19], missing_extras=['Batman 2026 Annual #1'])]
        preview = self.preview(data)['books'][0]
        self.assertEqual([i['comicvine_id'] for i in preview['issues']], [501,616])
        self.assertEqual(preview['owned_count'], 1)
        self.assertEqual([r['label'] for r in preview['extra_requirements']],
                         ['Batman (2025) #17','Batman (2025) #18','Batman (2025) #19',
                          'Batman 2026 Annual #1'])
        self.assertTrue(all(r['watchable'] for r in preview['extra_requirements']))
        self.assertEqual(preview['extra_requirements'][0]['matches'], [])
        self.apply(data)
        self.request('POST', '/1/assemble', status=409)
        self.db.execute("""INSERT INTO issues
            (comicvine_id,volume_id,issue_number,calculated_issue_number,date)
            VALUES (617,1,'17',17,'2099-01-01')""")
        book = self.request()[0]
        self.assertEqual(book['extra_requirements'][0]['item']['comicvine_id'], 617)
        self.assertTrue(book['extra_requirements'][0]['item']['upcoming'])
        self.assertEqual(self.request(suffix=self.path)['books'][0]['missing_extras'],
                         'Batman (2025) #17; Batman (2025) #18; Batman (2025) #19; Batman 2026 Annual #1')
        self.request('POST', '/1/assemble', status=409)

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

    def test_extra_rows_report_owned_missing_and_unresolved_runs(self):
        data = [dict(title='Event', issue_range=[1,1], missing_extras=[
            'Action Comics (2016) #1', 'Action Comics (2023) #1', 'Superman Special #1'])]
        self.apply(data)
        book = self.request()[0]
        owned, mismatch, absent = book['extra_requirements']
        self.assertEqual(owned['item']['comicvine_id'], 502)
        self.assertTrue(owned['item']['owned'])
        self.assertIsNone(mismatch['item'])
        self.assertEqual({m['comicvine_id'] for m in mismatch['matches']}, {502,503})
        self.assertIsNone(absent['item'])
        self.request('POST', '/1/assemble', status=409)
        self.paths[1].unlink()
        self.assertFalse(self.request()[0]['extra_requirements'][0]['item']['owned'])
        # New series scan makes the previously unresolved identity available.
        self.db.execute("UPDATE volumes SET title='Superman Special',year=2024 WHERE id=3")
        self.assertEqual(self.request()[0]['extra_requirements'][2]['item']['comicvine_id'], 503)
        self.assertEqual(self.request()[0]['issues'][0]['comicvine_id'], 501)

    def test_confirm_extra_choices_is_atomic_and_preserves_order(self):
        self.apply([dict(title='Event', issue_range=[1,1], edition='TPB',
                         missing_extras=['Action Comics (2016) #1'])])
        body = dict(title='Event', isbn='', volume=None, revision=1,
                    issues=[{'comicvine_id':502}, {'comicvine_id':501}], extra_choices=[503])
        self.request('PUT', '/1', body, 409)
        self.assertIn('missing_extras', self.request()[0])
        self.request('PUT', '/1', dict(body, extra_choices=[502]))
        book = self.request()[0]
        self.assertNotIn('missing_extras', book)
        self.assertEqual(book['owned_count'], 2)
        self.assertEqual([i['comicvine_id'] for i in book['issues']], [502,501])
        self.assertEqual(book['edition'], 'paperback')

    def test_pending_extra_can_be_removed_in_edit(self):
        self.apply([dict(title='Event', issue_range=[1,1],
                         missing_extras=['Wrong Name #1', 'Superman Special #9'])])
        body = dict(title='Event', isbn='', volume=None, revision=1,
                    issues=[{'comicvine_id':501}], extra_choices=[None, None])
        self.request('PUT', '/1', dict(body, dropped_extras=['Unrelated #1']), 409)
        self.request('PUT', '/1', dict(body, dropped_extras=['Wrong Name #1']))
        self.assertEqual(self.request()[0]['missing_extras'], 'Superman Special #9')

    def test_confirmation_survives_monitoring_changes(self):
        token = self.preview(self.map)['token']
        self.db.execute('UPDATE issues SET monitored=1-monitored')
        self.request('PUT', self.path, dict(map=self.map, token=token))

    def test_issues_can_be_added_to_an_imported_book_with_absent_members(self):
        self.apply([dict(title='Event', volume=1,
                         issues=[{'comicvine_id':501}, {'comicvine_id':999}])])
        draft = dict(title='Event', volume=1, isbn='',
                     issues=[{'comicvine_id':cv} for cv in (501,999,502)])
        self.request('POST', '/preview', draft)
        self.request('PUT', '/1', dict(draft, revision=1))
        self.assertEqual(len(self.request()[0]['issues']), 3)
        self.request('POST', '/preview', dict(draft, issues=[{'comicvine_id':998}]), 400)

    def test_import_errors_name_the_book(self):
        response = self.client.post(self.url + self.path, query_string={'api_key':'fixture'},
                                    json=[self.map['books'][0], dict(title='Broken', issue_range=[7,9])])
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json['error'].startswith('Book 2 (Broken): Unknown'), response.json)
        self.assertEqual(self.request(), [])

    def test_confirmation_returns_the_books_to_assemble(self):
        self.assertEqual(len(self.apply(self.map)['changed']), 2)
        self.assertEqual(self.apply(self.map)['changed'], [])

    def test_loupe_reuses_owned_and_confirms_wrong_run(self):
        self.apply([dict(title='Event', issue_range=[1,1], missing_extras=[
            'Action Comics (2016) #1', 'Action Comics (2023) #1'])])
        with patch('backend.implementations.comicvine.ComicVine') as cv:
            result = self.request('POST', '/1/resolve-extra', {'label':'Action Comics (2016) #1'})
            self.assertTrue(result['item']['owned'])
            result = self.request('POST', '/1/resolve-extra', {'label':'Action Comics (2023) #1'})
            self.assertEqual({c['series_cv'] for c in result['choices']}, {102,103})
            result = self.request('POST', '/1/resolve-extra',
                                  {'label':'Action Comics (2023) #1', 'series_cv':103})
            self.assertEqual(result['item']['comicvine_id'], 503)
            cv.assert_not_called()
        book = self.request()[0]
        self.assertIn('Action Comics (1938) #1', book['missing_extras'])
        self.assertEqual(book['extra_requirements'][1]['item']['comicvine_id'], 503)
        self.request('POST', '/1/assemble', status=409)
        self.request('POST', '/1/resolve-extra', {'label':'Unrelated #1'}, 400)

    def test_loupe_adds_only_exact_new_run_and_reuses_it(self):
        label = 'Superman Special (2024) #1'
        self.apply([dict(title='Event', issue_range=[1,1], missing_extras=[label])])
        vol = dict(comicvine_id=104, title='Superman Special', year=2024, translated=False)
        issue = dict(comicvine_id=504, issue_number='1', calculated_issue_number=1,
                     title='Special', date='2024-03-01', description='')
        metadata = dict(vol, issues=[issue])
        def add(cv, root, monitored, scheme, new, **kwargs):
            self.assertEqual((cv, root, monitored, scheme, new), (104, 1, False, MonitorScheme.NONE, False))
            self.assertEqual(kwargs, {'metadata':metadata,'reference_only':True,'special_version':SpecialVersion.ONE_SHOT})
            self.db.execute("""INSERT INTO volumes
                (id,title,year,comicvine_id,root_folder,folder,monitored,monitor_new_issues)
                VALUES(4,'Superman Special',2024,104,1,?,0,0)""", (str(self.root/'1'/'Special'),))
            self.db.execute("""INSERT INTO issues
                (id,comicvine_id,volume_id,issue_number,calculated_issue_number,monitored)
                VALUES(4,504,4,'1',1,0)""")
            return 4
        with patch('backend.implementations.comicvine.ComicVine') as cv, patch(
                'backend.implementations.volumes.Library.add', side_effect=add) as native:
            api = cv.return_value
            api.search_volumes = AsyncMock(return_value=[vol, dict(vol, comicvine_id=999, title='Other Special')])
            api.fetch_volume = AsyncMock(return_value=metadata)
            result = self.request('POST', '/1/resolve-extra', {'label':label})
            self.assertEqual(result['item']['comicvine_id'], 504)
            self.assertFalse(result['item']['owned'])
            self.assertFalse(result['item']['series_monitored'])
            self.assertFalse(result['item']['monitored'])
            self.assertEqual(self.request('POST', '/1/resolve-extra', {'label':label}), result)
            native.assert_called_once()
        self.assertEqual(self.request()[0]['extra_requirements'][0]['item']['volume_id'], 4)

    def test_loupe_does_not_add_run_without_the_issue(self):
        label = 'Action Comics (1938) #1064'
        self.apply([dict(title='Event', issue_range=[1,1], missing_extras=[label])])
        a = dict(comicvine_id=103,title='Action Comics',year=1938,translated=False)
        b = dict(a,comicvine_id=102,year=2016)
        with patch('backend.implementations.comicvine.ComicVine') as cv, patch(
                'backend.implementations.volumes.Library.add') as native:
            cv.return_value.search_volumes = AsyncMock(return_value=[a,b])
            cv.return_value.fetch_volume = AsyncMock(return_value=dict(a,issues=[]))
            result = self.request('POST', '/1/resolve-extra', {'label':label})
            self.assertEqual(result['choices'], [{'series_cv':102,'series_name':'Action Comics','year':2016}])
            native.assert_not_called()

    def test_future_current_run_remains_pending_after_review(self):
        self.apply([dict(title='Upcoming', issue_range=[1,1], missing_extras=['Superman (2023) #9'])])
        body = dict(title='Upcoming', isbn='', volume=None, revision=1,
                    issues=[{'comicvine_id':501}], extra_choices=[None],
                    pending_issues=['Superman Annual (2027) #1'])
        self.request('PUT', '/1', body)
        book = self.request()[0]
        self.assertEqual(book['missing_extras'], 'Superman (2023) #9; Superman Annual (2027) #1')
        self.request('POST','/1/assemble',status=409)
        with patch('backend.implementations.comicvine.ComicVine') as cv:
            cv.return_value.fetch_volume = AsyncMock(return_value=dict(
                comicvine_id=101,title='Superman',year=2023,issues=[]))
            result = self.request('POST','/1/resolve-extra',{'label':'Superman (2023) #9'})
            self.assertTrue(result['pending'])
            cv.return_value.search_volumes.assert_not_called()
        self.db.execute("""INSERT INTO issues(id,comicvine_id,volume_id,issue_number,calculated_issue_number)
                           VALUES(9,509,1,'9',9)""")
        book = self.request()[0]
        self.assertEqual(book['extra_requirements'][0]['selected_cv'],509)
        self.assertIsNone(book['extra_requirements'][1]['selected_cv'])
