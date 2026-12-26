import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_data


class AppDataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.old, self.new = Path(temp.name) / "old", Path(temp.name) / "new" / "data"
        self.old.mkdir()

    def write(self, *names):
        for name in names:
            (self.old / name).write_text(name)

    def test_copies_once_and_keeps_originals(self):
        self.write("schedule.json", "credentials.json", "user_info.db", "automation.log")
        app_data.prepare(self.new, self.old)
        self.assertEqual({p.name for p in self.new.iterdir()}, {"schedule.json", "credentials.json"})
        self.assertTrue((self.old / "schedule.json").exists())
        (self.new / "schedule.json").write_text("new")
        app_data.prepare(self.new, self.old)
        self.assertEqual((self.new / "schedule.json").read_text(), "new")

    def test_unmigrated_legacy_login_is_carried_over(self):
        self.write("user_info.db", "schedule.json")
        app_data.prepare(self.new, self.old)
        self.assertEqual({p.name for p in self.new.iterdir()}, {"user_info.db", "schedule.json"})

    def test_failed_copy_can_be_retried(self):
        self.write("schedule.json", "credentials.json")
        copy = app_data.shutil.copy2

        def full_disk(source, target):
            copy(source, target)
            if source.name == "credentials.json":
                raise OSError
        with patch("app_data.shutil.copy2", side_effect=full_disk), self.assertRaises(OSError):
            app_data.prepare(self.new, self.old)
        self.assertFalse(list(self.new.iterdir()))
        app_data.prepare(self.new, self.old)
        self.assertEqual(len(list(self.new.iterdir())), 2)

    def test_only_one_instance_until_released(self):
        app_data.prepare(self.new, self.old)
        first = app_data.acquire_single_instance(self.new)
        self.assertIsNotNone(first)
        self.assertIsNone(app_data.acquire_single_instance(self.new))
        first.close()
        again = app_data.acquire_single_instance(self.new)
        self.assertIsNotNone(again)
        again.close()

    def test_settings_round_trip_and_damage(self):
        app_data.prepare(self.new, self.old)
        self.assertEqual(app_data.load_settings(self.new), {})
        app_data.save_settings(self.new, {"keep_awake": True})
        self.assertEqual(app_data.load_settings(self.new), {"keep_awake": True})
        (self.new / "settings.json").write_text("[")
        self.assertEqual(app_data.load_settings(self.new), {})

    def test_show_request_is_taken_once(self):
        app_data.prepare(self.new, self.old)
        app_data.request_show(self.new)
        self.assertTrue(app_data.take_show_request(self.new))
        self.assertFalse(app_data.take_show_request(self.new))
