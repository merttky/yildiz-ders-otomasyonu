import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import automation_service as service
import schedule_store as store
from ytu_client import YTUClient


class ScheduleSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'schedule.json'
        redirect = patch.object(store, 'SCHEDULE_FILE', self.path)
        redirect.start()
        self.addCleanup(redirect.stop)
        self.session = Mock(last_error="")
        self.course = dict(name="Analiz", no="1")
        self.lesson = dict(hour="09:00", desc="Analiz", program_no="1")
        self.next_week = datetime.date.today() + datetime.timedelta(days=7)
        self.day = store.DAYS_CANONICAL[self.next_week.weekday()]

    def preview(self, *slots):
        self.session.get_course_schedule_safe.return_value = list(slots)
        return service.preview_schedules(self.session, [self.course])

    def test_parser_counts_distinct_dates_and_keeps_latest_end(self):
        row = '<tr><td>{0}.12.2026 09:00:00</td><td>{0}.12.2026 {1}:00</td></tr>'
        html = '<table>' + row.format(14, 11) * 2 + row.format('07', 10) + '</table>'
        slots = YTUClient._extract_schedule_from_attendance(Mock(), html)
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]['dates'], ['2026-12-07', '2026-12-14'])
        self.assertEqual(slots[0]['occurrences'], 2)
        self.assertEqual(slots[0]['end_time'], '11:00')

    def test_incomplete_table_cannot_remove_lessons(self):
        client = Mock(last_error="")
        html = ('<table><tr><td>07.12.2026 10:00</td><td>07.12.2026 11:00</td></tr>'
                '<tr><td>08.12.2026 13:00</td><td>?</td></tr></table>')
        YTUClient._extract_schedule_from_attendance(client, html)
        self.assertEqual(client.last_error, 'PARSE_ERROR')

    def test_preview_then_apply_preserves_manual_and_other_courses(self):
        dates = [self.next_week.isoformat()]
        manual = dict(self.lesson, hour="15:00", date=dates[0])
        other = dict(self.lesson, program_no="2")
        old = {self.day: [self.lesson, other,
                          dict(self.lesson, hour="13:00"), manual]}
        store.save_schedule(old)
        preview = self.preview(dict(day=self.day, start_time="10:00", end_time="11:00"))
        self.assertTrue(preview.changed)
        for term in ("09:00", "10:00", "11:00", "13:00"):
            self.assertIn(term, preview.summary)
        self.assertEqual(store.load_schedule(), old)
        service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule()[self.day], [
            other, dict(self.lesson, hour="10:00", end_time="11:00", source="lms"), manual])
        self.assertFalse(self.preview(dict(day=self.day, start_time="10:00", end_time="11:00")).changed)

    def test_one_off_does_not_replace_weekly_lesson(self):
        store.save_schedule({self.day: [self.lesson]})
        date = self.next_week.isoformat()
        slot = dict(day=self.day, start_time="12:00", dates=[date])
        preview = self.preview(slot)
        self.assertIn(date, preview.summary)
        service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule()[self.day], [
            self.lesson, dict(self.lesson, hour="12:00", date=date, source="lms")])
        self.assertFalse(self.preview(slot).changed)

    def test_first_week_lesson_can_be_made_weekly(self):
        slot = dict(day=self.day, start_time="09:00", end_time="10:50", dates=[self.next_week.isoformat()])
        preview = self.preview(slot)
        [(day, lesson)] = preview.one_offs
        self.assertFalse(preview.has_weekly(lesson))
        self.assertIn("aşağıdan seçin", preview.summary)
        self.assertEqual(preview.with_weekly([]).after, preview.after)
        service.apply_schedule_preview(preview.with_weekly([(day, lesson)]))
        self.assertEqual(store.load_schedule()[self.day], [dict(self.lesson, end_time="10:50", source="lms")])
        self.assertFalse(self.preview(slot).changed)

    def test_past_slots_are_not_reintroduced_alongside_new_weekly_lessons(self):
        dates = [(self.next_week + datetime.timedelta(days=i)).isoformat() for i in (-35, -28, 0, 7)]
        preview = self.preview(dict(day=self.day, start_time="09:00", dates=dates[:2]),
                               dict(day=self.day, start_time="10:00", dates=dates[2:]))
        service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule()[self.day], [
            dict(self.lesson, hour="10:00", source="lms")])

    def test_first_week_recent_history_allows_addition_only(self):
        store.save_schedule({self.day: [self.lesson]})
        yesterday = datetime.date.today() - datetime.timedelta(days=1)
        day = store.DAYS_CANONICAL[yesterday.weekday()]
        preview = self.preview(dict(day=day, start_time="10:00", dates=[yesterday.isoformat()]))
        service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule(), {
            self.day: [self.lesson], day: [dict(self.lesson, hour="10:00", source="lms")]})

    def test_stale_preview_rejected(self):
        preview = self.preview(dict(day=self.day, start_time="10:00"))
        store.save_schedule({self.day: [self.lesson]})
        with self.assertRaises(ValueError):
            service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule(), {self.day: [self.lesson]})

    def test_missing_or_invalid_response_is_not_applied(self):
        store.save_schedule({self.day: [self.lesson]})
        for slots in ([], [dict(day=self.day, start_time="10:00"), {}]):
            preview = self.preview(*slots)
            self.assertFalse(preview.changed)
            self.assertIn("Analiz", preview.summary)
            service.apply_schedule_preview(preview)
            self.assertEqual(store.load_schedule(), {self.day: [self.lesson]})

    def test_single_date_does_not_duplicate_weekly(self):
        date = self.next_week.isoformat()
        store.save_schedule({self.day: [self.lesson]})
        preview = self.preview(dict(day=self.day, start_time="09:00", dates=[date]))
        self.assertFalse(preview.changed)

    def test_mixed_history_keeps_a_recent_weekly_slot(self):
        recent = datetime.date.today() - datetime.timedelta(days=2)
        day = store.DAYS_CANONICAL[recent.weekday()]
        old = self.lesson
        store.save_schedule({day: [old]})
        preview = self.preview(
            dict(day=day, start_time="09:00", dates=[recent.isoformat()]),
            dict(day=self.day, start_time="11:00",
                 dates=[datetime.date.today().isoformat(), self.next_week.isoformat()]))
        self.assertEqual(preview.after.get(day), [old])

    def test_mixed_history_keeps_weekly_instead_of_a_single(self):
        date = self.next_week.isoformat()
        old = self.lesson
        store.save_schedule({self.day: [old]})
        preview = self.preview(
            dict(day=self.day, start_time="09:00", dates=[date]),
            dict(day=self.day, start_time="11:00", dates=[datetime.date.today().isoformat(), date]))
        self.assertEqual(preview.after[self.day][0], old)
        self.assertEqual([l["hour"] for l in store.lessons_for_date(preview.after, self.next_week)],
                         ["09:00", "11:00"])

    def test_new_course_does_not_duplicate_unlinked_manual_entry(self):
        manual = dict(hour="09:00", desc="Analiz")
        store.save_schedule({self.day: [manual]})
        preview = self.preview(dict(day=self.day, start_time="09:00"),
                               dict(day=self.day, start_time="10:00"))
        service.apply_schedule_preview(preview)
        self.assertEqual(store.load_schedule()[self.day], [
            manual, dict(self.lesson, hour="10:00", source="lms")])
