import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from readiness import _zoom_installed, check_readiness, run_rehearsal


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock(last_error="")
        self.session.get_courses_safe.return_value = [{"no": 42, "name": "IŞIK  BİLİMİ"}]
        probe = patch("readiness._zoom_installed", return_value=True)
        self.zoom = probe.start()
        self.addCleanup(probe.stop)

    def test_number_takes_priority_and_never_joins(self):
        lesson = {"program_no": "42", "desc": "Özel"}
        ok, message = check_readiness(self.session, lesson)
        self.assertTrue(ok)
        self.assertNotIn("Özel", message)
        self.session.get_courses_safe.assert_called_once_with()
        self.session.get_zoom_link_safe.assert_not_called()
        lesson.update(program_no="43", desc="ışık bilimi")
        self.assertFalse(check_readiness(self.session, lesson)[0])

    def test_exact_unique_turkish_name(self):
        lesson = {"desc": "ışık bilimi"}
        self.assertTrue(check_readiness(self.session, lesson)[0])
        self.assertFalse(check_readiness(self.session, {"desc": "ışık"})[0])
        self.session.get_courses_safe.return_value.append({"no": "43", "name": "ışık bilimi"})
        self.assertFalse(check_readiness(self.session, lesson)[0])

    def test_missing_credentials_and_lms_failures(self):
        self.assertFalse(check_readiness(None, {})[0])
        self.session.get_courses_safe.return_value = []
        for code, hint in [("NETWORK", "Ağ"), ("AUTH_FAILED", "Giriş"), ("özel", "LMS")]:
            self.session.last_error = code
            ok, message = check_readiness(self.session, {})
            self.assertFalse(ok)
            self.assertIn(hint, message)
            self.assertNotIn("özel", message)

    def test_missing_or_unknown_zoom(self):
        for value, hint in [(None, "doğrulanamadı"), (False, "bulunamadı")]:
            self.zoom.return_value = value
            ok, message = check_readiness(self.session, {"program_no": "42"})
            self.assertFalse(ok)
            self.assertIn(hint, message)


class ZoomProbeTests(unittest.TestCase):
    @patch("readiness.Path.is_file", autospec=True)
    def test_standard_locations(self, exists):
        for platform, filename in [("darwin", "zoom.us"), ("win32", "Zoom.exe")]:
            with patch("readiness.sys.platform", platform), patch.dict(
                "os.environ", {"APPDATA": "/fake"}, clear=True
            ), patch("readiness.Path.home", return_value=Path("/fake")):
                exists.side_effect = lambda path: path.name == filename
                self.assertTrue(_zoom_installed())
                exists.side_effect = lambda path: False
                self.assertFalse(_zoom_installed())

    @patch("readiness.sys.platform", "linux")
    def test_unsupported_platform(self):
        self.assertIsNone(_zoom_installed())


class RehearsalTests(unittest.TestCase):
    @patch("automation_service.open_zoom_link")
    @patch("requests.Session.request")
    def test_isolated_rehearsal(self, request, launch):
        for _ in range(2):
            ok, message = run_rehearsal()
            self.assertTrue(ok, message)
        request.assert_not_called()
        launch.assert_not_called()

    @patch("readiness.convert_to_zoom_protocol", return_value=None)
    def test_catches_failed_conversion(self, convert):
        self.assertFalse(run_rehearsal()[0])
        convert.assert_called()

    @patch("readiness.LessonScheduler._save_history")
    def test_catches_missing_duplicate_protection_after_restart(self, save):
        self.assertFalse(run_rehearsal()[0])
        self.assertTrue(save.called)

    @patch("readiness.TemporaryDirectory", side_effect=OSError("özel"))
    def test_private_file_error(self, temporary):
        ok, message = run_rehearsal()
        self.assertFalse(ok)
        self.assertNotIn("özel", message)
