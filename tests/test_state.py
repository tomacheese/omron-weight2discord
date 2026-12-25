"""同期状態の永続化とシードのテスト。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import state


class StateTest(unittest.TestCase):
    def test_failed_save_keeps_previous_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "state.json"
            self.assertEqual(state.load_state(path), {})
            state.save_state(path, {"a": 1})
            with mock.patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
                state.save_state(path, {"a": 2})
            self.assertEqual(state.load_state(path), {"a": 1})

    def test_seed_takes_latest_timestamp_per_device_profile(self):
        def row(serial, user, at):
            return {"device_serial": serial, "user_number_in_device": user, "measured_at_utc": at}

        seeded = state.seed_state_from_csv(
            [
                row("SN1", "1", "2026-01-02T00:00:00+00:00"),
                row("SN1", "1", "2026-01-01T00:00:00+00:00"),
                row("SN1", "2", "2026-01-01T00:00:00+00:00"),
            ]
        )

        self.assertEqual(
            seeded, {"SN1:1": {"last_synced_ms": 1767312000000}, "SN1:2": {"last_synced_ms": 1767225600000}}
        )


if __name__ == "__main__":
    unittest.main()
