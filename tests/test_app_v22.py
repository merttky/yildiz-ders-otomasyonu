import datetime as dt
import unittest
from unittest.mock import Mock, patch

import main


class AppTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 25, 10, 10)
        self.lesson = dict(desc="Demo", program_no="1", hour="09:00", end_time="10:30")
        self.app = main.AutomationApp.__new__(main.AutomationApp)
        self.app.ui_call = Mock()
        self.app.session_manager = Mock()
        self.app.webhook_url = ""
        self.app._closing = False

    def test_manual_join_respects_end_and_exceptions(self):
        expired = dict(self.lesson, hour="10:00", end_time="10:10")
        early = dict(self.lesson, hour="10:25")
        skipped = dict(self.lesson, skip_dates=["2026-12-25"])
        one_off = dict(self.lesson, date="2027-01-01")
        schedule = {"Friday": [self.lesson, expired, early, skipped, one_off]}
        self.assertEqual([entry for _, entry in main.manual_candidates(schedule, self.now)],
                         [self.lesson, early])

    def test_manual_matches_the_right_day_at_midnight(self):
        now = self.now.replace(hour=23, minute=55)
        lesson = dict(self.lesson, date="2026-12-26", hour="00:02", end_time="01:00")
        [(start, entry)] = main.manual_candidates({"Saturday": [lesson]}, now)
        self.assertEqual(start, dt.datetime(2026, 12, 26, 0, 2))
        self.assertEqual(lesson, entry)

    def test_launch_uses_occurrence_date_for_lms_lookup(self):
        self.app.session_manager.get_zoom_link_safe.return_value = None
        lesson = dict(self.lesson, date="2026-12-26", hour="00:02")
        self.app._scheduler_join_callback(lesson)
        call = self.app.session_manager.get_zoom_link_safe.call_args
        self.assertEqual(call.kwargs["target_time"], dt.datetime(2026, 12, 26, 0, 2))

    def test_skip_target_includes_active_or_already_skipped_occurrence(self):
        self.assertEqual(main.next_occurrence("Friday", self.lesson, self.now), self.now.date())
        self.assertEqual(main.next_occurrence("Friday", self.lesson, self.now.replace(hour=11)),
                         dt.date(2027, 1, 1))

    @patch("main.toggle_skip")
    def test_stale_skip_button_cannot_skip_next_week(self, toggle):
        selected = ("Friday", 0, self.lesson)
        self.app._selection = Mock(return_value=selected)
        self.app._skip_target = (selected, self.now.date())
        self.app.refresh_lesson_list = Mock()
        self.app.show_warning = Mock()
        with patch("main.next_occurrence", return_value=dt.date(2027, 1, 1)):
            self.app.skip_selected()
        toggle.assert_not_called()
        self.app.refresh_lesson_list.assert_called_once()
        self.app.show_warning.assert_called_once()

    @patch("main.check_readiness")
    @patch("main.send_notification")
    def test_preflight_alert_does_not_launch(self, notify, check):
        check.return_value = (False, "LMS erişilemiyor.")
        self.app._preflight(self.lesson)
        notify.assert_called_once()
        self.app.ui_call.assert_called_once()
        self.app.session_manager.get_zoom_link_safe.assert_not_called()
        check.return_value = (True, "Hazır")
        self.app._preflight(self.lesson)
        notify.assert_called_once()

    @patch("main.send_notification")
    def test_conflict_alert_identifies_both_courses(self, notify):
        self.app._conflict(self.lesson, dict(self.lesson, desc="Öncelikli"))
        self.assertIn("Öncelikli", str(notify.call_args))
        self.assertIn("Demo", str(notify.call_args))
        self.app.ui_call.assert_called_once()

    @patch("main.apply_schedule_preview")
    def test_stale_preview_never_reports_success(self, apply):
        apply.side_effect = ValueError("Program değişti.")
        self.app.refresh_lesson_list = Mock()
        self.app.show_error = Mock()
        self.app.show_info = Mock()
        self.app._apply_preview(Mock())
        self.app.show_error.assert_called_once()
        self.app.show_info.assert_not_called()
