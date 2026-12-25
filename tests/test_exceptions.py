import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import schedule_store as store


class TestExceptions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "schedule.json"
        paths = patch.object(store, "SCHEDULE_FILE", self.path)
        paths.start()
        self.addCleanup(paths.stop)
        self.lesson = dict(hour="09:00", desc="Test", program_no="42", end_time="10:45", source="lms")
        self.day = dt.date(2026, 12, 25)
        store.save_schedule({"Friday": [self.lesson]})

    def test_dated_lesson_runs_once_and_old_skips_are_dropped(self):
        once = dict(self.lesson, hour="11:00", end_time="12:00", date="2026-12-25")
        store.save_schedule({"Friday": [dict(self.lesson, skip_dates=["2026-12-25"]), once]})
        loaded = store.load_schedule(strict=True)
        self.assertEqual(store.lessons_for_date(loaded, self.day), [self.lesson, once])
        self.assertEqual(store.lessons_for_date(loaded, self.day + dt.timedelta(days=7)), [self.lesson])

    def test_bad_dates_cannot_become_recurring_lessons(self):
        for fields in (dict(date="2026-12-26"), dict(date="2026-13-01"),
                       dict(end_time="08:00")):
            store.save_schedule({"Friday": [dict(self.lesson, **fields)]})
            self.assertFalse(store.load_schedule())
            with self.assertRaises(ValueError):
                store.load_schedule(strict=True)

    def test_old_schedule_has_no_new_fields(self):
        original = {"Friday": [dict(desc="Eski", hour="08:00")]}
        store.save_schedule(original)
        self.assertEqual(store.load_schedule(strict=True), original)
