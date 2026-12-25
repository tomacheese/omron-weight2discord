"""常駐ループのテスト。"""

from __future__ import annotations

import unittest
from unittest import mock

import requests

from app import scheduler


class SchedulerTest(unittest.TestCase):
    def test_failed_pass_is_logged_and_retried_after_interval(self):
        sync = mock.Mock(side_effect=[requests.exceptions.ReadTimeout("slow"), None])
        sleep = mock.Mock(side_effect=[None, SystemExit(0)])
        with mock.patch.object(scheduler, "run_sync", sync), mock.patch.object(
            scheduler.time, "sleep", sleep
        ), mock.patch.object(scheduler, "init_error_reporting"), mock.patch.object(
            scheduler, "get_config", return_value={}
        ), self.assertLogs("app.scheduler", level="ERROR"), self.assertRaises(SystemExit):
            scheduler.main()
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(sleep.call_args_list, [mock.call(scheduler.INTERVAL_SECONDS)] * 2)


if __name__ == "__main__":
    unittest.main()
