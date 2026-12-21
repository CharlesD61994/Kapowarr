"""Offline exact-edition, cross-run and reversible-cover regression tests."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request
from zipfile import ZipFile

from PIL import Image

from backend.features.tpb import archive, catalog, covers
from backend.features.tpb.books import Conflict, Definition, SCHEMA, save_book

ISBN = '9780306406157'
URL = 'https://prhcomics.com/book/?isbn=' + ISBN
HTML = b'''<h1>Superman: Example Event</h1><p>Paperback | DC Comics On sale Mar 19, 2024 | 180 pages | 9780306406157</p>
<p>Collects Superman (2023) #1 and Action Comics (2016) #1.</p>'''


def image_data(size=(1000, 1500), fmt='PNG'):
    im = Image.new('RGB', size, 'white')
    im.paste('navy', (0, 0, size[0]//2, size[1]))
    out = BytesIO()
    im.save(out, fmt)
    return out.getvalue()


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:').cursor()
        self.db.connection.row_factory = sqlite3.Row
        self.addCleanup(self.db.connection.close)
        self.db.executescript(SCHEMA + '''
        CREATE TABLE volumes(id, comicvine_id, title, year, special_version);
        CREATE TABLE issues(comicvine_id, volume_id, issue_number, date);
        INSERT INTO volumes VALUES (1,101,'Superman',2023,NULL),
          (2,102,'Action Comics',2016,NULL),(3,103,'Action Comics',1938,NULL),
          (4,104,'Superman',1939,NULL);
        INSERT INTO issues VALUES (501,1,'1','2023-02-01'), (502,2,'1','2016-06-01'),
          (503,3,'1','1938-04-01'), (504,4,'1','1939-02-01');
        ''')

    def test_exact_isbn_and_unnumbered_event(self):
        product = catalog.parse_product(HTML, ISBN, URL)
        self.assertEqual(product['title'], 'Superman: Example Event')
        self.assertIsNone(catalog.parse_product(HTML, '9781779523235', URL))
        with patch.object(catalog, 'lookup', return_value=([product], [])):
            result = catalog.propose(self.db, 1, '0-306-40615-2')
        candidate, = result['candidates']
        self.assertIsNone(candidate['volume'])
        self.assertTrue(candidate['usable'])
        self.assertEqual([[m['comicvine_id'] for m in i['matches']] for i in candidate['refs']], [[501], [502]])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM tpb_books').fetchone()[0], 0)
        self.assertEqual(result['parent_numbers'], {'501': 1})

    def test_ambiguous_runs_never_silently_selected(self):
        product = catalog.parse_product(HTML.replace(b' (2016)', b''), ISBN, URL)
        with patch.object(catalog, 'lookup', return_value=([product], [])):
            result = catalog.propose(self.db, 1, ISBN)
        self.assertEqual({m['comicvine_id'] for m in result['candidates'][0]['refs'][1]['matches']}, {502, 503})

    def test_future_parent_issue_never_uses_an_older_run(self):
        self.db.execute("INSERT INTO issues VALUES(505,4,'2','1939-03-01')")
        product = catalog.parse_product(HTML.replace(b'Superman (2023) #1 and Action Comics (2016) #1', b'Superman #1-2'), ISBN, URL)
        result = catalog.propose_products(self.db, 1, [product], isbn=ISBN)
        first, future = result['candidates'][0]['refs']
        self.assertEqual([m['comicvine_id'] for m in first['matches']], [501])
        self.assertEqual(future['year'], 2023)
        self.assertEqual(future['matches'], [])
        self.assertTrue(future['pending'])

    def test_explicit_contents_not_estimated_or_implicit_event(self):
        self.assertEqual(catalog.parse_contents('', '#1-5'), [])
        self.assertEqual(catalog.parse_contents('Superman', 'Superman #1 and material from Action Comics #2'), [])
        self.assertEqual(catalog.parse_contents('Superman', 'Superman #1, #1'), [])
        self.assertEqual(catalog.parse_contents('Superman', 'Superman #1-999999'), [])
        self.assertEqual(len(catalog.parse_contents('', 'Superman (2023) 1-2, and Lois and Clark #3')), 3)
        hardcover = catalog.parse_product(HTML.replace(b'Paperback', b'Hardcover'), ISBN, URL)
        with patch.object(catalog, 'lookup', return_value=([hardcover], [])):
            self.assertFalse(catalog.propose(self.db, 1, ISBN)['candidates'][0]['usable'])

    def test_exact_hardcover_and_paperback_preserve_future_range_and_named_annual(self):
        self.db.execute("UPDATE volumes SET title='Batman',year=2025 WHERE id=1")
        self.db.execute("UPDATE volumes SET title='Batman',year=2016 WHERE id=4")
        self.db.execute("UPDATE issues SET issue_number='15' WHERE comicvine_id=501")
        self.db.execute("UPDATE issues SET issue_number='17' WHERE comicvine_id=504")
        self.db.execute("INSERT INTO issues VALUES(516,1,'16','2026-12-02')")
        self.db.execute("INSERT INTO volumes VALUES(5,105,'Batman 2026 Annual',2026,NULL)")
        self.db.execute("INSERT INTO issues VALUES(601,5,'1','2026-12-30')")
        for isbn, edition, annual in [('9781799516019','Hardcover','Batman 2026 Annual'),
                                     ('9781799516002','Paperback','Batman 2026 Annual #1')]:
            html = (f'<h1>Batman Vol. 3: Example</h1><p>{edition} DC Comics On sale Jun 29, 2027 | 224 Pages | {isbn}</p>'
                    f'<p>Collects Batman #15-19 and {annual}.</p>').encode()
            product = catalog.parse_product(html, isbn, URL)
            candidate, = catalog.propose_products(self.db,1,[product],isbn=isbn)['candidates']
            self.assertTrue(candidate['contents_usable'])
            refs = candidate['refs']
            self.assertEqual(len(refs),6)
            self.assertEqual([[m['comicvine_id'] for m in r['matches']] for r in refs],
                             [[501],[516],[],[],[],[601]])
            self.assertEqual([r['year'] for r in refs],[2025]*5+[2026])
            self.assertEqual(refs[-1]['series_name'],'Batman Annual')
            self.assertTrue(all(r['pending'] for r in refs[2:5]))

    def test_missing_issue_stays_missing_and_future_excluded(self):
        self.db.execute("UPDATE issues SET date='2025-01-01' WHERE comicvine_id=502")
        product = catalog.parse_product(HTML, ISBN, URL)
        with patch.object(catalog, 'lookup', return_value=([product], [])):
            candidate = catalog.propose(self.db, 1, ISBN)['candidates'][0]
        self.assertEqual(candidate['refs'][1]['matches'], [])

    def test_numbered_title_and_conflicting_sources(self):
        a = catalog.parse_product(HTML.replace(b'Superman: Example Event', b'Superman Vol. 2: Example'), ISBN, URL)
        b = dict(a, contents=['Superman (2023) #1'])
        with patch.object(catalog, 'lookup', return_value=([a, b], [])):
            result = catalog.propose(self.db, 1, ISBN)
        self.assertEqual([p['volume'] for p in result['candidates']], [2, 2])
        self.assertEqual([len(p['refs']) for p in result['candidates']], [2, 1])

    def test_fallback_requires_exact_edition(self):
        record = dict(title='Example', isbn_13=[ISBN], physical_format='Paperback',
                      languages=[{'key': '/languages/eng'}], description='Collects Superman #1.',
                      publish_date='March 19, 2024', publishers=['DC Comics'])
        self.assertEqual(catalog.open_edition(json.dumps(record).encode(), ISBN, URL)['contents'], ['Superman #1'])
        self.assertIsNone(catalog.open_edition(json.dumps(dict(record, physical_format='Ebook')).encode(), ISBN, URL))
        body = {'items': [{'volumeInfo': {'title': 'Example', 'description': 'Collects Superman #1.',
                                        'industryIdentifiers': [{'identifier': ISBN}]}}]}
        product = catalog.fallback_product(json.dumps(body).encode(), ISBN, URL)
        self.assertEqual(product['edition'], 'unknown')
        self.assertEqual(product['contents'], [])
        with self.assertRaises(ValueError):
            catalog.code('123')

    def test_host_and_redirect_guard(self):
        for url in ('https://prhcomics.com@127.0.0.1/a', 'http://prhcomics.com/a', 'https://127.0.0.1/a'):
            with self.assertRaises(ValueError):
                catalog.read(url)
        with self.assertRaises(ValueError):
            catalog.SafeRedirect().redirect_request(Request(URL), None, 302, '', {}, 'https://127.0.0.1/')

    def test_cover_preview_is_non_mutating_and_revision_bound(self):
        book = Definition(101, 'Event', (501, 502), isbn=ISBN)
        key = save_book(self.db, book)
        data, w, h = covers.inspect_image(image_data())
        with patch.object(catalog, 'lookup', return_value=([catalog.parse_product(HTML, ISBN, URL)], [])), \
                patch.object(covers, 'find', return_value=(data, w, h, URL)):
            preview = covers.preview(self.db, 1, key)
        self.assertEqual(preview['quality'], 'HD')
        self.assertIsNone(covers.get_cover(self.db, key, 1, ISBN))
        with self.assertRaises(Conflict):
            covers.select(self.db, 1, key, {'revision': 1, 'sha256': 'a'*64})
        selection = {'revision': 1, 'sha256': preview['sha256']}
        self.assertEqual(covers.select(self.db, 1, key, selection), {'revision': 2})
        self.assertEqual(covers.get_cover(self.db, key, 2, ISBN), data)
        with self.assertRaises(Conflict):
            covers.select(self.db, 1, key, selection)
        save_book(self.db, book, key, 2)
        self.assertEqual(covers.get_cover(self.db, key, 3, ISBN), data)
        save_book(self.db, Definition(101, 'New edition', (501, 502)), key, 3)
        self.assertIsNone(covers.get_cover(self.db, key, 4, ''))

    def test_cover_rejects_non_images_placeholders_and_ebook(self):
        for candidate in (b'<html>not an image</html>', image_data((1, 1)), image_data((100, 1000))):
            with self.assertRaises(ValueError):
                covers.inspect_image(candidate)
        with patch.object(catalog, 'lookup', return_value=([{'distributor': True, 'edition': 'hardcover'}], [])):
            with self.assertRaises(ValueError):
                covers.find(ISBN)
        raw = image_data(fmt='TIFF')
        product = catalog.parse_product(HTML, ISBN, URL)
        with patch.object(catalog, 'lookup', return_value=([product], [])), patch.object(catalog, 'read', return_value=raw) as read:
            data, w, h, url = covers.find(ISBN)
        self.assertEqual((w, h), (1000, 1500))
        self.assertIn('/tif/', url)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(Image.open(BytesIO(data)).format, 'JPEG')

    def test_cover_discovery_rejects_wrong_run_and_unrelated_edition(self):
        key = save_book(self.db, Definition(101, 'Example Event', (501, 502)))
        product = catalog.parse_product(HTML, ISBN, URL)
        wrong_run = dict(product, contents=['Superman (1939) #1 and Action Comics (2016) #1'])
        wrong_title = dict(product, title='DC Finest Superman')
        data, w, h = covers.inspect_image(image_data())
        with patch.object(covers, 'discover_isbns', return_value=([ISBN], [])), \
                patch.object(catalog, 'lookup', return_value=([wrong_run, wrong_title], [])), \
                patch.object(covers, 'find') as finder:
            self.assertEqual(covers.preview(self.db, 1, key)['candidates'], [])
            finder.assert_not_called()
        with patch.object(covers, 'discover_isbns', return_value=([ISBN], [])), \
                patch.object(catalog, 'lookup', return_value=([product], [])), \
                patch.object(covers, 'find', return_value=(data, w, h, URL)):
            candidate, = covers.preview(self.db, 1, key)['candidates']
        self.assertEqual(self.db.execute('SELECT isbn FROM tpb_books').fetchone()[0], '')
        self.assertEqual(covers.select(self.db, 1, key, dict(revision=1, sha256=candidate['sha256'], isbn=ISBN)),
                         {'revision': 2})
        self.assertEqual(self.db.execute('SELECT isbn FROM tpb_books').fetchone()[0], ISBN)
        self.assertEqual(covers.get_cover(self.db, key, 2, ISBN), data)
        self.assertEqual([r[0] for r in self.db.execute('SELECT issue_cv FROM tpb_members ORDER BY position')], [501, 502])

    def test_unnumbered_event_title_with_series_after_prefix(self):
        self.assertIn('dc k o superman', covers.edition_titles('Superman',
                          dict(title='DC K.O.: Superman', volume=None)))
        self.assertNotIn('supercorp', covers.edition_titles('Superman',
                          dict(title='Supercorp', volume=1)))

    def test_discovery_hints_are_bounded_and_exact_titles(self):
        google = {'items': [{'volumeInfo': {'title': 'Superman', 'subtitle': 'Vol. 1: Supercorp',
                                           'language': 'en',
                                           'industryIdentifiers': [{'type': 'ISBN_13', 'identifier': ISBN}]}}]}
        with patch.object(catalog, 'read', side_effect=[
                b'<a href="/book/?isbn=9781779523235">Supercorp</a>',
                json.dumps(google).encode(), b'{"docs":[]}']):
            values, notices = covers.discover_isbns('Superman', dict(title='Supercorp', volume=1),
                                                   covers.monotonic() + 10)
        self.assertEqual(values, [ISBN, '9781779523235'])
        self.assertEqual(notices, [])

    def test_open_library_exact_edition_cover_fallback(self):
        record = dict(title='Example', isbn_13=[ISBN], physical_format='Paperback',
                      languages=[{'key': '/languages/eng'}], covers=[12345])
        edition = catalog.open_edition(json.dumps(record).encode(), ISBN, URL)
        with patch.object(catalog, 'lookup', return_value=([edition], [])), \
                patch.object(catalog, 'read', return_value=image_data()) as read:
            data, w, h, source = covers.find(ISBN)
        self.assertEqual((w, h), (1000, 1500))
        self.assertIn('/b/id/12345-L.jpg', source)
        self.assertEqual(read.call_count, 1)
        origin = Request('https://covers.openlibrary.org/b/id/12345-L.jpg')
        guard = catalog.SafeRedirect()
        guard.redirect_request(origin, None, 302, '', {}, 'https://archive.org/download/l_covers_0001/l_covers_0001_01.zip/0000012345-L.jpg')
        for url in ('https://archive.org/download/other/file', 'https://127.0.0.1/image.jpg',
                    'https://ia12345.us.archive.org/view_archive.php?archive=/etc/passwd&file=123-L.jpg'):
            with self.assertRaises(ValueError):
                guard.redirect_request(origin, None, 302, '', {}, url)

    def test_cover_is_separate_from_reversible_issue_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            first = root / 'first.cbz'
            original = image_data((30, 40))
            with ZipFile(first, 'w') as z:
                z.writestr('01.png', original)
            sha = hashlib.sha256(first.read_bytes()).hexdigest()
            source = archive.inspect_source(first, root, 501)
            data, _, _ = covers.inspect_image(image_data())
            book = dict(title='Event', isbn=ISBN, confidence='manual')
            ref = dict(comicvine_id=501, issue_id=1, series_id=1, number='1', series_name='Superman')
            result = archive.assemble(root, 'Superman', book, [source], [ref], lambda x: None, lambda x: None, data)
            path = root / (result + '.cbz')
            with ZipFile(path) as z:
                info = json.loads(z.read('Pullbox.json'))
                self.assertEqual(info['cover_pages'], 1)
                self.assertEqual(info['issues'][0]['first_page'], 2)
                self.assertEqual(z.read('000001.jpg'), data)
                self.assertEqual(z.read('000002.png'), original)
            recovered = archive.inspect_source(path, root, expected=result)
            self.assertEqual(len(recovered.entries[501]['pages']), 1)
            archive.recover_issue(root, recovered, 501)
            with ZipFile(root / (result + '-501.cbz')) as z:
                self.assertEqual(z.namelist(), ['000001.png'])
                self.assertEqual(z.read('000001.png'), original)
            self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), sha)

    def test_exact_lookup_rejects_different_isbn_and_handles_event_suffix(self):
        product = catalog.parse_product(HTML, ISBN, URL)
        self.assertEqual(catalog.propose_products(self.db, 1, [product], isbn='9781779525048')['candidates'], [])
        refs = catalog.parse_contents('', 'Action Comics #1064-1066, Superman #13-15, and Superman: House of Brainiac Special #1, the full House of Brainiac story')
        self.assertEqual(len(refs), 7)
        self.assertEqual(refs[-1]['series_name'], 'Superman: House of Brainiac Special')
