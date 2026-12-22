import hashlib
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from backend.features.tpb import archive, storage, worker
from backend.internals.db import DBConnection


class Signatures(TestCase):
    def test_confirmed_signature_survives_restart(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / 'book.cbz'
            path.write_bytes(b'collected edition')
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            old = archive.stamp(path)
            old[4] -= 1  # Same bytes, older change time.
            with patch.object(DBConnection, 'default_file', str(root / 'k.db')):
                storage._verified.clear()
                self.assertTrue(storage.unchanged(path, old, sha))
                storage._verified.clear()  # A restarted server.
                with patch.object(storage, 'checksum') as hashing:
                    self.assertTrue(storage.unchanged(path, old, sha))
                    hashing.assert_not_called()
                path.write_bytes(b'collected editioN')
                storage._verified.clear()
                self.assertFalse(storage.unchanged(path, old, sha))


class Sidecars(TestCase):
    def test_metron_metadata_does_not_block_a_source(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'issue.cbz'
            with ZipFile(path, 'w') as z:
                z.writestr('001.jpg', b'page')
                z.writestr('MetronInfo.xml', b'<MetronInfo/>')
            with ZipFile(path) as z:
                self.assertEqual(archive._image_members(z)[0], ['001.jpg'])


class BusyDatabase(TestCase):
    def test_job_state_is_retried_while_locked(self):
        db = Mock()
        db.execute.side_effect = [sqlite3.OperationalError('database is locked'), 'saved']
        with patch.object(worker, 'sleep') as pause:
            self.assertEqual(worker._persist(db, 'UPDATE x'), 'saved')
        pause.assert_called_once_with(1)

    def test_other_errors_are_not_retried(self):
        db = Mock()
        db.execute.side_effect = sqlite3.OperationalError('no such table: x')
        with self.assertRaises(sqlite3.OperationalError):
            worker._persist(db, 'UPDATE x')
