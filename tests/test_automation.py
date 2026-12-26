import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
import schedule_store
from automation_service import import_schedules, launch_lesson
from scheduler import LessonScheduler
from zoom_launcher import LaunchResult


class TestAutomation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'schedule.json'
        self.session = Mock(last_error="", auth_failed=False)
        self.lesson = dict(desc="Test", hour="09:00", program_no="1")
        self.course = dict(name="Test", no="1")
        self.now = datetime.datetime(2026, 12, 25, 9, 5)
        redirect = patch.object(schedule_store, 'SCHEDULE_FILE', self.path)
        redirect.start()
        self.addCleanup(redirect.stop)

    def test_missing_schedule_does_not_fabricate_or_overwrite(self):
        self.session.get_course_schedule_safe.return_value = []
        self.session.last_error = "NETWORK"
        result = import_schedules(self.session, [self.course])
        self.assertFalse(self.path.exists())
        self.assertIn("Test", result)
        self.assertIn("bağlantı", result.lower())

    def test_partial_import_preserves_existing_entries(self):
        schedule_store.save_schedule({"Friday": [self.lesson]})
        self.session.get_course_schedule_safe.side_effect = [
            [], [dict(day="Monday", start_time="10:00")] * 2]
        result = import_schedules(self.session, [self.course, dict(name="Lab", no="2")])
        self.assertIn("Test", result)
        self.assertEqual(schedule_store.load_schedule(), {
            "Friday": [self.lesson], "Monday": [dict(desc="Lab", hour="10:00", program_no="2")]})

    def test_broken_file_not_overwritten_on_add(self):
        self.path.write_text("{")
        self.session.get_course_schedule_safe.return_value = [dict(day="Monday", start_time="10:00")]
        with self.assertRaises(ValueError):
            import_schedules(self.session, [self.course])
        self.assertEqual(self.path.read_text(), "{")

    @patch("automation_service.open_zoom_link")
    def test_flow_sends_planned_time_and_preserves_outcomes(self, launch):
        self.session.get_zoom_link_safe.return_value = "mock"
        for outcome, success in [(LaunchResult.REQUESTED, True), (LaunchResult.BROWSER, True),
                                 (LaunchResult.FAILED, False), (LaunchResult.UNKNOWN, False),
                                 (LaunchResult.INVALID, False)]:
            launch.return_value = outcome
            result = launch_lesson(self.session, self.lesson, self.now)
            self.assertEqual(result.success, success)
            self.assertNotIn("katılım başarılı", result.message.lower())
        self.assertEqual(self.session.get_zoom_link_safe.call_args.kwargs['target_time'],
                         self.now.replace(minute=0))

    @patch("automation_service.open_zoom_link")
    def test_offline_to_success_with_saved_session_and_no_ui_reads(self, launch):
        app = main.AutomationApp.__new__(main.AutomationApp)
        app._saving = False
        app.session_manager = self.session
        app.webhook_url = ""
        app.ui_call = Mock()
        schedule_store.save_schedule({"Friday": [self.lesson]})
        engine = LessonScheduler(app._scheduler_join_callback, retry_interval_sec=0,
                                 history_file=self.path.with_name("history"), auth_blocked=app._auth_blocked)
        self.session.get_zoom_link_safe.return_value = None
        self.session.last_error = "NETWORK"
        self.assertFalse(engine.check_and_trigger(self.now))
        launch.assert_not_called()
        self.session.get_zoom_link_safe.return_value = "mock"
        self.session.last_error = ""
        launch.return_value = LaunchResult.REQUESTED
        self.assertEqual(engine.check_and_trigger(self.now), [self.lesson])
        self.assertFalse(engine.check_and_trigger(self.now))
        launch.assert_called_once()

    def account_app(self, manager, code):
        app = main.AutomationApp.__new__(main.AutomationApp)
        app.session_manager = self.session
        app.username_entry = Mock(**{"get.return_value": "user"})
        app.password_entry = Mock(**{"get.return_value": "secret"})
        for name in ("show_info", "show_warning", "show_error", "_update_status", "open_course_selector"):
            setattr(app, name, Mock())
        app._saving = False
        app.ui_call = lambda func, *args: func(*args)
        manager.return_value.ensure_logged_in.return_value = not code
        manager.return_value.last_error = code
        with patch("main.threading.Thread", side_effect=lambda target, daemon: Mock(start=target)):
            app.save_user_credentials()
        self.assertFalse(app._saving)
        manager.assert_called_once_with("user", "secret", use_cache=False)
        return app

    @patch("main.save_credentials", return_value=False)
    @patch("main.YTUSessionManager")
    def test_vault_failure_is_announced_and_session_is_available(self, manager, save):
        app = self.account_app(manager, "")
        app.show_info.assert_not_called()
        app.show_warning.assert_called_once()
        self.assertIs(app.session_manager, manager.return_value)

    @patch("main.save_credentials", return_value=True)
    @patch("main.YTUSessionManager")
    def test_rejected_login_keeps_the_working_account(self, manager, save):
        app = self.account_app(manager, "AUTH_FAILED")
        save.assert_not_called()
        app.show_error.assert_called_once()
        self.assertIs(app.session_manager, self.session)

    @patch("main.messagebox.askyesno")
    @patch("main.save_credentials", return_value=True)
    @patch("main.YTUSessionManager")
    def test_unconfirmed_login_is_saved_only_on_request(self, manager, save, ask):
        ask.return_value = False
        self.assertIs(self.account_app(manager, "LOGIN_UNCERTAIN").session_manager, self.session)
        save.assert_not_called()
        manager.reset_mock()
        ask.return_value = True
        self.assertIs(self.account_app(manager, "LOGIN_UNCERTAIN").session_manager, manager.return_value)

    @patch("main.save_credentials", return_value=True)
    @patch("main.YTUSessionManager")
    def test_first_login_continues_with_courses_but_offline_is_only_saved(self, manager, save):
        self.account_app(manager, "").open_course_selector.assert_called_once()
        manager.reset_mock()
        app = self.account_app(manager, "NETWORK")
        app.open_course_selector.assert_not_called()
        app.show_warning.assert_called_once()
        self.assertIs(app.session_manager, manager.return_value)

    @patch("main.notify_launch_requested", side_effect=RuntimeError("queue stopped"))
    @patch("automation_service.open_zoom_link", return_value=LaunchResult.REQUESTED)
    def test_notification_failure_cannot_trigger_duplicate(self, launch, notify):
        app = main.AutomationApp.__new__(main.AutomationApp)
        app._saving = False
        app.session_manager = self.session
        app.webhook_url = "mock"
        app.ui_call = Mock()
        schedule_store.save_schedule({"Friday": [self.lesson]})
        engine = LessonScheduler(app._scheduler_join_callback, retry_interval_sec=0,
                                 history_file=self.path.with_name("history"))
        for _ in range(2):
            engine.check_and_trigger(self.now)
        launch.assert_called_once()
        self.assertTrue(engine.joined_keys)

    def test_real_components_recover_from_offline_without_live_io(self):
        """Exercise scheduler → manager → parser → launcher with only external I/O mocked."""
        import requests
        from ytu_client import YTUSessionManager

        session = YTUSessionManager("demo", "test")
        client = session.client
        client.load_session = Mock(return_value=False)
        client._save_session = Mock()
        client.session.get = Mock(return_value=Mock(status_code=200, text="cockpit", headers={}))
        card = """<div class="card"><a onclick="ViewLessonProgramAsStudent.start(1)">Test</a></div>"""
        slot = """<a onclick="attendLessonProgram(7, 1, '25.12.2026 09:00', '25.12.2026 10:00')"></a>"""

        def response(data):
            reply = Mock(status_code=200, headers={"Content-Type": "application/json"},
                         url="", text="", history=[])
            reply.json.return_value = data
            return reply

        client.session.post = Mock(side_effect=[
            requests.ConnectionError(), requests.ConnectionError(), requests.ConnectionError(),
            response({"Success": True}), response({"Html": card}), response({"Html": slot}),
            response({"IsSuccess": True, "ScriptBag": {"JoinUrl": "https://zoom.us/j/123456789"}}),
        ])
        schedule_store.save_schedule({"Friday": [self.lesson]})
        engine = LessonScheduler(lambda lesson: launch_lesson(session, lesson, self.now),
                                 auth_blocked=lambda: session.auth_failed,
                                 history_file=self.path.with_name("history"))
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock, \
                patch("time.monotonic") as timer, \
                patch("zoom_launcher.open_with_protocol", return_value=LaunchResult.REQUESTED) as launch, \
                patch("zoom_launcher.webbrowser.open") as browser:
            clock.now.return_value = self.now
            for cycle in range(5):
                timer.return_value = cycle * 40
                engine.check_and_trigger(self.now + datetime.timedelta(seconds=cycle * 40))
                self.assertFalse(session.auth_failed)
            launch.assert_called_once_with("zoommtg://zoom.us/join?confno=123456789")
            browser.assert_not_called()
            self.assertEqual(len(engine.joined_keys), 1)
