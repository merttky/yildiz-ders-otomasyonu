import datetime
import unittest
from unittest.mock import MagicMock, patch
import requests

from ytu_client import (
    YTUClient, YTUSessionManager,
    YTUSessionExpiredException,
    is_attendance_time_active,
    parse_ytu_datetime,
)


class TestYTUClient(unittest.TestCase):
    def setUp(self):
        self.client = YTUClient()

    def test_verify_login_false_positive_prevention(self):
        """Ensure login verification relies on ground-truth Cockpit access without fake cookie whitelists."""
        # Scenario E: 200 OK with explicit failure JSON -> False immediately
        mock_resp_fail = MagicMock()
        mock_resp_fail.status_code = 200
        mock_resp_fail.url = "https://online.yildiz.edu.tr/Account/Login"
        mock_resp_fail.history = []
        mock_resp_fail.json.return_value = {"Success": False, "Message": "Hatalı şifre"}
        self.assertFalse(self.client._verify_login(mock_resp_fail))

        # Scenario D: Empty cookies, no JSON flag, Cockpit redirects to Login (302) -> False
        mock_resp_no_json = MagicMock()
        mock_resp_no_json.status_code = 200
        mock_resp_no_json.url = "https://online.yildiz.edu.tr/Account/Login"
        mock_resp_no_json.history = []
        mock_resp_no_json.text = ""
        mock_resp_no_json.json.side_effect = ValueError("No JSON")
        self.client.session.cookies.clear()
        self.client._validate_session = MagicMock(return_value=False)
        self.assertFalse(self.client._verify_login(mock_resp_no_json))

        # Scenario C: Fake cookie, Cockpit probe redirects to Login -> False
        self.client.session.cookies.set("FakeAuth", "invalid_value")
        self.client._validate_session = MagicMock(return_value=False)
        self.assertFalse(self.client._verify_login(mock_resp_no_json))

        # Scenario A: Real PHI LMS cookie (philms), NO JSON flag, Cockpit access verified -> True!
        self.client.session.cookies.clear()
        self.client.session.cookies.set("philms", "real_phi_session_token")
        self.client._validate_session = MagicMock(return_value=True)
        self.assertTrue(self.client._verify_login(mock_resp_no_json))

        # Scenario B: JSON Success: True, Cockpit access verified -> True
        mock_resp_success = MagicMock()
        mock_resp_success.status_code = 200
        mock_resp_success.url = "https://online.yildiz.edu.tr/Account/Login"
        mock_resp_success.history = []
        mock_resp_success.json.return_value = {"Success": True}
        self.client._validate_session = MagicMock(return_value=True)
        self.assertTrue(self.client._verify_login(mock_resp_success))

    def test_session_expired_detection(self):
        """K7 Fix: Detect session drops."""
        # HTTP 401
        resp_401 = MagicMock()
        resp_401.status_code = 401
        with self.assertRaises(YTUSessionExpiredException):
            self.client._check_and_raise_if_session_expired(resp_401)

        # Redirect to Account/Login
        resp_302 = MagicMock()
        resp_302.status_code = 302
        resp_302.headers = {"Location": "https://online.yildiz.edu.tr/Account/Login"}
        with self.assertRaises(YTUSessionExpiredException):
            self.client._check_and_raise_if_session_expired(resp_302)

        # JSON indicating session expired
        resp_json = MagicMock()
        resp_json.status_code = 200
        resp_json.headers = {"Content-Type": "application/json"}
        resp_json.json.return_value = {"Message": "Oturum süreniz doldu, lütfen tekrar giriş yapın."}
        with self.assertRaises(YTUSessionExpiredException):
            self.client._check_and_raise_if_session_expired(resp_json)

    def test_attendance_time_active_window(self):
        start = "23.03.2026 13:00:00"
        end = "23.03.2026 14:50:00"

        # 12:44 (16 min before) -> False
        self.assertFalse(is_attendance_time_active(start, end, datetime.datetime(2026, 3, 23, 12, 44)))
        # 12:50 (10 min before) -> True
        self.assertTrue(is_attendance_time_active(start, end, datetime.datetime(2026, 3, 23, 12, 50)))
        # 13:30 (during class) -> True
        self.assertTrue(is_attendance_time_active(start, end, datetime.datetime(2026, 3, 23, 13, 30)))
        # 15:00 (10 min after end) -> True (within 15 min buffer)
        self.assertTrue(is_attendance_time_active(start, end, datetime.datetime(2026, 3, 23, 15, 0)))
        # 15:15 (25 min after end) -> False
        self.assertFalse(is_attendance_time_active(start, end, datetime.datetime(2026, 3, 23, 15, 15)))

    def test_parse_course_cards(self):
        sample_html = """
        <div class="card">
            <a onclick="ViewLessonProgramAsStudent.start(130766)">Matematik 1</a>
            <p class="font-weight-bold">Matematik 1</p>
            <small>MAT1071</small>
            <p class="text-muted">Prof. Dr. Ahmet Yılmaz</p>
        </div>
        <div class="card">
            <a onclick="ViewLessonProgramAsStudent.start(126092)">İş Sağlığı</a>
            <p class="font-weight-bold">İş Sağlığı ve Güvenliği 1</p>
            <small>ISG1001</small>
        </div>
        """
        cards = self.client._parse_course_cards(sample_html)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["no"], "130766")
        self.assertEqual(cards[0]["name"], "Matematik 1")
        self.assertEqual(cards[0]["code"], "MAT1071")
        self.assertEqual(cards[0]["instructor"], "Prof. Dr. Ahmet Yılmaz")
        self.assertEqual(cards[1]["no"], "126092")

    def test_find_attend_button(self):
        sample_html = """
        <a onclick="LMS.EDU.LessonProgram.ViewLessonProgramAsStudent.attendLessonProgram(124238, 118911, '23.03.2026 13:00:00', '23.03.2026 14:50:00')">Derse Katıl</a>
        """
        now = datetime.datetime(2026, 3, 23, 13, 15)
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = now
            btn = self.client._find_attend_button_in_html(sample_html, target_time=now)
        self.assertIsNotNone(btn)
        self.assertEqual(btn["LessonProgramDetailNo"], "124238")
        self.assertEqual(btn["LessonProgramNo"], "118911")
        self.assertEqual(btn["StartTime"], "23.03.2026 13:00:00")
        self.assertEqual(btn["EndTime"], "23.03.2026 14:50:00")

    def test_tls_verification_enabled(self):
        """Ensure session has verify=True and standard HTTPAdapter (no disabled verification)."""
        self.assertTrue(self.client.session.verify)
        adapter = self.client.session.get_adapter("https://online.yildiz.edu.tr")
        self.assertIsInstance(adapter, requests.adapters.HTTPAdapter)


