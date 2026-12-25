"""OMRON クライアント (ログイン、デバイス検出、測定値の取得とパース) のテスト。"""

from __future__ import annotations

import unittest
from unittest import mock

from app.client import (
    REQUEST_TIMEOUT,
    VT_BMI_FIGURE,
    VT_KG_FIGURE,
    WEIGHT_UNIT_G,
    WEIGHT_UNIT_KG,
    WEIGHT_UNIT_LB,
    WEIGHT_UNIT_ST,
    OmronConnectV1,
    parse_scale_measurement,
)

DEVICE = {"deviceCategory": "1", "deviceModel": "HBF-TEST", "deviceSerialID": "SN1", "userNumberInDevice": "1"}


def _client(*bodies: dict) -> tuple[OmronConnectV1, mock.Mock]:
    """`bodies` を順に返すセッションを持つクライアントを作る。"""

    client = OmronConnectV1()
    session = mock.Mock(headers={})
    session.post.side_effect = [mock.Mock(**{"json.return_value": body}) for body in bodies]
    client._session = session
    return client, session.post


def _page(measures: list, next_key: str | None = None, serial: str = "SN1") -> dict:
    """measureData の 1 ページ分の応答を作る。"""

    returned: dict = {"deviceModelList": [{"deviceSerialIDList": [{"deviceSerialID": serial, "measureList": measures}]}]}
    if next_key:
        returned["nextPaginationKey"] = next_key
    return {"returnedValue": returned}


class LoginTest(unittest.TestCase):
    def test_token_is_sent_on_later_requests(self):
        client, post = _client({"access_token": "tok"})
        client.login("a@example.com", "pw")
        self.assertEqual(client._session.headers["authorization"], "Bearer tok")
        self.assertEqual(post.call_args.kwargs["json"], {"username": "a@example.com", "password": "pw"})
        self.assertEqual(post.call_args.kwargs["timeout"], REQUEST_TIMEOUT)

    def test_response_without_token_raises_without_password(self):
        client, _ = _client({"error": "invalid_grant"})
        with self.assertRaisesRegex(RuntimeError, "login failed") as raised:
            client.login("a@example.com", "s3cret-pw")
        self.assertNotIn("s3cret-pw", str(raised.exception))


class DevicesTest(unittest.TestCase):
    def test_follows_pages_skips_profile_zero_and_deduplicates(self):
        def body(serials_users, next_key=0):
            devices = [{"deviceSerialID": s, "userNumberInDevice": u} for s, u in serials_users]
            model = {"deviceModel": "HBF-TEST", "deviceSerialIDList": devices + [{"userNumberInDevice": "2"}]}
            category = {"deviceCategory": "1", "deviceModelList": [model]}
            return {
                "returnedValue": {
                    "syncList": [{"deviceCategoryList": [category]}],
                    "nextPaginationKey": next_key,
                }
            }

        client, post = _client(body([("SN1", "0"), ("SN1", "1")], next_key=5), body([("SN1", "1"), ("SN2", "1")]))

        devices = client.get_registered_devices()

        self.assertEqual([(d["deviceSerialID"], d["userNumberInDevice"]) for d in devices], [("SN1", "1"), ("SN2", "1")])
        self.assertEqual(devices[0], DEVICE)
        self.assertEqual([c.kwargs["json"]["lastSyncDate"] for c in post.call_args_list], [0, 5])
        self.assertEqual({c.kwargs["timeout"] for c in post.call_args_list}, {REQUEST_TIMEOUT})


class MeasurementsTest(unittest.TestCase):
    def test_follows_pagination_key_until_absent(self):
        client, post = _client(_page([{"n": 1}], "1/200"), _page([{"n": 2}], "2/200"), _page([{"n": 3}]))

        self.assertEqual(client.get_measurements(DEVICE, search_date_from=42), [{"n": 1}, {"n": 2}, {"n": 3}])

        payloads = [c.kwargs["json"] for c in post.call_args_list]
        self.assertEqual([p.get("paginationKey") for p in payloads], [None, "1/200", "2/200"])
        self.assertEqual({p["searchDateFrom"] for p in payloads}, {42})
        self.assertEqual({c.kwargs["timeout"] for c in post.call_args_list}, {REQUEST_TIMEOUT})

    def test_stops_on_page_without_data_for_the_device(self):
        # 無限ループを防ぐ終了条件。次ページのキーが返っていても打ち切る。
        client, post = _client(_page([{"n": 1}], "1/200"), _page([{"n": 9}], "2/200", serial="OTHER"))
        self.assertEqual(client.get_measurements(DEVICE), [{"n": 1}])
        self.assertEqual(post.call_count, 2)

    def test_accepts_list_shaped_and_empty_returned_value(self):
        client, _ = _client({"returnedValue": [_page([{"n": 1}])["returnedValue"]]}, {"returnedValue": []})
        self.assertEqual(client.get_measurements(DEVICE), [{"n": 1}])
        self.assertEqual(client.get_measurements(DEVICE), [])

    def test_error_code_keeps_earlier_pages_and_logs_a_single_line_warning(self):
        client, _ = _client(_page([{"n": 1}], "1/200"), {"returnedValue": {"errorCode": "SYNTHETIC\nFAILURE"}})
        with self.assertLogs("app.client", level="WARNING") as logs:
            self.assertEqual(client.get_measurements(DEVICE), [{"n": 1}])
        message = logs.records[0].getMessage()
        self.assertIn("SYNTHETIC", message)
        self.assertNotIn("\n", message)


class ParseTest(unittest.TestCase):
    def _measurement(self, weight: list, **extra) -> dict:
        return {
            "measureDateTo": 1767225600000,
            "timeZone": "Asia/Tokyo",
            "bodyIndexList": {VT_KG_FIGURE: weight},
            **extra,
        }

    def test_builds_row_with_scaled_values_and_local_time(self):
        m = self._measurement([6055, WEIGHT_UNIT_KG, -2, 1])
        m["bodyIndexList"][VT_BMI_FIGURE] = [221, 0, -1, 1]

        row = parse_scale_measurement(m, DEVICE)

        self.assertEqual(row["weight_kg"], 60.55)
        self.assertEqual(row["bmi"], 22.1)
        self.assertIsNone(row["body_fat_percentage"])
        self.assertEqual(row["measured_at_utc"], "2026-01-01T00:00:00+00:00")
        self.assertEqual(row["measured_at_local"], "2026-01-01T09:00:00+09:00")
        self.assertEqual(
            (row["device_model"], row["device_serial"], row["user_number_in_device"], row["_measurement_ms"]),
            ("HBF-TEST", "SN1", "1", 1767225600000),
        )

    def test_converts_weight_units_to_kg(self):
        cases = [(WEIGHT_UNIT_G, 60000, 60.0), (WEIGHT_UNIT_LB, 100, 45.36), (WEIGHT_UNIT_ST, 10, 63.5)]
        for unit, value, expected in cases:
            with self.subTest(unit=unit):
                row = parse_scale_measurement(self._measurement([value, unit, 0, 1]), DEVICE)
                self.assertEqual(row["weight_kg"], expected)

    def test_unknown_timezone_falls_back_to_utc(self):
        m = self._measurement([60, WEIGHT_UNIT_KG, 0, 1], timeZone="Mars/Olympus")
        row = parse_scale_measurement(m, DEVICE)
        self.assertEqual(row["measured_at_local"], row["measured_at_utc"])

    def test_entry_without_weight_is_ignored(self):
        self.assertIsNone(parse_scale_measurement({"measureDateTo": 0, "bodyIndexList": {}}, DEVICE))


if __name__ == "__main__":
    unittest.main()
