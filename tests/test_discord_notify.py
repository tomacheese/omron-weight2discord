"""Discord の payload 組み立てと送信エラーのテスト。"""

from __future__ import annotations

import unittest
from unittest import mock

import requests

from app import discord_notify

WEBHOOK = "https://discord.example/api/webhooks/secret-id/secret-token"


def _row(n: int, **extra) -> dict:
    return {"weight_kg": 60 + n, "measured_at_utc": f"2026-01-0{n}T00:00:00+00:00", "device_model": "HBF", **extra}


class PayloadTest(unittest.TestCase):
    def test_shows_latest_three_and_counts_the_rest(self):
        payload = discord_notify.build_payload([_row(n) for n in range(1, 6)])
        self.assertEqual([e["title"] for e in payload["embeds"]], ["63 kg", "64 kg", "65 kg"])
        self.assertEqual(payload["content"], "他 2 件も同期済み")
        self.assertNotIn("content", discord_notify.build_payload([_row(1)]))

    def test_fields_contain_only_available_metrics(self):
        embed = discord_notify.build_payload([_row(1, bmi=22.1, body_fat_percentage="", metabolic_age=None)])["embeds"][0]
        self.assertEqual(embed["fields"], [{"name": "BMI", "value": "22.1", "inline": True}])
        self.assertEqual(embed["footer"], {"text": "HBF"})


class SendTest(unittest.TestCase):
    def test_no_records_sends_nothing(self):
        with mock.patch.object(discord_notify.requests, "post") as post:
            discord_notify.notify_new_records(WEBHOOK, [])
        post.assert_not_called()

    def test_error_does_not_expose_request_details(self):
        response = requests.Response()
        response.status_code = 500
        response.url = WEBHOOK
        for post, message in (
            ({"return_value": response}, "Discord webhook request failed with HTTP 500."),
            ({"side_effect": requests.ConnectionError(WEBHOOK)}, "Discord webhook request failed."),
        ):
            with self.subTest(message=message), mock.patch.object(discord_notify.requests, "post", **post):
                with self.assertRaises(discord_notify.DiscordNotificationError) as raised:
                    discord_notify.send_payload(WEBHOOK, {})
                self.assertEqual(str(raised.exception), message)
                self.assertIsNone(raised.exception.__cause__)
                self.assertIsNone(raised.exception.__context__)
                self.assertFalse(hasattr(raised.exception, "response"))


if __name__ == "__main__":
    unittest.main()