class TestManager(unittest.TestCase):
    def setUp(self):
        self.manager = YTUSessionManager("user", "password")
        self.client = self.manager.client
        self.client.load_session = MagicMock(return_value=False)
        self.client._save_session = MagicMock()
        self.client.session.get = MagicMock(return_value=MagicMock(status_code=200, text="cockpit"))
        self.client.session.post = MagicMock()
        for name in ("SESSION_FILE", "LEGACY_SESSION_FILE", "logger", "time.sleep"):
            mock = patch("ytu_client." + name)
            mock.start()
            self.addCleanup(mock.stop)

    def login_response(self, data):
        response = MagicMock(status_code=200, history=[], url="", text="")
        response.json.return_value = data
        self.client.session.post.return_value = response

    def test_rejection_once_and_changed_password_bypasses_cache(self):
        self.login_response({"Success": False, "Message": "Hatalı şifre"})
        self.assertFalse(self.manager.ensure_logged_in())
        self.assertFalse(self.manager.ensure_logged_in())
        self.client.session.post.assert_called_once()
        self.assertTrue(self.manager.auth_failed)
        self.assertEqual(self.manager.last_error, "AUTH_FAILED")
        self.client.csrf_token = "old"
        self.client.session.cookies.set("session", "old")
        self.manager.update_credentials("user", "new")
        self.assertFalse(self.client.session.cookies)
        self.assertIsNone(self.client.csrf_token)
        self.client.load_session.reset_mock()
        self.login_response({"Success": True})
        self.assertTrue(self.manager.ensure_logged_in())
        self.client.load_session.assert_not_called()
        self.assertEqual(self.manager.last_error, "")

    @patch("ytu_client.time.monotonic")
    def test_transient_failure_backoff_and_recovery(self, clock):
        clock.return_value = 0
        post = self.client.session.post
        post.side_effect = requests.Timeout("private")
        self.assertFalse(self.manager.ensure_logged_in())
        self.assertFalse(self.manager.auth_failed)
        self.assertEqual(self.manager.last_error, "NETWORK")
        post.side_effect = None
        self.login_response({"Success": False, "Message": "Bakım"})
        for instant, attempts in [(1, 1), (2, 2), (5, 2)]:
            clock.return_value = instant
            self.assertFalse(self.manager.ensure_logged_in())
            self.assertEqual(post.call_count, attempts)
            self.assertFalse(self.manager.auth_failed)
        clock.return_value = 6
        self.login_response({"Success": True})
        self.assertTrue(self.manager.ensure_logged_in())
        self.assertEqual(self.manager.last_error, "")

    @patch("ytu_client.time.monotonic")
    def test_unknown_login_rejection_has_hard_limit(self, clock):
        self.login_response({"Success": False})
        for attempt in range(8):
            clock.return_value = attempt * 600
            self.assertFalse(self.manager.ensure_logged_in())
        self.assertEqual(self.client.session.post.call_count, 3)
        self.assertFalse(self.manager.auth_failed)
        self.assertEqual(self.manager.last_error, "LOGIN_UNCONFIRMED")
        self.manager.reset_auth_lockout()
        self.login_response({"Success": True})
        self.assertTrue(self.manager.ensure_logged_in())

    @patch("ytu_client.time.monotonic")
    def test_http_outage_never_counts_as_rejected_password(self, clock):
        self.client.session.post.side_effect = requests.HTTPError(response=MagicMock(status_code=503))
        for attempt in range(5):
            clock.return_value = attempt * 600
            self.assertFalse(self.manager.ensure_logged_in())
        self.assertFalse(self.manager.auth_failed)
        self.client.session.post.side_effect = None
        self.login_response({"Success": True})
        clock.return_value += 600
        self.assertTrue(self.manager.ensure_logged_in())

    def test_adjacent_lesson_in_grace_period_does_not_replace_planned_slot(self):
        target = datetime.datetime(2026, 3, 23, 13)
        button = """<a onclick="attendLessonProgram(1, 1, '23.03.2026 12:00', '23.03.2026 12:55')"></a>"""
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = target
            self.assertIsNone(self.client._find_attend_button_in_html(button, target))

    def test_expired_cockpit_403_refreshes_once(self):
        self.client.logged_in = True
        self.client.session.get.side_effect = [MagicMock(status_code=403), MagicMock(status_code=200, text="ok")]
        self.login_response({"Success": True})
        self.assertTrue(self.manager.ensure_logged_in())
        self.client.session.post.assert_called_once()

    @patch("ytu_client.time.monotonic")
    def test_login_client_errors_are_bounded(self, clock):
        for kind in ("403", "429", "post_login_403", "post_login_429"):
            with self.subTest(kind=kind):
                self.manager.reset_auth_lockout()
                self.client.session.post.reset_mock()
                self.login_response({"Success": True})
                if kind.startswith("post_login"):
                    self.client.session.get.return_value.status_code = int(kind[-3:])
                else:
                    self.client.session.post.return_value.status_code = int(kind)
                for index in range(6):
                    clock.return_value = 600 * index
                    self.assertFalse(self.manager.ensure_logged_in())
                self.assertEqual(self.client.session.post.call_count, 3)
                self.assertEqual(self.manager.last_error, "LOGIN_UNCONFIRMED")

    def test_capitalized_english_rejection_stops_immediately(self):
        for message in ("Invalid credentials", "Incorrect password", "Invalid username or password"):
            self.manager.reset_auth_lockout()
            self.login_response({"Success": False, "Message": message})
            self.assertFalse(self.manager.ensure_logged_in())
            self.assertTrue(self.manager.auth_failed)

    def test_refresh_failure_and_repeated_expiry_are_bounded(self):
        for failure in (requests.Timeout(), True):
            with self.subTest(failure=failure):
                self.manager.reset_auth_lockout()
                self.client.logged_in = True
                self.client._validate_session = MagicMock(return_value=True)
                self.client.get_all_courses = MagicMock(side_effect=YTUSessionExpiredException())
                self.client.login = MagicMock(side_effect=[failure])
                self.assertEqual(self.manager.get_courses_safe(), [])
                self.assertEqual(self.manager.get_courses_safe(), [])
                self.client.login.assert_called_once()
                self.assertFalse(self.manager.auth_failed)
                self.assertIn(self.manager.last_error, ("NETWORK", "SERVER"))

    def test_course_identity_and_not_ready(self):
        self.client.logged_in = True
        self.client._validate_session = MagicMock(return_value=True)
        self.client._extract_csrf_token = MagicMock()
        self.client._get_course_tab = MagicMock(return_value="cards")
        cards = [{"name": "İŞ I", "no": "1"}]
        self.client._parse_course_cards = MagicMock(return_value=cards)
        self.client._get_active_attendance = MagicMock(return_value=None)
        for name, no in [("Kimya", "2"), ("Kimya", None), ("", None)]:
            self.assertIsNone(self.manager.get_zoom_link_safe(name, no))
            self.client._get_active_attendance.assert_not_called()
            self.assertEqual(self.manager.last_error, "COURSE_NOT_FOUND")
        self.assertIsNone(self.manager.get_zoom_link_safe("iş ı"))
        self.client._get_active_attendance.assert_called_once()
        self.assertEqual(self.manager.last_error, "")
        cards.append({"name": "İŞ I", "no": "2"})
        self.assertIsNone(self.manager.get_zoom_link_safe("iş ı"))
        self.assertEqual([call.args[0] for call in self.client._get_active_attendance.call_args_list],
                         ["1", "1", "2"])
        self.assertEqual(self.manager.last_error, "")

    def test_active_nearest_button_only(self):
        def button(detail, start, end="14:00"):
            return f"""<a onclick="attendLessonProgram({detail}, 1, '23.03.2026 {start}', '23.03.2026 {end}')"></a>"""
        target = datetime.datetime(2026, 3, 23, 13)
        find = self.client._find_attend_button_in_html
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = target + datetime.timedelta(minutes=30)
            for html in (button(1, "12:00", "13:00"), button(1, "bad"), button(1, "13:00", "bad")):
                self.assertIsNone(find(html, target))
            self.assertEqual(find(button(1, "13:15") + button(2, "13:00"), target)["LessonProgramDetailNo"], "2")
            self.assertEqual(find(button(1, "13:00") + button(2, "13:00"), target)["LessonProgramDetailNo"], "1")

    def test_refresh_explicit_rejection_stops_all_wrappers(self):
        self.client.logged_in = True
        self.client._validate_session = MagicMock(return_value=True)
        self.client.get_all_courses = MagicMock(side_effect=YTUSessionExpiredException())
        self.login_response({"IsSuccess": False, "Message": "Kullanıcı adı veya şifreniz hatalı."})
        self.assertEqual(self.manager.get_courses_safe(), [])
        self.assertTrue(self.manager.auth_failed)
        self.assertIsNone(self.manager.get_zoom_link_safe("Test"))
        self.assertEqual(self.manager.get_course_schedule_safe("1"), [])
        self.client.session.post.assert_called_once()

    def test_cockpit_timeout_does_not_trigger_login(self):
        self.client.logged_in = True
        self.client.session.get.side_effect = requests.Timeout()
        self.assertFalse(self.manager.ensure_logged_in())
        self.assertEqual(self.manager.last_error, "NETWORK")
        self.assertFalse(self.manager.auth_failed)
        self.client.session.post.assert_not_called()

    @patch("ytu_client.time.monotonic")
    def test_repeated_api_denial_does_not_resubmit_valid_login(self, clock):
        self.client.logged_in = True
        self.client._validate_session = MagicMock(return_value=True)
        self.client.get_all_courses = MagicMock(side_effect=YTUSessionExpiredException())
        self.login_response({"Success": True})
        for index in range(6):
            clock.return_value = index * 600
            self.assertEqual(self.manager.get_courses_safe(), [])
        self.client.session.post.assert_called_once()
        self.assertFalse(self.manager.auth_failed)
        self.client.get_all_courses.side_effect = None
        self.client.get_all_courses.return_value = [{"name": "Demo"}]
        clock.return_value += 600
        self.assertEqual(self.manager.get_courses_safe(), [{"name": "Demo"}])

    def test_login_form_in_ajax_response_is_expiry(self):
        response = MagicMock(status_code=200, headers={"Content-Type": "text/html"},
                             text="<form id='loginForm'><input name='Password'></form>")
        with self.assertRaises(YTUSessionExpiredException):
            self.client._check_and_raise_if_session_expired(response)

    def test_http_flow_preserves_payload_and_filters_other_program(self):
        self.client.logged_in = True
        self.client._validate_session = MagicMock(return_value=True)
        self.client.session.get.return_value.text = '<input name="__RequestVerificationToken" value="token">'
        cards = """<div class="card"><a onclick="ViewLessonProgramAsStudent.start(1)">Test</a></div>"""
        buttons = """<a onclick="attendLessonProgram(7, 2, '23.03.2026 13:00', '23.03.2026 14:00')"></a>
                     <a onclick="attendLessonProgram(8, 1, '23.03.2026 13:00', '23.03.2026 14:00')"></a>"""
        responses = []
        for data in ({"IsSuccess": True, "Html": cards}, {"Html": buttons},
                     {"IsSuccess": True, "ScriptBag": {"JoinUrl": "meeting"}}):
            response = MagicMock(status_code=200, headers={"Content-Type": "application/json"})
            response.json.return_value = data
            responses.append(response)
        self.client.session.post.side_effect = responses
        now = datetime.datetime(2026, 3, 23, 13, 10)
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = now
            self.assertEqual(self.manager.get_zoom_link_safe("Test", "1", now), "meeting")
        payload = self.client.session.post.call_args.kwargs
        self.assertEqual(payload["data"]["LessonProgramDetailNo"], "8")
        self.assertEqual(payload["headers"]["__RequestVerificationToken"], "token")
        self.assertFalse(payload["allow_redirects"])
        self.assertEqual(self.manager.last_error, "")

    def test_schedule_error_codes(self):
        self.client.logged_in = True
        self.client._validate_session = MagicMock(return_value=True)
        self.login_response({})
        self.assertEqual(self.manager.get_course_schedule_safe("1"), [])
        self.assertEqual(self.manager.last_error, "PARSE_ERROR")
        self.client.session.post.side_effect = requests.HTTPError(response=MagicMock(status_code=503))
        self.assertEqual(self.manager.get_course_schedule_safe("1"), [])
        self.assertEqual(self.manager.last_error, "SERVER")


