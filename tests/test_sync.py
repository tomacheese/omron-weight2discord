"""`run_sync()` のテスト。OMRON と Discord の HTTP と設定の読み込みを差し替え、パースから通知までは実コードを通す。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from app import csv_store, sync
from app.client import VT_KG_FIGURE, WEIGHT_UNIT_KG

WEBHOOK = "https://discord.example/api/webhooks/secret-id/secret-token"
PASSWORD = "s3cret-pw"
DSN = "https://secret-key@glitchtip.example/1"
CONFIG = {
    "OMRON_CONNECT_EMAIL": "a@example.com",
    "OMRON_CONNECT_PASSWORD": PASSWORD,
    "DISCORD_WEBHOOK": WEBHOOK,
    "SENTRY_DSN": DSN,
}
T1 = 1767225600000  # 2026-01-01T00:00:00Z
T2 = T1 + 86_400_000


def _measurement(ms: int) -> dict:
    return {"measureDateTo": ms, "timeZone": "Asia/Tokyo", "bodyIndexList": {VT_KG_FIGURE: [605, WEIGHT_UNIT_KG, -1, 1]}}


def _response(status: int, body: dict | None = None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r.url = WEBHOOK
    r._content = json.dumps(body or {}).encode()
    return r


class FakeOmron:
    """`requests.Session.post` の代替。測定値を返し、`measureData` の要求内容を記録する。"""

    def __init__(self, *measurements: dict) -> None:
        self.measurements = list(measurements)
        self.searches: list[dict] = []

    def post(self, url, json=None, timeout=None):
        if url.endswith("/oauth2/token"):
            return _response(200, {"access_token": "tok"})
        if url.endswith("/synchronizeDeviceConfData"):
            categories = [
                {
                    "deviceCategory": category,
                    "deviceModelList": [
                        {"deviceModel": model, "deviceSerialIDList": [{"deviceSerialID": serial, "userNumberInDevice": 1}]}
                    ],
                }
                for category, model, serial in (("1", "HBF-TEST", "SN1"), ("0", "BPM-TEST", "BP1"))
            ]
            return _response(200, {"returnedValue": {"syncList": [{"deviceCategoryList": categories}]}})
        self.searches.append(json)
        devices = [{"deviceSerialID": json["deviceSerialID"], "measureList": self.measurements}]
        return _response(200, {"returnedValue": {"deviceModelList": [{"deviceSerialIDList": devices}]}})


class RunSyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)

    def _run(self, omron: FakeOmron, discord=204, config: dict | None = None, **kwargs):
        """1 パス実行する。`discord` はステータスコードか送出する例外。戻り値は (新規行, webhook の mock)。"""

        webhook = mock.Mock(
            side_effect=discord if isinstance(discord, Exception) else None,
            return_value=None if isinstance(discord, Exception) else _response(discord),
        )
        with mock.patch.object(sync, "get_config", return_value=CONFIG if config is None else config), mock.patch(
            "app.client.requests.Session.post", side_effect=omron.post
        ), mock.patch("app.discord_notify.requests.post", webhook):
            return sync.run_sync(self.data_dir, **kwargs), webhook

    def _json(self, name: str) -> dict:
        return json.loads((self.data_dir / name).read_text(encoding="utf-8"))

    def _csv(self) -> list[dict]:
        return csv_store.load_existing(self.data_dir / "weight_data.csv")

    def test_new_records_are_saved_and_notified_oldest_first(self):
        new_rows, webhook = self._run(FakeOmron(_measurement(T2), _measurement(T1)))

        self.assertEqual(len(new_rows), 2)
        self.assertEqual([r["weight_kg"] for r in self._csv()], ["60.5", "60.5"])
        self.assertEqual(self._json("state.json"), {"SN1:1": {"last_synced_ms": T2}})
        self.assertEqual(self._json("outbox.json"), {"pending": []})
        timestamps = [e["timestamp"] for e in webhook.call_args.kwargs["json"]["embeds"]]
        self.assertEqual(timestamps, ["2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00"])

    def test_only_scales_are_searched_and_next_pass_requests_the_difference(self):
        omron = FakeOmron(_measurement(T1))
        self._run(omron)
        _, webhook = self._run(omron)

        self.assertEqual([s["deviceSerialID"] for s in omron.searches], ["SN1", "SN1"])
        self.assertEqual([s["searchDateFrom"] for s in omron.searches], [0, T1 + 1])
        # API が同じレコードを返しても、CSV との重複排除で追記も通知もしない。
        self.assertEqual(len(self._csv()), 1)
        webhook.assert_not_called()

    def test_state_is_seeded_from_existing_csv(self):
        self._run(FakeOmron(_measurement(T1)), config={k: v for k, v in CONFIG.items() if k != "DISCORD_WEBHOOK"})
        (self.data_dir / "state.json").unlink()
        omron = FakeOmron(_measurement(T1))

        new_rows, webhook = self._run(omron)

        self.assertEqual(new_rows, [])
        self.assertEqual(omron.searches[0]["searchDateFrom"], T1 + 1)
        webhook.assert_not_called()

    def test_failed_notification_is_resent_on_next_run(self):
        for failure in (500, requests.Timeout("timed out")):
            with self.subTest(failure=failure):
                for path in self.data_dir.iterdir():
                    path.unlink()
                with self.assertRaises(sync.discord_notify.DiscordNotificationError), self.assertLogs("app.sync"):
                    self._run(FakeOmron(_measurement(T1)), discord=failure)
                self.assertEqual(len(self._csv()), 1)
                self.assertEqual(self._json("state.json")["SN1:1"]["last_synced_ms"], T1)
                self.assertEqual(len(self._json("outbox.json")["pending"]), 1)
                with self.assertRaises(sync.discord_notify.DiscordNotificationError), self.assertLogs("app.sync"):
                    self._run(FakeOmron(_measurement(T2)), discord=failure)

                _, webhook = self._run(FakeOmron())

                self.assertEqual(len(webhook.call_args.kwargs["json"]["embeds"]), 2)
                self.assertEqual(self._json("outbox.json"), {"pending": []})

    def test_record_is_queued_before_csv_append(self):
        with mock.patch.object(csv_store, "append_rows", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self._run(FakeOmron(_measurement(T1)))
        self.assertEqual(len(self._json("outbox.json")["pending"]), 1)
        # 追記に失敗した回は同期位置を進めない。
        self.assertFalse((self.data_dir / "state.json").exists())

    def test_secrets_are_not_logged_or_raised(self):
        with self.assertLogs(level="DEBUG") as logs:
            with self.assertRaises(sync.discord_notify.DiscordNotificationError) as raised:
                self._run(FakeOmron(_measurement(T1)), discord=500)
            self._run(FakeOmron())  # 再送が成功する経路のログも対象にする
        output = "\n".join(logs.output) + str(raised.exception)
        for secret in (PASSWORD, WEBHOOK, "secret-token", DSN):
            self.assertNotIn(secret, output)

    def test_without_webhook_nothing_is_queued(self):
        config = {k: v for k, v in CONFIG.items() if k != "DISCORD_WEBHOOK"}
        with self.assertLogs("app.sync", level="WARNING"):
            _, webhook = self._run(FakeOmron(_measurement(T1)), config=config)
        webhook.assert_not_called()
        self.assertFalse((self.data_dir / "outbox.json").exists())

    def test_notify_false_saves_without_sending(self):
        _, webhook = self._run(FakeOmron(_measurement(T1)), notify=False)
        webhook.assert_not_called()
        self.assertEqual(len(self._csv()), 1)

    def test_missing_credentials_raise(self):
        for key in ("OMRON_CONNECT_EMAIL", "OMRON_CONNECT_PASSWORD"):
            with self.subTest(missing=key), self.assertRaisesRegex(RuntimeError, "not configured"):
                self._run(FakeOmron(), config={k: v for k, v in CONFIG.items() if k != key})


class ConfigTest(unittest.TestCase):
    def test_env_file_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            self.assertEqual(sync.load_env_file(path), {})
            path.write_text("# comment\n\nbroken line\nA = 1 \nB=\"x=y\"\nC='z'\n", encoding="utf-8")
            self.assertEqual(sync.load_env_file(path), {"A": "1", "B": "x=y", "C": "z"})

    def test_environment_overrides_env_file_for_every_setting(self):
        from_file = {key: "file" for key in CONFIG}
        from_environ = {key: "environ" for key in CONFIG}
        with mock.patch.object(sync, "load_env_file", return_value=from_file), mock.patch.dict(
            os.environ, from_environ, clear=True
        ):
            self.assertEqual(sync.get_config(), from_environ)


if __name__ == "__main__":
    unittest.main()
