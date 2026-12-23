from unittest.mock import AsyncMock, patch

from backend.implementations import volumes
from Tbackend.features.tpb_library import LibraryFixture


class RefreshTests(LibraryFixture):
    def refresh(self, issue_count, issues):
        volume = dict(comicvine_id=101, title='Superman', aliases=[], year=2023,
                      publisher='DC', volume_number=1, description='', site_url='',
                      cover=None, issue_count=issue_count)
        with patch.object(volumes, 'get_db', return_value=self.db), \
                patch.object(volumes, 'commit', self.db.connection.commit), \
                patch.object(volumes, 'scan_files'), \
                patch.object(volumes, 'determine_special_version', return_value=None), \
                patch.object(volumes, 'ComicVine') as cv:
            cv.return_value.fetch_volumes = AsyncMock(return_value=[volume])
            cv.return_value.fetch_issues = AsyncMock(return_value=issues)
            volumes.refresh_and_scan(1)
        return self.db.execute(
            'SELECT last_cv_fetch FROM volumes WHERE id=1').fetchone()[0]

    def test_missing_issues_are_retried(self):
        self.db.execute('UPDATE volumes SET last_cv_fetch=5 WHERE id=1')
        self.assertEqual(self.refresh(2, []), 5)

    def test_complete_answer_is_recorded(self):
        issue = dict(volume_id=101, comicvine_id=501, issue_number='1',
                     calculated_issue_number=1.0, title='', date=None,
                     description='')
        self.assertGreater(self.refresh(1, [issue]), 5)
