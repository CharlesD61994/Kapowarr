"""Real Pullbox v1 index shape with independent local database IDs."""
import base64
import hashlib
import json
import time
from io import BytesIO
from zipfile import ZipFile

from PIL import Image

from backend.features.tpb.archive import index_bytes, INDEX, XML
from Tbackend.features.tpb_library import LibraryFixture


class PullboxImportTests(LibraryFixture):
    def create_archive(self, name='TPB 01 - Crossroads.cbz', corrupt=False, indexed=True):
        path = self.paths[0].parent / name
        entries = []
        self.pages = []
        self.metadata = b'<ComicInfo><Title>Original issue</Title></ComicInfo>'
        with ZipFile(path, 'w') as z:
            for pos, (cv, local_id) in enumerate([(501, 991), (502, 882)], 1):
                data = BytesIO()
                Image.new('RGB', (8, 9), (pos, 0, 0)).save(data, 'PNG')
                page = data.getvalue()
                self.pages.append(page)
                member = f'{pos:06d}.png'
                z.writestr(member, page)
                entries.append(dict(
                    ref=dict(comicvine_id=cv, series_id=987, issue_id=local_id, number='1'),
                    label='Issue #1', source_name='original.cbz', source_size=100,
                    source_sha256='a'*64, original_count=1, first_page=pos, last_page=pos,
                    complete=True, comicinfo=base64.b64encode(self.metadata).decode(),
                    pages=[dict(member=member, sha256=('0'*64 if corrupt else hashlib.sha256(page).hexdigest()))]))
            if indexed:
                z.writestr(INDEX, index_bytes(entries, 0))
            z.writestr(XML, '<ComicInfo><Series>Superman (TPBs)</Series><Title>Crossroads</Title>'
                       '<Number>1</Number><Format>Trade Paperback</Format>'
                       '<Notes>Locally assembled TPB from individual issues.</Notes></ComicInfo>')
        return path

    def wait(self, status='done'):
        until = time.monotonic()+10
        while time.monotonic() < until:
            job = self.request(suffix='/jobs').get('1')
            if job and job['status'] in ('done', 'failed'):
                self.assertEqual(job['status'], status, job)
                return
            time.sleep(.03)
        self.fail('Import task timed out')

    def test_import_disassemble_and_reassemble_exact_bytes(self):
        source = self.create_archive()
        original = source.read_bytes()
        for path in self.paths:
            path.unlink()
        result = self.request('POST', '/import-pullbox', status=202)
        self.assertEqual(result['queued'], [1])
        self.wait()
        book = self.request(suffix='/1')
        self.assertEqual(book['owned_count'], 2)
        self.assertTrue(book['build']['published'])
        self.assertTrue(book['build']['verified'])
        self.assertEqual(book['build']['sha256'], hashlib.sha256(original).hexdigest())
        self.assertEqual(self.request('POST', '/import-pullbox', status=202)['queued'], [])
        self.request('POST', '/1/disassemble', status=202)
        self.wait()
        self.assertEqual(self.request(suffix='/1')['build']['recovered'], [501, 502])
        self.assertFalse(source.exists())
        self.assertTrue(list(self.paths[0].parent.glob('original.cbz')))
        self.assertTrue(list(self.paths[1].parent.glob('original.cbz')))
        self.assertEqual(self.request('POST', '/import-pullbox', status=202)['queued'], [])
        for pos, cv in enumerate([501, 502]):
            with self.client.get(f'{self.url}/1/archive/{cv}?api_key=fixture') as response:
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.data)) as z:
                    self.assertEqual(z.read('000001.png'), self.pages[pos])
                    self.assertEqual(z.read(XML), self.metadata)
        self.request('POST', '/1/assemble', status=202)
        self.wait()
        self.assertEqual(self.request(suffix='/1')['build']['recovered'], [])
        from backend.features.tpb.archive import inspect_source
        built = inspect_source(source, source.parent)
        self.assertEqual(list(built.entries), [501, 502])
        self.assertFalse(list((self.root / 'tpb').glob('*.cbz')))

    def test_corrupt_index_never_registers_ownership(self):
        path = self.create_archive(corrupt=True)
        original = path.read_bytes()
        self.request('POST', '/import-pullbox', status=202)
        self.wait('failed')
        self.assertNotIn('build', self.request(suffix='/1'))
        self.assertEqual(path.read_bytes(), original)

    def test_unindexed_rejected(self):
        self.create_archive(indexed=False)
        result = self.request('POST', '/import-pullbox', status=202)
        self.assertEqual(result['queued'], [])
        self.assertIn('No Pullbox.json index', result['skipped'][0]['reason'])
        self.assertEqual(self.request(), [])
