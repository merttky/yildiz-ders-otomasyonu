import io
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config


class TestLogging(unittest.TestCase):
    def test_private_rotated_logs_and_redacted_traceback(self):
        root = logging.getLogger()
        console = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.object(root, "handlers", []), \
                patch.object(root, "level"), patch("sys.stdout", console), \
                patch.object(config, "LOG_MAX_BYTES", 150):
            path = Path(directory) / "test.log"
            path.touch(mode=0o644)
            logger = config.setup_logging(path)
            try:
                logger.info("user %s https://example.org/path?code=hidden1", "hidden2@test.org")
                try:
                    raise RuntimeError("https://discord.com/api/webhooks/123/hidden3 "
                                       "Authorization: Bearer hidden4 token=hidden5 "
                                       "url: /api/webhooks/123/hidden6")
                except RuntimeError:
                    logger.exception("failed")
            finally:
                for handler in root.handlers:
                    handler.close()
            files = list(path.parent.iterdir())
            self.assertGreater(len(files), 1)
            for output in (console.getvalue(), "".join(p.read_text() for p in files)):
                self.assertIn("RuntimeError", output)
                self.assertIn("example.org/path", output)
                self.assertNotIn("hidden", output)
            if os.name != "nt":
                for p in files:
                    self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_discord_error_does_not_log_underlying_request(self):
        import discord_notifier
        import requests
        with patch("discord_notifier.requests.post", side_effect=requests.ConnectionError("private")), \
                self.assertLogs("discord_notifier", level="WARNING") as logs:
            self.assertFalse(discord_notifier.test_webhook("dummy"))
        self.assertNotIn("private", str(logs.output))
