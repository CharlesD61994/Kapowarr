"""Synthetic CBZ scenarios adapted from Pullbox and Tankarr, no real library."""

import hashlib
import json
import os
import platform
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import stat
import time
from io import BytesIO
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo

from PIL import Image

from backend.features.tpb import archive, catalog, covers, worker
from backend.features.tpb.storage import private_root
from Tbackend.features.tpb_library import LibraryFixture


def png(color):
    data = BytesIO()
    Image.new('RGB', (3, 4), color).save(data, 'PNG')
    return data.getvalue()


class AssemblyTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        for name in ('publish', 'restore'):
            mock = patch.object(worker.publication, name)
            mock.start()
            self.addCleanup(mock.stop)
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

    @unittest.skipUnless(platform.system() == 'Linux' and platform.machine() == 'x86_64',
                         'Uses the same bundled Linux RAR encoder as Kapowarr')
    def test_real_compressed_cbr_and_cbz_assemble_without_conversion(self):
        rar = Path(__file__).resolve().parents[3] / 'backend/lib/rar_linux_64'
        # Use real RAR4 and RAR5 archives, including a compressed solid RAR5.
        cbr = self.paths[0].with_suffix('.cbr')
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / 'p').mkdir()
            (folder / 'p/10.png').write_bytes(self.pages[1])
            (folder / 'p/2.png').write_bytes(self.pages[0])
            (folder / 'ComicInfo.xml').write_bytes(self.xml)
            for version in ('-ma4', '-ma5'):
                cbr.unlink(missing_ok=True)
                subprocess.run([str(rar), 'a', version, '-m5', '-s', '-idq', '-ep1',
                                str(cbr), 'p', 'ComicInfo.xml'], cwd=folder, check=True,
                               capture_output=True, timeout=30)
                source = archive.inspect_source(cbr, self.root, cv=501)
                self.assertEqual(source.entries[501]['original_count'], 2)
            # Retain the original CBR and update only the test fixture's native association.
        original = cbr.read_bytes()
        self.db.execute('UPDATE files SET filepath=?, size=? WHERE id=1', (str(cbr), len(original)))
        self.db.connection.commit()
        checks = self.run_job('check')['checks']
        self.assertTrue(all(c['usable'] for c in checks), checks)
        self.assertIn('CBR', checks[0]['reason'])
        self.run_job('assemble')
        with ZipFile(BytesIO(self.download())) as z:
            self.assertEqual([z.read(f'{i:06d}.png') for i in range(1, 4)], self.pages)
        self.run_job('disassemble')
        with ZipFile(BytesIO(self.download('/501'))) as z:
            self.assertEqual(z.read('ComicInfo.xml'), self.xml)
            self.assertEqual([z.read(f'{i:06d}.png') for i in (1, 2)], self.pages[:2])
        self.assertEqual(cbr.read_bytes(), original)
        self.assertEqual(self.paths[1].read_bytes(), self.originals[1])

    def test_real_cb7_source(self):
        from libarchive import file_writer

        cb7 = self.paths[1].with_suffix('.cb7')
        with file_writer(str(cb7), '7zip') as archive_out:
            archive_out.add_file_from_memory('page.png', len(self.pages[2]), self.pages[2])
        self.assertEqual(archive.inspect_source(cb7, self.root, cv=502).entries[502]['original_count'], 1)
        original = cb7.read_bytes()
        self.db.execute('UPDATE files SET filepath=?, size=? WHERE id=2', (str(cb7), len(original)))
        self.db.connection.commit()
        self.run_job('assemble')
        with ZipFile(BytesIO(self.download())) as z:
            self.assertEqual([z.read(f'{i:06d}.png') for i in range(1, 4)], self.pages)
        self.assertEqual(cb7.read_bytes(), original)

    def test_zip_inside_cbr_and_precise_unsupported_source(self):
        mislabeled = self.paths[1].with_suffix('.cbr')
        mislabeled.write_bytes(self.originals[1])
        self.assertEqual(archive.inspect_source(mislabeled, self.root, cv=502).entries[502]['original_count'], 1)
        pdf = self.paths[1].with_suffix('.pdf')
        pdf.write_bytes(b'%PDF-1.7')
        with self.assertRaisesRegex(ValueError, 'Unsupported source format: .pdf'):
            archive.inspect_source(pdf, self.root, cv=502)
        mislabeled.write_bytes(b'Not an archive')
        with self.assertRaisesRegex(ValueError, 'Invalid comic archive signature'):
            archive.inspect_source(mislabeled, self.root, cv=502)

    def test_identical_copies_are_usable_but_different_ones_need_review(self):
        copy = self.paths[1].with_name('copy.cbz')
        copy.write_bytes(self.originals[1])
        self.db.execute('INSERT INTO files VALUES (90, ?, ?)', (str(copy), copy.stat().st_size))
        self.db.execute('INSERT INTO issues_files VALUES (90, 2, 0)')
        self.assertTrue(all(c['usable'] for c in self.run_job('check')['checks']))
        with ZipFile(copy, 'w') as z:
            z.writestr('1.png', self.pages[0])
        with self.assertLogs(worker.log, level='ERROR'):
            checks = self.run_job('check', status='failed')['checks']
        self.assertIn('Two different files', checks[1]['reason'])

    def test_damaged_page_is_named(self):
        with ZipFile(self.paths[1], 'w') as z:
            z.writestr('007.png', self.pages[2][:20])
        with self.assertRaisesRegex(ValueError, 'Damaged page 007.png'):
            archive.inspect_source(self.paths[1], self.root, cv=502)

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

    def test_redeploy_and_inode_change_do_not_lose_verified_archive(self):
        self.run_job('assemble')
        original = self.request()[0]['build']
        path = self.output / (original['sha256'] + '.cbz')
        payload = path.read_bytes()
        # Simulate chown/chmod, a backup restore and a different mount inode.
        os.chmod(path, 0o640)
        os.utime(path, (1, 1))
        duplicate = path.with_suffix('.copy')
        duplicate.write_bytes(payload)
        os.replace(duplicate, path)
        self.paths[1].unlink()
        book = self.request()[0]
        self.assertTrue(book['build']['verified'])
        self.assertTrue(book['issues'][1]['owned'])
        self.assertEqual(self.download(), payload)
        # Same size, different content must not be accepted.
        path.write_bytes(b'X' + payload[1:])
        self.assertFalse(self.request()[0]['build']['verified'])
        self.assertFalse(self.request()[0]['issues'][1]['owned'])

    def test_damaged_private_archive_repaired_without_overwriting_originals(self):
        self.run_job('assemble')
        payload = self.download()
        path = self.output / (self.request()[0]['build']['sha256'] + '.cbz')
        path.write_bytes(b'broken')
        self.assertIn('checksum changed', self.request()[0]['build']['problem'])
        self.run_job('assemble')
        self.assertEqual(self.download(), payload)
        saved, = self.output.glob('.kapowarr-tpb-damaged-*.cbz')
        self.assertEqual(saved.read_bytes(), b'broken')
        self.assertEqual([p.read_bytes() for p in self.paths], self.originals)

    def _cover_candidate(self, color='navy'):
        code = '9780306406157'
        product = dict(title='Superman: Crossroads', isbn=code, publisher='DC Comics',
                       published='2024-03-19', edition='paperback', distributor=True,
                       contents=['Superman (2023) #1 and Action Comics (2016) #1'],
                       source='https://prhcomics.com/book/?isbn=' + code)
        image = Image.new('RGB', (600, 900), 'white')
        image.paste(color, (0, 0, 300, 900))
        data = BytesIO()
        image.save(data, 'PNG')
        art, w, h = covers.inspect_image(data.getvalue())
        with patch.object(covers, 'discover_isbns', return_value=([code], [])), \
                patch.object(catalog, 'lookup', return_value=([product], [])), \
                patch.object(covers, 'find', return_value=(art, w, h, product['source'])):
            result = self.request('POST', '/1/cover', {})
        candidate = result['candidates'][0] if 'candidates' in result else result
        return dict(revision=candidate['revision'], sha256=candidate['sha256'], isbn=code), art

    def test_assembled_cover_update_keeps_every_issue_and_is_reversible(self):
        self.run_job('assemble')
        original = self.download()
        old_path = self.output / (self.request()[0]['build']['sha256'] + '.cbz')
        self.paths[1].unlink()
        selection, art = self._cover_candidate()
        self.assertEqual(self.request('PUT', '/1/cover', selection), {'revision': 1, 'queued': True})
        self.wait()
        book = self.request()[0]
        self.assertTrue(book['build']['verified'])
        self.assertEqual(book['revision'], 2)
        self.assertEqual(book['isbn'], selection['isbn'])
        self.assertEqual(old_path.read_bytes(), original)
        with ZipFile(BytesIO(self.download())) as z:
            self.assertEqual(z.read('000001.jpg'), art)
            self.assertEqual([z.read(f'{i:06d}.png') for i in (2, 3, 4)], self.pages)
            index = json.loads(z.read('Pullbox.json'))
            self.assertEqual(index['cover_pages'], 1)
            self.assertEqual(ET.fromstring(z.read('ComicInfo.xml')).findtext('GTIN'), selection['isbn'])
        selection, art = self._cover_candidate('red')
        self.request('PUT', '/1/cover', selection)
        self.wait()
        with ZipFile(BytesIO(self.download())) as z:
            self.assertEqual(z.read('000001.jpg'), art)
            self.assertEqual([z.read(f'{i:06d}.png') for i in (2, 3, 4)], self.pages)
            self.assertEqual(len(z.namelist()), 6)
        self.run_job('disassemble')
        with ZipFile(BytesIO(self.download('/501'))) as z:
            self.assertEqual([z.read(f'{i:06d}.png') for i in (1, 2)], self.pages[:2])
            self.assertEqual(z.read('ComicInfo.xml'), self.xml)
        self.assertEqual(self.paths[0].read_bytes(), self.originals[0])

    def test_interrupted_cover_update_retains_previous_revision(self):
        self.run_job('assemble')
        original = self.download()
        selection, art = self._cover_candidate()
        with patch.object(worker, '_start'):
            self.request('PUT', '/1/cover', selection)
        self.db.execute("UPDATE tpb_jobs SET status='running'")
        self.db.connection.commit()
        row = self.db.execute('SELECT * FROM tpb_jobs').fetchone()
        with patch.object(worker, '_register', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                worker._execute(self.db, row)
        self.assertEqual(self.request()[0]['revision'], 1)
        self.assertEqual(self.download(), original)
        worker.resume(self.db)
        self.wait()
        self.assertEqual(self.request()[0]['revision'], 2)
        with ZipFile(BytesIO(self.download())) as z:
            self.assertEqual(z.read('000001.jpg'), art)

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
        self.request('POST', '/2/assemble', status=409)
        self.assertFalse(list(self.output.glob('*.cbz')))


    def test_import_metadata_preserves_assembled_archive(self):
        self.run_job('assemble')
        before = self.request()[0]
        data = self.request(suffix='/boundaries')
        data['books'][0].update(edition='TPB', publisher='DC Comics', isbn='9781779527967')
        data['books'].append(dict(title='Next', volume=2, issue_range=[1,1], edition='TPB'))
        preview = self.request('POST', '/boundaries', data)
        self.assertIn('preserved', preview['books'][0]['notice'])
        self.request('PUT', '/boundaries', dict(map=data, token=preview['token']))
        books = self.request()
        self.assertEqual(books[0]['id'], before['id'])
        self.assertEqual(books[0]['revision'], before['revision'])
        self.assertEqual(books[0]['build']['sha256'], before['build']['sha256'])
        self.assertTrue(books[0]['build']['verified'])
        self.assertEqual(len(books), 2)

    def test_extra_issue_order_blocks_partial_archive_and_assembles_after_review(self):
        data = [dict(title='Event', volume=1, issue_range=[1,1],
                     missing_extras=['Action Comics (2016) #1'])]
        token = self.request('POST', '/boundaries', data)['token']
        self.request('PUT', '/boundaries', dict(map=data, token=token))
        event = self.request()[0]
        key = event['id']
        self.request('POST', f'/{key}/assemble', status=409)
        result = self.request('POST', '/assemble', status=202)
        self.assertEqual(result['queued'], [])
        self.assertEqual(result['skipped'][0]['id'], key)
        self.assertFalse(self.output.exists())
        self.request('PUT', f'/{key}', dict(title='Event', volume=1,
            revision=event['revision'], issues=[dict(comicvine_id=502), dict(comicvine_id=501)],
            extra_choices=[502]))
        self.run_job('assemble', key=key)
        data = self.client.get(self.url + f'/{key}/archive?api_key=fixture')
        self.assertEqual(data.status_code, 200)
        with ZipFile(BytesIO(data.data)) as z:
            self.assertEqual([z.read(f'{i:06d}.png') for i in range(1,4)],
                             [self.pages[2], self.pages[0], self.pages[1]])
        data.close()
        self.assertEqual([p.read_bytes() for p in self.paths], self.originals)
