from unittest.mock import patch

from backend.features import tasks
from Tbackend.features.tpb_library import LibraryFixture


class SchedulerTests(LibraryFixture):
    def test_a_failing_task_does_not_stop_the_scheduler(self):
        self.db.executemany('INSERT INTO task_intervals VALUES (?,?,0)', [
            ('update_all', '0 * * * *'), ('rss_sync', '0,30 * * * *')])
        self.db.connection.commit()
        added = []

        def add(_, task):
            if task.action == 'update_all':
                raise RuntimeError('database is locked')
            added.append(task.action)

        handler = tasks.TaskHandler()
        with patch.object(tasks, 'get_db', return_value=self.db), \
                patch.object(tasks, 'commit', self.db.connection.commit), \
                patch.object(tasks.TaskHandler, 'add', add), \
                patch.object(tasks, 'schedule_next', return_value=2**31), \
                patch.object(tasks, 'Server') as server:
            handler._TaskHandler__check_intervals()
            delay = server.return_value.get_db_timer_thread.call_args.kwargs['interval']
        handler.task_interval_waiter = None

        self.assertEqual(added, ['rss_sync'])
        self.assertGreaterEqual(delay, 60)
        server.return_value.get_db_timer_thread.return_value.start.assert_called_once()
