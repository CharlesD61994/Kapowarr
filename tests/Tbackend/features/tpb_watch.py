"""Scheduled TPB acquisition is exact, release-aware and does not monitor runs."""
from unittest.mock import Mock, AsyncMock, patch
from backend.features.tpb import watch
from backend.features.tpb.service import resolve_extra
from backend.features.tpb.library import record_release_dates
from Tbackend.features.tpb_library import LibraryFixture


class WatchTests(LibraryFixture):
    def save_map(self, extras):
        data = {'books':[dict(title='Event', issue_range=[1,1], missing_extras=extras)]}
        token = self.request('POST','/boundaries',data)['token']
        self.request('PUT','/boundaries',dict(map=data,token=token))

    def test_date_and_title_and_targeted_search(self):
        self.db.execute("UPDATE issues SET title='The annual',date='2999-12-01' WHERE id=2")
        self.paths[1].unlink()
        self.request('POST','',self.draft,201)
        search = Mock(return_value=[dict(link='test',indexer_id=1)])
        self.db.execute('UPDATE volumes SET monitored=0,monitor_new_issues=0 WHERE id=2')
        self.db.execute('DELETE FROM issues_files WHERE issue_id=2')
        self.assertTrue(watch.has_pending(self.db))
        item = self.request()[0]['issues'][1]
        self.assertEqual(item['title'],'The annual')
        self.assertEqual(item['release_date'],'2999-12-01')
        self.assertTrue(item['upcoming'])
        self.assertEqual(watch.run(self.db,search=search),[])
        search.assert_not_called()
        record_release_dates(self.db,[dict(comicvine_id=502,store_date='2000-01-01')])
        item = self.request()[0]['issues'][1]
        self.assertEqual(item['release_date_kind'],'store')
        self.assertFalse(item['upcoming'])
        self.assertEqual(watch.run(self.db,search=search), [('test',1,2,2)])
        search.assert_called_once_with(2,2,explicit=True)
        self.assertEqual(self.db.execute("SELECT monitored FROM issues WHERE id=2").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT monitored FROM volumes WHERE id=2").fetchone()[0],0)

    def test_future_reference_waits_for_exact_run_and_ignores_ambiguous_year(self):
        self.save_map(['Action Comics (2027) #2','Unknown Annual #1'])
        search = Mock(return_value=[])
        lookup = Mock(return_value={'pending':True})
        watch.run(self.db,search=search,resolve_pending=lookup)
        lookup.assert_called_once_with(self.db,1,1,{'label':'Action Comics (2027) #2'},automatic=True)
        search.assert_not_called()
        self.db.execute("UPDATE volumes SET year=2027 WHERE id=2")
        self.db.execute("""INSERT INTO issues
            (volume_id,comicvine_id,issue_number,calculated_issue_number,title,date,monitored)
            VALUES (2,600,'2',2,'New annual','2999-01-01',0)""")
        item = self.request()[0]['extra_requirements'][0]['item']
        self.assertEqual(item['comicvine_id'],600)
        self.assertTrue(item['upcoming'])
        lookup.reset_mock()
        watch.run(self.db,search=search,resolve_pending=lookup)
        lookup.assert_not_called()
        search.assert_not_called()
        self.db.execute("UPDATE issues SET date='2000-01-01' WHERE comicvine_id=600")
        watch.run(self.db,search=search,resolve_pending=lookup)
        search.assert_called_once_with(2,item['issue_id'],explicit=True)
        self.assertTrue(self.request()[0]['missing_extras'])  # No inferred reading order.

    def test_auto_resolver_never_selects_older_annual(self):
        self.save_map(['Action Comics (2027) #1'])
        with patch('backend.implementations.comicvine.ComicVine') as api:
            api.return_value.search_volumes = AsyncMock(return_value=[
                dict(comicvine_id=102,title='Action Comics',year=2016,translated=False)])
            result = resolve_extra(self.db,1,1,{'label':'Action Comics (2027) #1'},automatic=True)
            self.assertTrue(result['pending'])
            api.return_value.fetch_volume.assert_not_called()

    def test_cataloged_future_annual_added_without_monitoring_series(self):
        label = 'Superman Annual (2027) #1'
        self.save_map([label])
        volume = dict(comicvine_id=104,title='Superman Annual',year=2027,translated=False)
        issue = dict(comicvine_id=504,issue_number='1',calculated_issue_number=1,
                     title='Upcoming annual',date='2999-02-01',description='')
        def add(cv, root, monitored, scheme, new, **kwargs):
            self.assertEqual((cv,root,monitored,new),(104,1,False,False))
            self.assertTrue(kwargs['reference_only'])
            self.db.execute("""INSERT INTO volumes(id,title,year,comicvine_id,root_folder,folder,monitored,monitor_new_issues)
                VALUES(4,'Superman Annual',2027,104,1,?,0,0)""",(str(self.root/'1'/'Annual'),))
            self.db.execute("""INSERT INTO issues(id,comicvine_id,volume_id,issue_number,calculated_issue_number,title,date,monitored)
                VALUES(4,504,4,'1',1,'Upcoming annual','2999-02-01',0)""")
            return 4
        search = Mock()
        with patch('backend.implementations.comicvine.ComicVine') as cv, patch(
                'backend.implementations.volumes.Library.add',side_effect=add) as native:
            cv.return_value.search_volumes = AsyncMock(return_value=[volume])
            cv.return_value.fetch_volume = AsyncMock(return_value=dict(volume,issues=[issue]))
            self.assertEqual(watch.run(self.db,search=search),[])
            native.assert_called_once()
            search.assert_not_called()
        item = self.request()[0]['extra_requirements'][0]['item']
        self.assertEqual(item['title'],'Upcoming annual')
        self.assertEqual(item['release_date'],'2999-02-01')
        self.assertTrue(item['upcoming'])

    def test_published_book_is_not_watched(self):
        self.save_map(['Action Comics (2027) #2'])
        self.db.execute("INSERT INTO tpb_publications VALUES (1,'/not-used.cbz','sha','[]',1)")
        lookup = Mock()
        search = Mock()
        self.assertFalse(watch.has_pending(self.db))
        watch.run(self.db,search=search,resolve_pending=lookup)
        lookup.assert_not_called()
        search.assert_not_called()
