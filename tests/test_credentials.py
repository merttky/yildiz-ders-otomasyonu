import json
import os
import shelve
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import credentials


class TestCredentials(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "credentials.json"
        self.legacy = self.path.with_name("user_info")
        self.vault = {}
        self.backend = Mock()
        self.backend.set_password.side_effect = lambda s, u, p: self.vault.update({(s, u): p})
        self.backend.get_password.side_effect = lambda s, u: self.vault.get((s, u))
        self.backend.delete_password.side_effect = lambda s, u: self.vault.pop((s, u))
        patches = patch.multiple(credentials, CREDENTIALS_FILE=self.path,
                                 LEGACY_USER_FILE=self.legacy, KEYRING_AVAILABLE=True,
                                 keyring=self.backend)
        patches.start()
        self.addCleanup(patches.stop)

    def test_missing_keyring(self):
        with patch.object(credentials, "KEYRING_AVAILABLE", False):
            self.assertIs(credentials.save_credentials("user", "secret"), False)
            self.assertIs(credentials.save_webhook_url("secret-url"), False)
            self.assertFalse(self.path.exists())

    def test_locked_vault_preserves_record(self):
        credentials.save_credentials("old", "original", "old-url")
        before = self.path.read_bytes()
        self.backend.set_password.side_effect = RuntimeError()
        self.assertIs(credentials.save_credentials("new", "secret"), False)
        self.assertIs(credentials.save_webhook_url("secret-url"), False)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(credentials.load_credentials(), ("old", "original", "old-url"))

    def test_legacy_json_wins_until_secure_save(self):
        self.vault[credentials.SERVICE_NAME, "user"] = "stale"
        self.path.write_text(json.dumps(dict(username="user", fallback_password="latest",
                                             discord_webhook_url="old-url")))
        self.assertEqual(credentials.load_credentials(), ("user", "latest", "old-url"))
        self.assertIs(credentials.save_credentials(" user ", " secret "), True)
        self.assertNotIn("fallback_password", self.path.read_text())
        self.assertEqual(credentials.load_credentials(), ("user", " secret ", "old-url"))
        self.assertIs(credentials.save_webhook_url(" new-url "), True)
        self.assertNotIn("new-url", self.path.read_text())
        self.assertNotIn("discord_webhook_url", json.loads(self.path.read_text()))
        self.assertEqual(credentials.load_webhook_url(), "new-url")
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertIs(credentials.save_webhook_url(""), True)
        self.assertEqual(credentials.load_credentials(), ("user", " secret ", ""))

    def test_shelve_retry_keeps_original_only(self):
        with shelve.open(str(self.legacy)) as db:
            db.update(username="user", password="secret", discord_webhook_url="hook")
        originals = set(self.legacy.parent.iterdir())
        with patch.object(credentials, "KEYRING_AVAILABLE", False):
            self.assertEqual(credentials.load_credentials(), ("user", "secret", "hook"))
            self.assertEqual(set(self.legacy.parent.iterdir()), originals)
        self.assertEqual(credentials.load_credentials(), ("user", "secret", "hook"))
        self.assertEqual(set(self.legacy.parent.iterdir()), originals | {self.path})
        self.assertNotIn("secret", self.path.read_text())
        self.assertNotIn('"hook"', self.path.read_text())
        credentials.clear_credentials()
        self.assertEqual(credentials.load_credentials(), ("", "", ""))
        self.assertFalse(self.vault)

    def test_bad_metadata_is_preserved(self):
        self.path.write_text("{")
        self.assertIs(credentials.save_credentials("user", "secret"), False)
        self.assertEqual(self.path.read_text(), "{")
        self.assertFalse(self.vault)

    def test_silent_backend_does_not_discard_legacy_secrets(self):
        self.backend.set_password.side_effect = None
        self.path.write_text('{"username":"user","fallback_password":"old","discord_webhook_url":"hook"}')
        self.assertIs(credentials.save_credentials("user", "new"), False)
        self.assertIs(credentials.save_webhook_url("new-hook"), False)
        self.assertEqual(credentials.load_credentials(), ("user", "old", "hook"))

    def test_webhook_edit_preserves_pending_shelf_login(self):
        with shelve.open(str(self.legacy)) as db:
            db.update(username="user", password="secret", discord_webhook_url="hook")
        self.assertIs(credentials.save_webhook_url("new-hook"), True)
        self.assertEqual(credentials.load_credentials(), ("user", "secret", "new-hook"))
