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

    def test_hide_unfollowed_long_run_borrowed_by_another_series(self):
        self.wait('assemble')
        for n in (2, 3, 4):
            self.db.execute("""INSERT INTO issues(id,comicvine_id,volume_id,issue_number,
                calculated_issue_number,monitored) VALUES (?,?,2,?,?,0)""",
                (10 + n, 510 + n, str(n), n))
        self.db.execute('UPDATE volumes SET monitored=0 WHERE id=2')
        self.assertEqual(publication.hidden_collected_volumes(self.db), {2})
        # However many issues the TPB borrows.
        self.db.executemany('INSERT INTO tpb_members(book_id,issue_cv,position) VALUES (1,?,?)',
                            [(512, 10), (513, 11)])
        self.assertEqual(publication.hidden_collected_volumes(self.db), {2})
        self.db.execute('UPDATE issues SET monitored=1 WHERE id=12')
        self.assertEqual(publication.hidden_collected_volumes(self.db), set())
        self.db.execute('UPDATE issues SET monitored=0 WHERE id=12')
        self.db.execute('UPDATE volumes SET monitored=1 WHERE id=2')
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

    def _reimport_alternate(self, index=1, color='red'):
        with ZipFile(self.paths[index], 'w') as z:
            z.writestr('page.png', png(color))
        self.db.execute('INSERT INTO files(filepath,size) VALUES (?,?)',
                        (str(self.paths[index]), self.paths[index].stat().st_size))
        fid = self.db.lastrowid
        self.db.execute('INSERT INTO issues_files VALUES (?,?,0)', (fid,index+1))
        self.db.connection.commit()
        return fid

    def _retirement(self, approvals, state='done'):
        self.request('POST','/1/retire',{'approvals':approvals},202)
        until = time.monotonic()+8
        while time.monotonic()<until:
            job = self.request(suffix='/jobs')['1']
            if job['status'] in ('done','failed'):
                self.assertEqual(job['status'],state,job)
                return self.request(suffix='/1')
            time.sleep(.02)
        self.fail('Retirement worker timed out')

    @staticmethod
    def _approval(review):
        return {k:review[k] for k in ('file_id','token')}

    def test_explicitly_confirm_alternate_reimport_and_restore_tpb_version(self):
        self.wait('assemble')
        original_archive = self.path().read_bytes()
        fid = self._reimport_alternate()
        reviews = self.request(suffix='/1/retire')
        self.assertEqual(len(reviews),1)
        review = reviews[0]
        self.assertEqual((review['file_id'],review['comicvine_id'],review['status'],
                          review['individual_pages'],review['tpb_pages']), (fid,502,'different',1,1))
        self.assertTrue(self.paths[1].exists())
        self.request('POST','/1/retire',{'approvals':[]},400)
        book = self._retirement([self._approval(review)])
        self.assertEqual(book['build']['retained'],0)
        self.assertFalse(self.paths[1].exists())
        self.assertEqual(self.path().read_bytes(),original_archive)
        self.assertIn(2,publication.hidden_collected_volumes(self.db))
        self.assertEqual(book['owned_count'],2)
        self.wait('disassemble')
        self.assertEqual(ZipFile(self.paths[1]).read('000001.png'),png('green'))
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_retirement_only_removes_confirmed_file(self):
        self.wait('assemble')
        first = self._reimport_alternate(0,'blue')
        second = self._reimport_alternate()
        reviews = {r['file_id']:r for r in self.request(suffix='/1/retire')}
        book = self._retirement([self._approval(reviews[second])])
        self.assertEqual(book['build']['retained'],1)
        self.assertTrue(self.paths[0].exists())
        self.assertFalse(self.paths[1].exists())
        self.assertIn('retained',book['job']['error'])
        self.assertEqual(self.request(suffix='/1/retire')[0]['file_id'],first)

    def test_retirement_rejects_changed_source_shared_file_and_damaged_tpb(self):
        self.wait('assemble')
        fid = self._reimport_alternate()
        review = self.request(suffix='/1/retire')[0]
        with ZipFile(self.paths[1],'w') as z:
            z.writestr('page.png',png('blue'))
        with self.assertLogs(worker.log,level='ERROR'):
            self._retirement([self._approval(review)],'failed')
        self.assertTrue(self.paths[1].exists())
        review = self.request(suffix='/1/retire')[0]
        self.db.execute('INSERT INTO issues_files VALUES (?,3,0)',(fid,))
        self.db.connection.commit()
        self.assertEqual(self.request(suffix='/1/retire')[0]['status'],'blocked')
        with self.assertLogs(worker.log,level='ERROR'):
            self._retirement([self._approval(review)],'failed')
        self.assertTrue(self.paths[1].exists())
        self.db.execute('DELETE FROM issues_files WHERE file_id=? AND issue_id=3',(fid,))
        self.db.connection.commit()
        review = self.request(suffix='/1/retire')[0]
        self.path().write_bytes(b'broken TPB')
        self.request(suffix='/1/retire',status=400)
        with self.assertLogs(worker.log,level='ERROR'):
            self._retirement([self._approval(review)],'failed')
        self.assertTrue(self.paths[1].exists())

    def test_retirement_unreadable_copy_requires_separate_explicit_approval(self):
        self.wait('assemble')
        public = self.path()
        original_archive = public.read_bytes()
        self._reimport_alternate()
        self.paths[1].write_bytes(b'unsupported archive')
        review = self.request(suffix='/1/retire')[0]
        self.assertEqual(review['status'],'unverified')
        self.assertIn('Invalid comic archive signature',review['detail'])
        self.assertIsNone(review['individual_pages'])
        self.assertEqual(review['tpb_pages'],1)
        approval = self._approval(review)
        with self.assertLogs(worker.log,level='ERROR'):
            book = self._retirement([approval],'failed')
        self.assertIn('Explicit approval',book['job']['error'])
        self.assertTrue(self.paths[1].exists())
        approval['allow_unverified'] = True
        # Any byte change invalidates the approval, even if still unreadable.
        self.paths[1].write_bytes(b'other unsupported archive')
        with self.assertLogs(worker.log,level='ERROR'):
            self._retirement([approval],'failed')
        self.assertTrue(self.paths[1].exists())
        approved = dict(self._approval(self.request(suffix='/1/retire')[0]),allow_unverified=True)
        book = self._retirement([approved])
        self.assertEqual(book['build']['retained'],0)
        self.assertEqual(public.read_bytes(),original_archive)
        self.assertFalse(self.paths[1].exists())
        self.assertIn(2,publication.hidden_collected_volumes(self.db))
        self.wait('disassemble')
        self.assertEqual(ZipFile(self.paths[1]).read('000001.png'),png('green'))

    def test_retirement_blocks_indexed_files_even_if_other_members_are_unsupported(self):
        self.wait('assemble')
        public = self.path()
        self._reimport_alternate()
        self.paths[1].write_bytes(public.read_bytes())
        review = self.request(suffix='/1/retire')[0]
        self.assertEqual(review['status'],'blocked')
        self.assertEqual(review['reason'],'Indexed collection')
        self.assertNotIn('token',review)
        with ZipFile(self.paths[1],'a') as z:
            z.writestr('notes.txt','Unsupported sidecar')
        review = self.request(suffix='/1/retire')[0]
        self.assertEqual(review['status'],'blocked')
        self.assertNotIn('token',review)
        self.assertTrue(self.paths[1].exists())

    def test_retirement_protects_outside_folder_and_shared_physical_file(self):
        self.wait('assemble')
        fid = self._reimport_alternate()
        self.paths[1].write_bytes(b'unreadable')
        # An outside path is protected, even if it is exclusively linked to
        # a TPB member in the database.
        outside = self.paths[1].parent.parent / 'other.cbz'
        outside.write_bytes(b'outside')
        self.db.execute('UPDATE files SET filepath=? WHERE id=?',(str(outside),fid))
        self.db.connection.commit()
        review = self.request(suffix='/1/retire')[0]
        self.assertEqual(review['status'],'blocked')
        self.assertNotIn('token',review)
        self.db.execute('UPDATE files SET filepath=? WHERE id=?',(str(self.paths[1]),fid))
        self.db.connection.commit()
        alias = self.paths[1].with_name('alias.cbz')
        import os
        os.link(self.paths[1],alias)
        review = self.request(suffix='/1/retire')[0]
        self.assertEqual(review['status'],'blocked')
        self.assertNotIn('token',review)
        self.assertTrue(outside.exists() and self.paths[1].exists() and alias.exists())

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
