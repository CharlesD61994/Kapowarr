"""Regression: automatic discovery was removed; explicit ISBN entry is retained."""
from Tbackend.features.tpb_library import LibraryFixture


class RemovedDiscoveryTests(LibraryFixture):
    def test_discovery_route_removed(self):
        for method in ('GET', 'POST'):
            self.assertEqual(self.client.open(self.url + '/discovery', method=method,
                             query_string={'api_key': 'fixture'}).status_code, 404)

    def test_isbn_route_retained(self):
        self.request('POST', '/isbn', {}, 400)
