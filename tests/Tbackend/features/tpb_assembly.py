"""Synthetic CBZ scenarios adapted from Pullbox and Tankarr, no real library."""

import hashlib
import json
import os
import stat
import time
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo

from PIL import Image

from backend.features.tpb import archive, worker
from backend.features.tpb.storage import private_root
from Tbackend.features.tpb_library import LibraryFixture


def png(color):
    data = BytesIO()
    Image.new('RGB', (3, 4), color).save(data, 'PNG')
    return data.getvalue()


class AssemblyTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.pages = [png('red'), png('blue'), png('green')]
        self.xml = b'<ComicInfo><Title>Original</Title></ComicInfo>'
        with ZipFile(self.paths[0], 'w') as z:
            z.writestr('p/10.png', self.pages[1])
            z.writestr('p/2.png', self.pages[0])
            z.writestr('ComicInfo.xml', self.xml)
        with ZipFile(self.paths[1], 'w') as z:
            z.writestr('1.png', self.pages[2])
        self.originals = [p.read_bytes() for p in self.paths]
        self.request('POST', '', self.draft, 201)
        self.output = private_root(self.db)
        self.addCleanup(self.check_native_state)

    def check_native_state(self):
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM download_queue').fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT SUM(monitored) FROM issues').fetchone()[0], 0)
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def wait(self, key=1, status='done'):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.request(suffix='/jobs')[str(key)]
            if job['status'] in ('done', 'failed'):
                self.assertEqual(job['status'], status, job)
                return job
            time.sleep(.015)
        self.fail('TPB worker did not finish')

    def run_job(self, action, key=1, status='done'):
        self.request('POST', f'/{key}/{action}', status=202)
        return self.wait(key, status)

    def download(self, suffix=''):
        response = self.client.get(self.url + '/1/archive' + suffix + '?api_key=fixture')
        self.assertEqual(response.status_code, 200)
        self.addCleanup(response.close)
        return response.data

    def test_cross_series_real_pages_and_recovery(self):
        state = self.run_job('check')
        self.assertTrue(all(c['usable'] for c in state['checks']))
        self.assertFalse(self.output.exists())
        self.run_job('assemble')
        data = self.download()
        book = self.request(suffix='/1')
        self.assertEqual(book['build']['sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(book['issues'][1]['verified_tpb_ids'], [1])
        with ZipFile(BytesIO(data)) as z:
            self.assertEqual([z.read(f'{i:06d}.png') for i in range(1, 4)], self.pages)
            info = json.loads(z.read('Pullbox.json'))
            self.assertEqual([e['ref']['comicvine_id'] for e in info['issues']], [501, 502])
            self.assertEqual(info['issues'][1]['first_page'], 3)
            self.assertEqual(ET.fromstring(z.read('ComicInfo.xml')).findtext('PageCount'), '3')
        self.request('PUT', '/1', dict(self.draft, revision=1), 409)
        self.run_job('disassemble')
        self.run_job('disassemble')
        with ZipFile(BytesIO(self.download('/501'))) as z:
            self.assertEqual(z.read('ComicInfo.xml'), self.xml)
            self.assertEqual([z.read(f'{i:06d}.png') for i in (1, 2)], self.pages[:2])
        with ZipFile(BytesIO(self.download('/502'))) as z:
            self.assertEqual(z.namelist(), ['000001.png'])
            self.assertEqual(z.read('000001.png'), self.pages[2])
        self.assertEqual([p.read_bytes() for p in self.paths], self.originals)
        self.assertEqual(len(list(self.output.glob('*.cbz'))), 3)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM issues_files').fetchone()[0], 3)
        self.request('PUT', '/1', dict(self.draft, revision=1))

    def test_shared_without_index_owned_but_not_usable(self):
        self.db.execute('INSERT INTO issues_files VALUES (1,2,0)')
        with self.assertLogs(worker.log, level='ERROR'):
            job = self.run_job('assemble', status='failed')
        self.assertTrue(job['checks'][0]['owned'])
        self.assertFalse(job['checks'][0]['usable'])
        self.assertIn('Shared', job['checks'][0]['reason'])
        self.assertFalse(list(self.output.glob('*.cbz')))
        self.assertNotIn('build', self.request()[0])

    def test_reuse_verified_tpb_without_individual_source(self):
        self.run_job('assemble')
        self.paths[1].unlink()
        self.request('POST', '', dict(title='Only Action', issues=[dict(comicvine_id=502)]), 201)
        result = self.run_job('assemble', 2)
        self.assertEqual(result['checks'][0]['reason'], 'Indexed pages')
        item = self.request(suffix='/2')['issues'][0]
        self.assertEqual(item['verified_tpb_ids'], [1, 2])
        self.assertEqual(item['file_ids'], [])
        self.assertTrue(item['owned'])
        sha = self.request(suffix='/2')['build']['sha256']
        with ZipFile(self.output / (sha + '.cbz')) as z:
            self.assertEqual(z.read('000001.png'), self.pages[2])
            self.assertEqual(len(z.namelist()), 3)

    def test_native_shared_pullbox_index_and_overlapping_pages(self):
        self.run_job('assemble')
        data = self.download()
        self.paths[0].write_bytes(data)
        self.db.execute('INSERT INTO issues_files VALUES (1,2,0)')
        self.db.execute('DELETE FROM issues_files WHERE file_id=2')
        self.db.execute('DELETE FROM tpb_parts')
        self.db.connection.commit()
        self.assertTrue(all(c['usable'] for c in self.run_job('check')['checks']))
        with ZipFile(BytesIO(data)) as src, ZipFile(self.paths[0], 'w') as z:
            for name in src.namelist():
                value = src.read(name)
                if name == 'Pullbox.json':
                    info = json.loads(value)
                    info['issues'][1]['first_page'] = 1
                    value = json.dumps(info)
                z.writestr(name, value)
        with self.assertLogs(worker.log, level='ERROR'):
            self.run_job('check', status='failed')

    def test_corrupt_artifact_is_not_ownership_or_recoverable(self):
        self.run_job('assemble')
        self.paths[1].unlink()
        path = next(self.output.glob('*.cbz'))
        path.write_bytes(b'broken')
        book = self.request()[0]
        self.assertFalse(book['build']['verified'])
        self.assertFalse(book['issues'][1]['owned'])
        self.request(suffix='/1/archive', status=404)
        with self.assertLogs(worker.log, level='ERROR'):
            self.run_job('disassemble', status='failed')
        self.assertEqual(path.read_bytes(), b'broken')

    def test_interruption_after_install_before_registration(self):
        with patch.object(worker, '_start'):
            self.request('POST', '/1/assemble', status=202)
            self.request('POST', '/1/assemble', status=409)
        self.db.execute("UPDATE tpb_jobs SET status='running'")
        row = self.db.execute('SELECT * FROM tpb_jobs').fetchone()
        with patch.object(worker, '_register', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                worker._execute(self.db, row)
        self.assertNotIn('build', self.request()[0])
        self.paths[0].unlink()
        worker.resume(self.db)
        self.wait()
        self.assertTrue(self.request()[0]['build']['verified'])
        self.assertEqual(len(list(self.output.glob('*.cbz'))), 1)

    def test_batch_isolates_bad_book_and_keeps_originals(self):
        self.request('POST', '', dict(title='Bad', issues=[{'comicvine_id': 503}]), 201)
        with self.assertLogs(worker.log, level='ERROR'):
            result = self.request('POST', '/assemble', status=202)
            self.assertEqual(result['queued'], [1, 2])
            self.wait()
            self.wait(2, 'failed')
        self.assertEqual([p.read_bytes() for p in self.paths], self.originals)
        self.assertEqual(len(list(self.output.glob('*.cbz'))), 1)

    def test_no_clobber_on_recovery_and_restart(self):
        self.run_job('assemble')
        sha = self.request()[0]['build']['sha256']
        destination = self.output / f'{sha}-502.cbz'
        destination.write_bytes(b'other')
        with self.assertLogs(worker.log, level='ERROR'):
            self.run_job('disassemble', status='failed')
        self.assertEqual(destination.read_bytes(), b'other')
        self.assertEqual(self.request()[0]['build']['recovered'], [])
        destination.unlink()
        self.db.execute("UPDATE tpb_jobs SET status='running'")
        worker.resume(self.db)
        self.wait()
        self.assertEqual(self.request()[0]['build']['recovered'], [501, 502])

    def test_staging_cannot_overlap_library_or_follow_symlinks(self):
        self.output.symlink_to(self.paths[1].parent, target_is_directory=True)
        with self.assertLogs(worker.log, level='ERROR'):
            self.run_job('assemble', status='failed')
        self.output.unlink()
        self.db.execute('INSERT INTO root_folders VALUES (4,?)', (str(self.root),))
        with self.assertLogs(worker.log, level='ERROR'):
            self.run_job('assemble', status='failed')
        self.assertFalse(self.output.exists())

    def test_unsafe_sources_and_changed_source_rejected(self):
        path = self.paths[0]
        link = ZipInfo('symlink.png')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for member in ('../page.png', '/page.png', 'notes.txt', link):
            with ZipFile(path, 'w') as z:
                z.writestr(member, self.pages[0])
            with self.assertRaises(ValueError):
                archive.inspect_source(path, self.root, cv=501)
        path.write_bytes(self.originals[0])
        source = archive.inspect_source(path, self.root, cv=501)
        os.utime(path, (1, 1))
        with self.assertRaises(ValueError):
            archive.recover_issue(self.root, source, 501)
        self.assertFalse(list(self.root.glob('*.partial')))

    def test_reassembly_and_missing_output_replay(self):
        self.run_job('assemble')
        data = self.download()
        self.run_job('disassemble')
        self.run_job('assemble')
        self.assertEqual(self.request()[0]['build']['recovered'], [])
        self.assertEqual(self.download(), data)
        (self.output / (hashlib.sha256(data).hexdigest() + '.cbz')).unlink()
        self.run_job('assemble')
        self.assertEqual(self.download(), data)
        self.assertEqual([p.read_bytes() for p in self.paths], self.originals)

    def test_reject_changed_native_association_before_publication(self):
        original = archive.assemble

        def change(*args):
            self.db.execute('INSERT INTO issues_files VALUES (1,3,0)')
            self.db.connection.commit()
            return original(*args)

        with patch.object(archive, 'assemble', side_effect=change):
            # Execute the interrupted job on the fixture connection.
            with patch.object(worker, '_start'):
                self.request('POST', '/1/assemble', status=202)
            row = self.db.execute('SELECT * FROM tpb_jobs').fetchone()
            with self.assertRaisesRegex(ValueError, 'associations changed'):
                worker._execute(self.db, row)
        self.assertFalse(list(self.output.glob('*.cbz')))
        self.assertNotIn('build', self.request()[0])

    def test_two_paths_to_one_unindexed_file_cannot_duplicate_pages(self):
        self.paths[1].unlink()
        os.link(self.paths[0], self.paths[1])
        with self.assertLogs(worker.log, level='ERROR'):
            job = self.run_job('assemble', status='failed')
        self.assertTrue(all(c['owned'] and not c['usable'] for c in job['checks']))
        self.assertFalse(list(self.output.glob('*.cbz')))

    def test_estimated_boundaries_never_assembled(self):
        data = [dict(title='Guess', confidence='estimated', issue_range=[1, 1])]
        token = self.request('POST', '/boundaries', data)['token']
        self.request('PUT', '/boundaries', dict(map=data, token=token))
        with self.assertLogs(worker.log, level='ERROR'):
            job = self.run_job('assemble', key=2, status='failed')
        self.assertIn('estimated', job['error'])
        self.assertFalse(list(self.output.glob('*.cbz')))
