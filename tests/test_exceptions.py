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

    def test_skip_only_one_occurrence_and_restore(self):
        store.toggle_skip("Friday", 0, self.day, self.lesson)
        loaded = store.load_schedule(strict=True)
        self.assertEqual(store.lessons_for_date(loaded, self.day), [])
        self.assertEqual(len(store.lessons_for_date(loaded, self.day + dt.timedelta(days=7))), 1)
        store.toggle_skip("Friday", 0, self.day, loaded["Friday"][0])
        self.assertEqual(store.load_schedule(), {"Friday": [self.lesson]})

    def test_makeup_uses_original_identity_but_only_one_date(self):
        date = self.day + dt.timedelta(days=1)
        store.add_makeup(self.lesson, date, "11:00", "12:20")
        loaded = store.load_schedule(strict=True)
        items = store.lessons_for_date(loaded, date)
        self.assertEqual(items, [dict(hour="11:00", end_time="12:20", desc="Test",
                                      program_no="42", date="2026-12-26")])
        self.assertEqual(store.lessons_for_date(loaded, date + dt.timedelta(days=7)), [])
        self.assertEqual(loaded["Friday"], [self.lesson])

    def test_reject_duplicate_invalid_and_stale_edits(self):
        for start, end in [("10:45", "09:00"), ("09:00", "10:45"), ("9", "12:00")]:
            with self.assertRaises(ValueError):
                store.add_makeup(self.lesson, self.day, start, end)
        with self.assertRaises(ValueError):
            store.toggle_skip("Friday", 0, self.day, dict(self.lesson, hour="10:00"))
        self.assertEqual(store.load_schedule(strict=True), {"Friday": [self.lesson]})

    def test_bad_dates_cannot_become_recurring_lessons(self):
        for fields in (dict(date="2026-12-26"), dict(date="2026-13-01"),
                       dict(skip_dates="2026-12-25"), dict(end_time="08:00")):
            store.save_schedule({"Friday": [dict(self.lesson, **fields)]})
            self.assertFalse(store.load_schedule())
            with self.assertRaises(ValueError):
                store.load_schedule(strict=True)

    def test_old_schedule_has_no_new_fields(self):
        original = {"Friday": [dict(desc="Eski", hour="08:00")]}
        store.save_schedule(original)
        self.assertEqual(store.load_schedule(strict=True), original)
