from datetime import datetime
from zoneinfo import ZoneInfo
from unittest.mock import patch, Mock

from backend.features.tpb import komga
from backend.features.tasks import TASK_INTERVALS, insert_task_intervals, schedule_next
from Tbackend.features.tpb_library import LibraryFixture


class KomgaTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.request('POST', '', self.draft, 201)
        self.db.execute("UPDATE issues SET issue_number='15', calculated_issue_number=15 WHERE id=1")
        self.db.executemany('INSERT OR REPLACE INTO config VALUES (?,?)', {
            'komga_sync_enabled':1, 'komga_base_url':'http://komga:25600',
            'komga_api_key':'test-key', 'komga_local_root':str(self.root), 'komga_library':'Comics'
        }.items())
        self.db.connection.commit()
        komga.mark_changed(self.db, 1)

    def test_number_is_not_renumbered(self):
        data = komga.expected_numbers(self.db, [1,2], self.root)
        self.assertEqual(data['1/Superman/1.cbz']['number'], '15')
        self.assertEqual(data['1/Superman/1.cbz']['numberSort'], 15)
        self.assertNotIn('3/Action Comics/1.cbz', data)

    def test_scan_then_exact_path_metadata_update(self):
        library = [{'id':'a', 'name':'Comics', 'root':'/remote/comics'}]
        items = [{'id':'one','libraryId':'a','url':'file:///remote/comics/1/Superman/1.cbz','metadata':{}},
                 {'id':'two','libraryId':'a','url':'file:///remote/comics/2/Action%20Comics/1.cbz','metadata':{}},
                 {'id':'wrong','libraryId':'b','url':'file:///remote/comics/1/Superman/1.cbz','metadata':{}}]
        def response(data=None):
            return Mock(status_code=200, json=Mock(return_value=data))
        with patch('backend.features.tpb.komga.requests.Session') as factory:
            session = factory.return_value
            session.headers = {}
            session.request.side_effect = [response(library),response(),response(library),
                response({'content':items,'last':True}),response(),response()]
            komga.sync(self.db, scan_only=True)
            self.assertTrue(komga.has_pending(self.db))
            komga.sync(self.db)
            calls = session.request.call_args_list
            self.assertTrue(calls[1].args[1].endswith('/libraries/a/scan'))
            self.assertTrue(calls[4].args[1].endswith('/books/one/metadata'))
            self.assertEqual(calls[4].kwargs['json']['number'], '15')
            self.assertTrue(calls[4].kwargs['json']['numberSortLock'])
            self.assertEqual(session.headers['X-API-Key'], 'test-key')
            self.assertFalse(komga.has_pending(self.db))

    def test_error_is_retryable_and_secret_not_logged(self):
        with patch('backend.features.tpb.komga.requests.Session') as factory:
            session = factory.return_value
            session.headers = {}
            session.request.return_value = Mock(status_code=401)
            with self.assertLogs(komga.log, 'WARNING') as logs:
                komga.sync(self.db, scan_only=True)
            self.assertNotIn('test-key', str(logs.output))
            self.assertTrue(komga.has_pending(self.db))

    def test_new_issue_scan_queues_only_series_with_published_tpb(self):
        self.db.execute('DELETE FROM tpb_komga_pending')
        self.db.execute("INSERT INTO tpb_publications(book_id,path,sha,stamp) VALUES(1,'test','test','[]')")
        komga.mark_new_issue_files(self.db, 1)
        komga.mark_new_issue_files(self.db, 3)
        self.assertEqual([r[0] for r in self.db.execute('SELECT volume_id FROM tpb_komga_pending')], [1])

    def test_weekly_schedule_quebec(self):
        tz = ZoneInfo('America/Toronto')
        schedule = TASK_INTERVALS['wednesday_refresh']
        for date in (datetime(2026,12,22,23,59,tzinfo=tz), datetime(2026,7,21,23,59,tzinfo=tz)):
            next_run = datetime.fromtimestamp(schedule_next('wednesday_refresh', schedule, date), tz)
            self.assertEqual((next_run.weekday(), next_run.hour), (2,0))
            current = next_run
            for hour in range(1,24):
                current = datetime.fromtimestamp(schedule_next('wednesday_refresh', schedule, current), tz)
                self.assertEqual((current.weekday(), current.hour, current.minute), (2,hour,0))
            following = datetime.fromtimestamp(schedule_next('wednesday_refresh', schedule, current), tz)
            self.assertEqual((following.weekday(), following.hour), (2,0))
            self.assertEqual((following.date() - current.date()).days, 7)

    def test_tpb_watch_three_daily_runs_quebec(self):
        tz = ZoneInfo('America/Toronto')
        for month in (7,12):
            now = datetime(2026,month,21,23,59,tzinfo=tz)
            for day, hour in ((22,0),(22,8),(22,16),(23,0)):
                now = datetime.fromtimestamp(schedule_next('tpb_watch', TASK_INTERVALS['tpb_watch'], now), tz)
                self.assertEqual((now.day, now.hour, now.minute), (day,hour,15))

    def test_upgrade_old_schedules_without_overwriting_custom(self):
        old = [('wednesday_refresh','0 0,3,6,9,12,15,18,21 * * 3',1),
               ('tpb_watch','15,45 * * * *',1),
               ('update_all','30 12 * * *',100)]
        self.db.executemany('INSERT INTO task_intervals VALUES (?,?,?)', old)
        with patch('backend.features.tasks.get_db', return_value=self.db):
            insert_task_intervals()
            rows = {r[0]: (r[1],r[2]) for r in self.db.execute('SELECT * FROM task_intervals')}
            for key in ('wednesday_refresh','tpb_watch'):
                self.assertEqual(rows[key][0], TASK_INTERVALS[key])
                self.assertGreater(rows[key][1],1)
            self.assertEqual(rows['update_all'], ('30 12 * * *',100))
            self.db.execute("UPDATE task_intervals SET schedule='0 12 * * *',next_run=123 WHERE task_name='tpb_watch'")
            insert_task_intervals()
            self.assertEqual(tuple(self.db.execute("SELECT schedule,next_run FROM task_intervals WHERE task_name='tpb_watch'").fetchone()), ('0 12 * * *',123))

    def test_position_changes_sort_but_not_issue_number(self):
        path = self.paths[0].parent / '25.cbz'
        path.write_bytes(self.paths[0].read_bytes())
        self.db.execute("""INSERT INTO issues(id,comicvine_id,volume_id,issue_number,calculated_issue_number)
                         VALUES(10,510,1,'25',25)""")
        self.db.execute('INSERT INTO files(filepath,size) VALUES (?,?)',(str(path),path.stat().st_size))
        self.db.execute('INSERT INTO issues_files VALUES (?,10,0)',(self.db.lastrowid,))
        self.db.connection.commit()
        rows = self.request('PUT','/reading-order',{'issue_cv':510,'book_id':1,'side':'before'})
        self.assertEqual([(r['kind'],r['id']) for r in rows], [('issue',510),('tpb',1)])
        result = komga.expected_numbers(self.db,[1],self.root)['1/Superman/25.cbz']
        self.assertEqual(result['number'],'25')
        self.assertLess(result['numberSort'],15)
        self.assertEqual(self.db.execute('SELECT issue_number,calculated_issue_number FROM issues WHERE id=10').fetchone()[:],('25',25))
        self.request('PUT','/reading-order',{'issue_cv':510,'book_id':None,'side':None})
        self.assertEqual(komga.expected_numbers(self.db,[1],self.root)['1/Superman/25.cbz']['numberSort'],25)
        self.request('PUT','/reading-order',{'issue_cv':501,'book_id':1,'side':'after'},400)
