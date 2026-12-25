import unittest
from zoom_launcher import convert_to_zoom_protocol, is_valid_zoom_host


class TestZoomLauncher(unittest.TestCase):
    def test_valid_zoom_host(self):
        self.assertTrue(is_valid_zoom_host("zoom.us"))
        self.assertTrue(is_valid_zoom_host("yildiz-edu-tr.zoom.us"))
        self.assertTrue(is_valid_zoom_host("us02web.zoom.us"))
        self.assertTrue(is_valid_zoom_host("ZOOM.US"))
        self.assertTrue(is_valid_zoom_host("zoom.us:443"))

        self.assertFalse(is_valid_zoom_host("evil-zoom.us.attacker.com"))
        self.assertFalse(is_valid_zoom_host("notzoom.org"))
        self.assertFalse(is_valid_zoom_host(""))

    def test_convert_to_zoom_protocol(self):
        # Standard meeting url
        url1 = "https://zoom.us/j/12345678901?pwd=mypassword123"
        proto1 = convert_to_zoom_protocol(url1)
        self.assertIsNotNone(proto1)
        self.assertTrue(proto1.startswith("zoommtg://zoom.us/join?confno=12345678901"))
        self.assertIn("pwd=mypassword123", proto1)

        # Subdomain with token and special characters in password
        url2 = "https://yildiz-edu-tr.zoom.us/w/98765432100?tk=token_abc&pwd=pass%20word&"
        proto2 = convert_to_zoom_protocol(url2)
        self.assertIsNotNone(proto2)
        self.assertTrue(proto2.startswith("zoommtg://yildiz-edu-tr.zoom.us/join?confno=98765432100"))
        self.assertIn("tk=token_abc", proto2)

        # Malicious non-zoom url
        bad_url = "https://malicious.com/j/12345678901?pwd=abc"
        self.assertIsNone(convert_to_zoom_protocol(bad_url))

        # URL without meeting ID
        no_id = "https://zoom.us/about"
        self.assertIsNone(convert_to_zoom_protocol(no_id))


class TestLaunchOutcome(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import zoom_launcher
        self.zoom = zoom_launcher
        for name in ('webbrowser.open', 'subprocess.run', 'os.startfile'):
            mock = patch('zoom_launcher.' + name, create=True)
            self.addCleanup(mock.stop)
            setattr(self, name.split('.')[-1], mock.start())
        self.link = "https://zoom.us/j/123456789?pwd=private"

    def test_invalid_destination_never_reaches_browser(self):
        for address in ('https://example.org/j/123456789', 'http://zoom.us/j/123456789',
                        'https://zoom.us:443@example.org/j/123456789', '/j/123456789',
                        'file:///j/123456789', 'https://zoom.us:8443/j/123456789'):
            with self.subTest(address=address):
                self.assertIsNone(self.zoom.convert_to_zoom_protocol(address))
                self.assertEqual(self.zoom.open_zoom_link(address), self.zoom.LaunchResult.INVALID)
        self.open.assert_not_called()
        self.run.assert_not_called()
        self.startfile.assert_not_called()

    def test_browser_result_is_respected(self):
        self.run.return_value.returncode = 1
        self.startfile.side_effect = OSError()
        self.open.return_value = False
        self.assertEqual(self.zoom.open_zoom_link(self.link), self.zoom.LaunchResult.FAILED)
        self.open.return_value = True
        self.assertEqual(self.zoom.open_zoom_link(self.link), self.zoom.LaunchResult.BROWSER)

    def test_timeout_is_uncertain_without_second_launch(self):
        from subprocess import TimeoutExpired
        from unittest.mock import patch
        with patch('zoom_launcher.sys.platform', 'darwin'):
            self.run.side_effect = TimeoutExpired('open', 5)
            self.assertEqual(self.zoom.open_zoom_link(self.link), self.zoom.LaunchResult.UNKNOWN)
            self.open.assert_not_called()

    def test_launch_does_not_log_query(self):
        self.run.return_value.returncode = 0
        with self.assertLogs('zoom_launcher', level='DEBUG') as logs:
            result = self.zoom.open_zoom_link(self.link)
        self.assertNotIn('private', str(logs.output))
        self.assertEqual(result, self.zoom.LaunchResult.REQUESTED)


if __name__ == "__main__":
    unittest.main()
