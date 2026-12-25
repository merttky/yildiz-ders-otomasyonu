import datetime as dt
import unittest
from unittest.mock import Mock, patch

import main
import ui_theme


class AppTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 25, 10, 10)
        self.lesson = dict(desc="Demo", program_no="1", hour="09:00", end_time="10:30")
        self.app = main.AutomationApp.__new__(main.AutomationApp)
        self.app.ui_call = Mock()
        self.app.session_manager = Mock()
        self.app.webhook_url = ""
        self.app._closing = False

    def test_manual_join_respects_end_and_dates(self):
        expired = dict(self.lesson, hour="10:00", end_time="10:10")
        early = dict(self.lesson, hour="10:25")
        one_off = dict(self.lesson, date="2027-01-01")
        schedule = {"Friday": [self.lesson, expired, early, one_off]}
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

    def test_hero_leads_to_the_next_useful_action(self):
        app = self.app
        app._saving = False
        app.scheduler = Mock(is_running=True)
        app.scheduler.get_next_lesson.return_value = dict(
            self.lesson, day_label="yarın", delta_seconds=90000, is_now=False)
        app.session_manager = None
        self.assertEqual(app._hero()[-1], app.open_account_window)
        app.session_manager = Mock(auth_failed=False, last_error="")
        eyebrow, title, detail, _, command = app._hero()
        self.assertEqual((title, detail, command), ("Demo", "Yarın 09:00–10:30", app.handle_manual_join))
        self.assertEqual(eyebrow, "1 gün 1 sa sonra derse otomatik girilecek")
        upcoming = app.scheduler.get_next_lesson.return_value
        for changes in (dict(launch="requested"), dict(launch="uncertain"), dict(launch="failed")):
            app.scheduler.get_next_lesson.return_value = dict(upcoming, is_now=True, **changes)
            self.assertNotIn("otomatik", app._hero()[0])
        app.scheduler.get_next_lesson.return_value = dict(upcoming, is_now=True)
        self.assertIn("otomatik girilecek", app._hero()[0])
        app.scheduler.is_running = False
        self.assertNotIn("girilecek", app._hero()[0])
        app.scheduler.get_next_lesson.return_value = None
        self.assertEqual(app._hero()[-1], app.open_course_selector)
        app.session_manager.auth_failed = True
        self.assertEqual(app._hero()[-1], app.open_account_window)
        self.assertEqual(app._automation_state()[0], "Otomasyon duraklatıldı")

    @patch("main.load_schedule", return_value={})
    @patch("main.manual_candidates")
    def test_overlapping_lessons_ask_which_one(self, candidates, load):
        self.app._saving = False
        self.app._choose_lesson = Mock()
        self.app._open_lesson = Mock()
        pairs = [(self.now, self.lesson), (self.now, dict(self.lesson, desc="B"))]
        candidates.return_value = pairs
        self.app.handle_manual_join()
        self.app._choose_lesson.assert_called_once_with(pairs)
        self.app._open_lesson.assert_not_called()
        candidates.return_value = pairs[:1]
        self.app.handle_manual_join()
        self.app._open_lesson.assert_called_once_with(*pairs[0])

    def test_dialog_buttons_stay_on_small_screens(self):
        self.assertEqual(ui_theme.keep_inside(256, 600, 768, 90), 78)
        self.assertEqual(ui_theme.keep_inside(100, 300, 1080, 90), 100)
        self.assertEqual(ui_theme.keep_inside(100, 900, 768, 90), 0)

    def test_touchpad_distance_keeps_its_sign(self):
        for x, y in ((0, 5), (3, -7), (-2, 12), (-1, -1)):
            self.assertEqual(ui_theme.touchpad_dy(((x & 0xFFFF) << 16) | (y & 0xFFFF)), y)

    @patch("main.apply_schedule_preview")
    def test_stale_preview_never_reports_success(self, apply):
        apply.side_effect = ValueError("Program değişti.")
        self.app.refresh_lesson_list = Mock()
        self.app.show_error = Mock()
        self.app.show_info = Mock()
        self.app._apply_preview(Mock())
        self.app.show_error.assert_called_once()
        self.app.show_info.assert_not_called()
