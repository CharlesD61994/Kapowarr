"""Discovery scenarios: no title-only matches, no writes to books, cross-series IDs."""
from unittest.mock import patch
import json
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from backend.features.tpb import catalog, discovery
from Tbackend.features.tpb_library import LibraryFixture
from Tbackend.features.tpb_catalog import HTML, ISBN, URL


class DiscoveryTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.product = catalog.parse_product(HTML, ISBN, URL)
        self.db.execute("UPDATE issues SET date='2023-02-01' WHERE comicvine_id=501")

    def scan(self, products=None, action='restart'):
        with patch.object(discovery, '_hints', return_value=[ISBN, ISBN]),                 patch.object(catalog, 'lookup', return_value=(products if products is not None else [self.product], [])):
            return self.request('POST', '/discovery', {'action': action})

    def test_cross_series_owned_and_missing_refresh(self):
        candidate, = self.scan()['candidates']
        self.assertIsNone(candidate['volume'])
        self.assertEqual([r['matches'][0]['comicvine_id'] for r in candidate['refs']], [501, 502])
        self.assertTrue(all(r['matches'][0]['owned'] for r in candidate['refs']))
        self.assertEqual(self.request(), [])
        self.paths[1].unlink()
        candidate, = self.request(suffix='/discovery')['candidates']
        match, = candidate['refs'][1]['matches']
        self.assertFalse(match['owned'])
        self.assertEqual(match['series_cv'], 102)
        book = self.request('POST', '', dict(title=candidate['title'], isbn=ISBN,
                            issues=[dict(comicvine_id=r['matches'][0]['comicvine_id']) for r in candidate['refs']]), 201)
        self.assertEqual(book['owned_count'], 1)
        self.assertEqual(book['issues'][1]['volume_id'], 2)
        self.assertEqual(self.request(suffix='/discovery')['candidates'], [])

    def test_missing_run_then_added(self):
        self.db.execute('DELETE FROM issues_files WHERE issue_id=2')
        self.db.execute('DELETE FROM issues WHERE id=2')
        c, = self.scan()['candidates']
        self.assertEqual(c['refs'][1]['matches'], [])
        self.db.execute("""INSERT INTO issues(id, comicvine_id, volume_id, issue_number, calculated_issue_number)
                         VALUES(5,502,2,'1',1)""")
        self.db.execute('INSERT INTO issues_files VALUES (2,5,0)')
        c, = self.request(suffix='/discovery')['candidates']
        self.assertTrue(c['refs'][1]['matches'][0]['owned'])

    def test_unrelated_run_title_only_and_alternate_formats(self):
        bad = [
            dict(self.product, contents=['Superman (1939) #1']),
            dict(self.product, contents=['Action Comics (2016) #1']),
            dict(self.product, contents=[]),
            dict(self.product, title='DC Finest: Superman'),
            dict(self.product, edition='hardcover'),
            dict(self.product, distributor=False),
            dict(self.product, contents=['Superman #1'], published='2040-01-01'),
        ]
        self.assertEqual(self.scan(bad)['candidates'], [])
        self.assertEqual(self.scan([self.product] + bad)['candidates'][0]['title'], self.product['title'])

    def test_rejection_survives_restart_and_restore(self):
        result = self.scan()
        self.assertEqual(result['scanned'], 1)
        c, = result['candidates']
        self.assertEqual(self.request('POST', '/discovery', {'action':'reject','id':c['id']})['candidates'], [])
        self.assertEqual(self.scan()['candidates'], [])
        self.assertEqual(len(self.request('POST', '/discovery', {'action':'restore'})['candidates']), 1)
        self.assertEqual(self.request(), [])

    def test_provider_failures_and_scan_finishes(self):
        with patch.object(discovery, '_hints', side_effect=ValueError('rate limited')):
            for _ in discovery.SOURCES:
                result = self.request('POST', '/discovery', {'action':'scan'})
        self.assertFalse(result['more'])
        self.assertTrue(result['notices'])
        self.assertEqual(result['candidates'], [])

    def test_publisher_search_uses_public_form_and_unique_isbns(self):
        home = b'<form><input name="_wpnonce-search" value="public123"></form>'
        listing = b'<a href="/book/?isbn=9781779525048">Superman Vol. 2</a>' * 30
        with patch.object(discovery, '_search_token', ('', 0)), patch.object(catalog, 'read', side_effect=[home, listing]) as read:
            self.assertEqual(discovery._hints('publisher:1', 'Superman', 2023, monotonic()+10), ['9781779525048'])
        query = parse_qs(urlsplit(read.call_args_list[1].args[0]).query)
        self.assertEqual(query['_wpnonce-search'], ['public123'])

    def test_author_bibliography_from_existing_tpb(self):
        seed = b'<a href="/author/?authorid=156427">Example writer</a>'
        listing = b'<a href="/book/?isbn=9781779527561">Superman: House of Brainiac</a>'
        with patch.object(catalog, 'read', side_effect=[seed, listing]) as read:
            self.assertEqual(discovery._hints('author:1', 'Superman', 2023, monotonic()+10,
                                            seed='9781779527967'), ['9781779527561'])
        self.assertIn('/author/?authorid=156427', read.call_args_list[1].args[0])

    def test_existing_isbn_detected_without_wasting_lookup(self):
        self.request('POST', '', dict(self.draft, isbn=ISBN), 201)
        with patch.object(discovery, '_hints', return_value=[ISBN]), patch.object(catalog, 'lookup') as lookup:
            result = self.request('POST', '/discovery', {'action':'restart'})
        lookup.assert_not_called()
        self.assertEqual(result['already_saved'], 1)
        self.assertEqual(result['candidates'], [])

    def test_exact_paperback_without_contents_is_manual_review_only(self):
        result = self.scan([dict(self.product, contents=[])])
        self.assertEqual(result['candidates'], [])
        candidate, = result['review_candidates']
        self.assertEqual(candidate['isbn'], ISBN)
        self.assertFalse(candidate['usable'])
        self.assertEqual(self.request(), [])

    def test_lookup_timeout_retries_once_instead_of_losing_isbn(self):
        with patch.object(discovery, '_hints', return_value=[ISBN]), patch.object(
                catalog, 'lookup', side_effect=[([], ['prh: Search time limit reached']), ([self.product], [])]):
            result = self.request('POST', '/discovery', {'action':'restart'})
            self.assertEqual(result['queued'], 1)
            self.assertEqual(result['scanned'], 0)
            result = self.request('POST', '/discovery', {'action':'scan'})
            self.assertEqual(result['scanned'], 1)
            self.assertEqual(len(result['candidates']), 1)

    def test_failed_exact_lookup_retains_catalog_listing_as_unverified_hint(self):
        def hints(*args, **kwargs):
            kwargs['details'][ISBN] = dict(title='Superman Vol. 8: Example', isbn=ISBN,
                                           source=URL, published='')
            return [ISBN]
        with patch.object(discovery, '_hints', side_effect=hints), patch.object(
                catalog, 'lookup', return_value=([], ['Provider unavailable'])):
            result = self.request('POST', '/discovery', {'action':'restart'})
        self.assertEqual(result['candidates'], [])
        candidate, = result['review_candidates']
        self.assertTrue(candidate['listing_only'])
        self.assertEqual(candidate['isbn'], ISBN)
        self.assertFalse(candidate['usable'])

    def test_listings_never_queue_unrelated_isbns(self):
        relevant = '9781779525048'
        other = '9781506746586'
        listing = (f'<a href="/book/?isbn={other}">Other comic book</a>'
                   f'<a href="/book/?isbn={relevant}">Superman Vol. 2</a>').encode()
        with patch.object(discovery, '_publisher_listing', return_value=URL), patch.object(catalog, 'read', return_value=listing):
            self.assertEqual(discovery._hints('publisher:1', 'Superman', 2023, monotonic()+10), [relevant])
        docs = json.dumps({'docs':[{'title':'Other comic book','isbn':[other]},
                                    {'title':'Superman Vol. 2','isbn':[relevant]}]}).encode()
        with patch.object(catalog, 'read', return_value=docs):
            self.assertEqual(discovery._hints('open:1', 'Superman', 2023, monotonic()+10), [relevant])
        with patch.object(catalog, 'read', return_value=listing.split(b'</a>')[0]+b'</a>'), patch.object(
                discovery, '_publisher_listing', return_value=URL):
            self.assertEqual(discovery._hints('publisher:1', 'Superman', 2023, monotonic()+10), [])

    def test_discovery_targets_gaps_and_next_volume(self):
        self.request('POST', '', dict(self.draft, volume=1, isbn=ISBN), 201)
        with patch.object(discovery, '_hints', return_value=[]) as hints:
            self.request('POST', '/discovery', {'action':'restart'})
            for _ in range(4):
                self.request('POST', '/discovery', {'action':'scan'})
        self.assertIn('publisher-vol:2', [call.args[0] for call in hints.call_args_list])