class TestCachedSession(unittest.TestCase):
    def test_cached_session_scoping_expiry_and_outage_recovery(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory, \
                patch("ytu_client.SESSION_FILE", Path(directory) / "session") as path, \
                patch("ytu_client.LEGACY_SESSION_FILE", Path(directory) / "old"), \
                patch("ytu_client.time.time", return_value=10000), \
                patch("ytu_client.time.monotonic") as clock:
            manager = YTUSessionManager("demo", "test")
            client = manager.client
            client.session.get = MagicMock(side_effect=[requests.Timeout(), MagicMock(status_code=200, text="ok")])
            client.session.post = MagicMock()
            for user, timestamp in [("other", 9999), ("demo", 1000), ("demo", 9999)]:
                path.write_text(json.dumps(dict(username=user, timestamp=timestamp, cookies={"demo": "mock"})))
                if user != "demo" or timestamp == 1000:
                    self.assertFalse(client.load_session())
                    client.session.get.assert_not_called()
            clock.return_value = 1
            self.assertFalse(manager.ensure_logged_in())
            self.assertEqual(manager.last_error, "NETWORK")
            clock.return_value = 10
            self.assertTrue(manager.ensure_logged_in())
            self.assertEqual(client.session.cookies.get("demo"), "mock")
            client.session.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
