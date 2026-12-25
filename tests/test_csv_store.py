"""CSV の永続化と重複排除キーのテスト。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import csv_store
from app.client import CSV_FIELDS


class CsvStoreTest(unittest.TestCase):
    def test_header_is_written_once_and_internal_keys_are_dropped(self):
        row = {"measured_at_utc": "t1", "device_serial": "SN1", "user_number_in_device": 1, "_measurement_ms": 1}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "weight.csv"
            csv_store.append_rows(path, [])
            self.assertFalse(path.exists())
            csv_store.append_rows(path, [row])
            csv_store.append_rows(path, [{**row, "measured_at_utc": "t2"}])

            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], ",".join(CSV_FIELDS))
            self.assertEqual(len(lines), 3)
            loaded = csv_store.load_existing(path)

        # 読み戻した文字列の行と、API 由来の int の行が同じキーになる。
        self.assertEqual(csv_store.dedup_key(loaded[0]), csv_store.dedup_key(row))


if __name__ == "__main__":
    unittest.main()
