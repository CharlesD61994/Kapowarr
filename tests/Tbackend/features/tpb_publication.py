"""End-to-end filesystem publication and reversible source retirement."""
import time
from zipfile import ZipFile
from unittest.mock import patch
from pathlib import Path

from backend.features.tpb import worker, publication, archive
from backend.features.tpb.storage import private_root
from Tbackend.features.tpb_assembly import png
from Tbackend.features.tpb_library import LibraryFixture


class PublicationTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        for i,path in enumerate(self.paths):
            with ZipFile(path,'w') as z:
                z.writestr('page.png', png(['red','green','blue'][i]))
        self.originals = [p.read_bytes() for p in self.paths]
        self.request('POST','',self.draft,201)
        self.private = private_root(self.db)

    def wait(self, action, state='done'):
        self.request('POST','/1/'+action,status=202)
        limit = time.monotonic()+8
        while time.monotonic()<limit:
            job = self.request(suffix='/jobs')['1']
            if job['status'] in ('done','failed'):
                self.assertEqual(job['status'],state,job)
                return self.request(suffix='/1')
            time.sleep(.02)
        self.fail('Worker timed out')

    def path(self):
        row = self.db.execute('SELECT path FROM tpb_publications WHERE book_id=1').fetchone()
        return Path(row[0])

    def test_publish_restore_republish_and_cross_series_ownership(self):
        book = self.wait('assemble')
        self.assertTrue(book['build']['published'])
        public = self.path()
        self.assertEqual(public.parent,self.paths[0].parent)
        self.assertFalse(self.paths[0].exists())
        self.assertFalse(self.paths[1].exists())
        self.assertFalse(list(self.private.glob('*.cbz')))
        self.assertEqual(publication.native_bindings(self.db,1),{str(public):[1]})
        self.assertEqual(publication.native_bindings(self.db,2),{str(public):[2]})
        self.assertEqual(publication.hidden_collected_volumes(self.db), {2})
        self.assertEqual(book['owned_count'],2)
        self.assertTrue(book['issues'][0]['verified_tpb_ids'])
        book = self.wait('disassemble')
        self.assertFalse(public.exists())
        self.assertEqual(ZipFile(self.paths[0]).read('000001.png'), png('red'))
        self.assertEqual(book['build']['recovered'],[501,502])
        self.assertEqual(ZipFile(self.paths[1]).read('000001.png'), png('green'))
        self.assertFalse(list(self.private.glob('*.cbz')))
        self.assertEqual(publication.native_bindings(self.db,1),{})
        self.assertEqual(publication.hidden_collected_volumes(self.db), set())
        self.assertTrue(self.wait('assemble')['build']['published'])
        self.assertFalse(self.paths[0].exists())
        self.assertTrue(public.exists())
        self.assertFalse(self.paths[1].exists())
        self.assertFalse(list(self.private.glob('*.cbz')))
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_legacy_private_archive_can_publish_without_reassembling(self):
        with patch.object(publication,'publish'):
            book = self.wait('assemble')
        self.assertFalse(book['build']['published'])
        self.assertTrue(self.paths[0].exists())
        sha = book['build']['sha256']
        book = self.wait('publish')
        self.assertEqual(book['build']['sha256'],sha)
        self.assertTrue(book['build']['published'])
        self.assertFalse(self.paths[0].exists())

    def test_conflicting_target_never_replaces_originals(self):
        path = self.paths[0].parent / 'TPB - Crossroads [K1].cbz'
        path.write_bytes(b'foreign file')
        with self.assertLogs(worker.log,level='ERROR'):
            book = self.wait('assemble','failed')
        self.assertFalse(book['build']['published'])
        self.assertTrue(book['build']['verified'])
        self.assertEqual(path.read_bytes(),b'foreign file')
        self.assertEqual(self.paths[0].read_bytes(),self.originals[0])
        path.unlink()
        self.assertTrue(self.wait('publish')['build']['published'])

    def test_changed_source_preserved_on_legacy_publication(self):
        with patch.object(publication,'publish'):
            self.wait('assemble')
        self.paths[0].write_bytes(b'not the indexed original')
        self.assertTrue(self.wait('publish')['build']['published'])
        self.assertEqual(self.paths[0].read_bytes(),b'not the indexed original')

    def test_conflicting_restore_does_not_remove_published_book(self):
        self.wait('assemble')
        public = self.path()
        self.paths[0].write_bytes(b'new file')
        with self.assertLogs(worker.log,level='ERROR'):
            self.wait('disassemble','failed')
        self.assertTrue(public.exists())
        self.assertEqual(self.paths[0].read_bytes(),b'new file')
        self.paths[0].unlink()
        self.wait('disassemble')
        self.assertFalse(public.exists())
        self.assertEqual(ZipFile(self.paths[0]).read('000001.png'), png('red'))

    def test_cover_update_republishes_same_path_and_restores(self):
        from Tbackend.features import tpb_assembly
        self.wait('assemble')
        public = self.path()
        old = public.read_bytes()
        selection, art = tpb_assembly.AssemblyTests._cover_candidate(self)
        self.request('PUT','/1/cover',selection)
        until = time.monotonic()+8
        while time.monotonic()<until:
            job = self.request(suffix='/jobs')['1']
            if job['status'] in ('done','failed'):
                self.assertEqual(job['status'],'done',job)
                break
            time.sleep(.02)
        else:
            self.fail('Cover operation timed out')
        self.assertEqual(public,self.path())
        self.assertNotEqual(public.read_bytes(),old)
        with ZipFile(public) as z:
            self.assertEqual(z.read('000001.jpg'),art)
        self.assertTrue(self.request(suffix='/1')['build']['published'])
        self.wait('disassemble')
        self.assertFalse(public.exists())
        self.assertEqual(ZipFile(self.paths[0]).read('000001.png'), png('red'))

    def test_never_hide_special_with_uncollected_issue_or_damaged_archive(self):
        self.wait('assemble')
        self.assertEqual(publication.hidden_collected_volumes(self.db), {2})
        self.db.execute("INSERT INTO issues(id,comicvine_id,volume_id,issue_number,calculated_issue_number) VALUES (10,510,2,'2',2)")
        self.assertEqual(publication.hidden_collected_volumes(self.db), set())
        self.db.execute("DELETE FROM issues WHERE id=10")
        self.path().write_bytes(b'not a verified archive')
        self.assertEqual(publication.hidden_collected_volumes(self.db), set())

    def test_finalize_reimport_with_changed_comicinfo(self):
        self.wait('assemble')
        with ZipFile(self.paths[1], 'w') as z:
            z.writestr('different-name.png', png('green'))
            z.writestr('ComicInfo.xml', '<ComicInfo><Title>Updated</Title></ComicInfo>')
        self.db.execute('INSERT INTO files(filepath,size) VALUES (?,?)',
                        (str(self.paths[1]), self.paths[1].stat().st_size))
        fid = self.db.lastrowid
        self.db.execute('INSERT INTO issues_files VALUES (?,2,0)', (fid,))
        self.db.connection.commit()
        self.assertNotIn(2, publication.hidden_collected_volumes(self.db))
        self.assertEqual(self.request(suffix='/1')['build']['retained'], 1)
        book = self.wait('publish')
        self.assertEqual(book['build']['retained'], 0)
        self.assertFalse(self.paths[1].exists())
        self.assertIn(2, publication.hidden_collected_volumes(self.db))
        self.wait('disassemble')
        self.assertEqual(ZipFile(self.paths[1]).read('000001.png'), png('green'))

    def test_finalize_keeps_a_different_valid_edition_and_reports_reason(self):
        self.wait('assemble')
        with ZipFile(self.paths[1], 'w') as z:
            z.writestr('page.png', png('red'))
        self.db.execute('INSERT INTO files(filepath,size) VALUES (?,?)',
                        (str(self.paths[1]), self.paths[1].stat().st_size))
        self.db.execute('INSERT INTO issues_files VALUES (?,2,0)', (self.db.lastrowid,))
        self.db.connection.commit()
        book = self.wait('publish')
        self.assertTrue(self.paths[1].exists())
        self.assertEqual(book['build']['retained'], 1)
        self.assertIn('different pages', book['job']['error'])

    def test_duplicate_collection_alias_hidden_only_if_verified_same_file(self):
        self.wait('assemble')
        public = self.path()
        self.assertTrue(publication.indexed_collection(public))
        self.assertFalse(publication.indexed_collection(self.paths[2]))
        self.db.execute("""INSERT INTO volumes
            (id,title,year,comicvine_id,root_folder,folder,special_version)
            VALUES(4,'Superman',2023,104,1,?,'volume-as-issue')""", (str(public.parent),))
        self.db.execute("""INSERT INTO issues(id,comicvine_id,volume_id,issue_number,calculated_issue_number)
            VALUES(4,504,4,'1',1)""")
        fid = self.db.execute('SELECT id FROM files WHERE filepath=?',(str(public),)).fetchone()[0]
        self.db.execute('INSERT INTO issues_files VALUES (?,4,0)', (fid,))
        self.assertIn(4, publication.hidden_collected_volumes(self.db))
        self.db.execute('INSERT INTO issues_files VALUES (3,4,0)')
        self.assertNotIn(4, publication.hidden_collected_volumes(self.db))
        self.assertTrue(public.exists())
