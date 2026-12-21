"""Explicit single-issue searches use the native match pipeline."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import unittest

from backend.base.definitions import SpecialVersion
from backend.features.search_full import auto_search


class ExplicitSearchTests(unittest.TestCase):
    def test_explicit_request_does_not_enable_monitoring_or_search_owned(self):
        volume = SimpleNamespace(monitored=False, special_version=SpecialVersion.NORMAL)
        issue = SimpleNamespace(comicvine_id=888, monitored=False, calculated_issue_number=2)
        with patch('backend.features.search_full.Volume') as model, \
                patch('backend.features.search_full.SearchCoordinator') as coordinator, \
                patch('backend.internals.db.get_db'), \
                patch('backend.features.tpb.library.resolve') as resolve:
            model.return_value.get_data.return_value = volume
            model.return_value.get_issues.return_value = [issue]
            model.return_value.get_issue.return_value.get_data.return_value = issue
            coordinator.return_value.search = AsyncMock(return_value=[
                {'match': False, 'link': 'wrong'}, {'match': True, 'link': 'correct'}])
            resolve.return_value = {888: {'owned': False, 'acquisition': 'none'}}
            self.assertEqual(auto_search(43, 12), [])
            coordinator.assert_not_called()
            self.assertEqual(auto_search(43, 12, explicit=True), [{'match': True, 'link': 'correct'}])
            coordinator.assert_called_once_with(43, [12])
            resolve.return_value = {888: {'owned': True, 'acquisition': 'none'}}
            self.assertEqual(auto_search(43, 12, explicit=True), [])
            resolve.return_value = {888: {'owned': False, 'acquisition': 'queued'}}
            self.assertEqual(auto_search(43, 12, explicit=True), [])
            self.assertFalse(volume.monitored)
            self.assertFalse(issue.monitored)
