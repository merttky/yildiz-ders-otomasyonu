import json
import unittest
from unittest.mock import Mock, patch

import requests

import config
import credentials
import discord_notifier
import telegram_notifier
from tests import test_credentials

TOKEN = "123456:" + "A" * 35


def reply(status=200, result=None):
    return Mock(status_code=status, json=Mock(return_value={"ok": status == 200, "result": result}))


class TelegramTests(unittest.TestCase):
    @patch("telegram_notifier.requests.post")
    def test_send_and_errors(self, post):
        post.return_value = reply()
        self.assertEqual(telegram_notifier.send_message(TOKEN, "42", "Merhaba"), "")
        self.assertEqual(post.call_args.kwargs["json"], {"chat_id": "42", "text": "Merhaba"})
        for status in (400, 401, 403, 404, 409, 500):
            post.return_value = reply(status)
            self.assertTrue(telegram_notifier.send_message(TOKEN, "42", "x"))
        post.reset_mock()
        self.assertTrue(telegram_notifier.send_message("../bad", "42", "x"))
        post.assert_not_called()

    def test_token_never_reaches_logs(self):
        error = requests.ConnectionError(f"/bot{TOKEN}/sendMessage")
        with patch("telegram_notifier.requests.post", side_effect=error), \
                self.assertLogs("telegram_notifier", level="WARNING") as logs:
            self.assertEqual(telegram_notifier.send_message(TOKEN, "42", "x"), telegram_notifier.NETWORK_ERROR)
        self.assertNotIn(TOKEN, str(logs.output))
        import logging
        record = logging.LogRecord("x", 20, "", 1, f"url: /bot{TOKEN}/getUpdates", (), None)
        self.assertNotIn("AAAA", config.RedactingFormatter().format(record))

    @patch("telegram_notifier.requests.post")
    def test_find_chat_uses_latest_private_message(self, post):
        def message(number, kind, name):
            return {"message": {"chat": {"id": number, "type": kind, "first_name": name}}}
        post.return_value = reply(result=[message(1, "private", "Eski"), message(2, "private", "Yeni"),
                                          message(-3, "group", None), {"update_id": 4}])
        self.assertEqual(telegram_notifier.find_chat(TOKEN), ("2", "Yeni", ""))
        post.return_value = reply(result=[])
        self.assertTrue(telegram_notifier.find_chat(TOKEN)[2])

    def test_each_channel_is_queued_independently(self):
        Channels = discord_notifier.Channels
        for channels, count in ((Channels(), 0), (Channels("hook"), 1), (Channels("", TOKEN, "42"), 1),
                                (Channels("", TOKEN, ""), 0), (Channels("hook", TOKEN, "42"), 2)):
            with patch.object(discord_notifier, "_executor") as pool:
                sent = discord_notifier.notify_lesson_failed(channels, "Fizik", "Hata", "09:00")
            self.assertEqual((pool.submit.call_count, sent), (count, count > 0))
        text = pool.submit.call_args.args[-1]
        for part in ("Fizik", "09:00", "Hata"):
            self.assertIn(part, text)


class TelegramCredentialTests(unittest.TestCase):
    setUp = test_credentials.TestCredentials.setUp

    def test_roundtrip_keeps_other_settings_and_hides_token(self):
        credentials.save_credentials("user", "secret", "hook")
        self.assertIs(credentials.save_telegram(f" {TOKEN} ", " 42 "), True)
        self.assertEqual(credentials.load_telegram(), (TOKEN, "42"))
        self.assertNotIn(TOKEN, self.path.read_text())
        self.assertEqual(credentials.load_credentials(), ("user", "secret", "hook"))
        self.assertIs(credentials.save_telegram("", ""), True)
        self.assertEqual(credentials.load_telegram(), ("", ""))
        self.assertNotIn("telegram_chat_id", json.loads(self.path.read_text()))
        credentials.save_telegram(TOKEN, "42")
        credentials.clear_credentials()
        self.assertFalse(self.vault)

    def test_edit_preserves_pending_shelf_login(self):
        import shelve
        with shelve.open(str(self.legacy)) as db:
            db.update(username="user", password="secret", discord_webhook_url="hook")
        self.assertIs(credentials.save_telegram(TOKEN, "42"), True)
        self.assertEqual(credentials.load_credentials(), ("user", "secret", "hook"))

    def test_locked_vault_reports_failure(self):
        self.backend.set_password.side_effect = RuntimeError()
        self.assertIs(credentials.save_telegram(TOKEN, "42"), False)
        self.assertEqual(credentials.load_telegram(), ("", ""))
