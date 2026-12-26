import datetime as dt
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scheduler import JoinResult, LessonScheduler


class SchedulerV22Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = dt.datetime(2026, 10, 12, 9)
        self.lesson = {"desc": "A", "hour": "09:00", "end_time": "10:30"}
        self.schedule = {"Monday": [self.lesson]}
        loader = patch("scheduler.load_schedule", return_value=self.schedule)
        loader.start()
        self.addCleanup(loader.stop)
        self.join = Mock(return_value=True)
        self.conflict = Mock()
        self.engine = LessonScheduler(self.join, history_file=Path(tmp.name) / "history.json",
                                      schedule_file=Path(tmp.name) / "schedule.json")
        self.engine.notify_conflict_callback = self.conflict

    def check(self, minutes):
        return self.engine.check_and_trigger(self.now + dt.timedelta(minutes=minutes))

    def test_explicit_end_is_exclusive_and_extends_window(self):
        self.assertEqual(self.check(70), [self.lesson])
        self.assertTrue(self.engine.get_next_lesson(self.now.replace(hour=10))["is_now"])
        self.assertFalse(self.engine.get_next_lesson(self.now.replace(hour=10, minute=30))["is_now"])

    def test_short_window_and_missed_notification(self):
        self.lesson["end_time"] = "09:15"
        self.join.return_value = False
        self.engine.notify_missed_callback = Mock()
        for minute in (0, 15, 16):
            self.check(minute)
        self.engine.notify_missed_callback.assert_called_once()
        self.join.assert_called_once()

    def test_next_lesson_reports_its_launch(self):
        self.assertEqual(self.engine.get_next_lesson(self.now)["launch"], "")
        self.check(0)
        self.assertEqual(self.engine.get_next_lesson(self.now)["launch"], "requested")

    def test_dated_lesson_beyond_week(self):
        other = {"hour": "08:00", "desc": "B", "date": "2026-10-26"}
        self.schedule["Monday"] = [other]
        self.assertEqual(self.check(0), [])
        self.assertEqual(self.engine.get_next_lesson(self.now)["date"], "2026-10-26")
        self.assertEqual(self.check(14 * 1440 - 60), [other])
        self.assertIsNone(self.engine.get_next_lesson(dt.datetime(2026, 10, 27)))

    def test_overlap_waits_until_priority_ends(self):
        other = {"hour": "09:30", "desc": "B", "end_time": "11:00"}
        self.schedule["Monday"].insert(0, other)
        self.assertEqual(self.check(30), [self.lesson])
        self.assertEqual(self.check(31), [])
        self.conflict.assert_called_once_with(other, self.lesson)
        self.assertEqual(self.check(90), [other])

    def test_failed_launch_does_not_block_second_lesson(self):
        other = dict(self.lesson, desc="B", hour="09:30")
        self.schedule["Monday"].append(other)
        self.engine.retry_interval_sec = 0
        self.join.side_effect = lambda item: (JoinResult(False, "LAUNCH_FAILED")
                                              if item["desc"] == "A" else True)
        for minute in (0, 1, 2):
            self.check(minute)
        self.assertEqual(self.check(25), [other])
        self.assertEqual(self.join.call_count, 4)

    def test_waiting_gives_way_at_second_start(self):
        other = dict(self.lesson, desc="B", hour="09:30")
        self.schedule["Monday"].append(other)
        self.join.side_effect = lambda item: item["desc"] == "B"
        self.assertEqual(self.check(25), [])
        self.assertEqual(self.check(30), [other])
        self.assertEqual(self.check(31), [])
        self.assertEqual(self.join.call_count, 2)

    def test_unknown_launch_still_blocks_overlap(self):
        self.schedule["Monday"].append(dict(self.lesson, desc="B", hour="09:30"))
        self.join.return_value = JoinResult(False, "UNKNOWN")
        self.assertEqual(self.check(30), [])
        self.assertEqual(self.check(31), [])
        self.join.assert_called_once()

    def test_same_start_order_manual_override(self):
        other = dict(self.lesson, desc="B")
        self.schedule["Monday"].append(other)
        self.assertEqual(self.check(0), [self.lesson])
        self.assertTrue(self.engine.attempt(other, self.now).success)

    def test_adjacent_legacy_lesson(self):
        del self.lesson["end_time"]
        other = {"hour": "09:45", "desc": "B"}
        self.schedule["Monday"].append(other)
        self.assertEqual(self.check(0), [self.lesson])
        self.assertEqual(self.check(45), [other])
        self.conflict.assert_not_called()

    def test_preflight_once_without_blocking_join(self):
        started, release = threading.Event(), threading.Event()

        def preflight(lesson):
            started.set()
            release.wait(2)
            raise OSError()

        self.engine.preflight_callback = Mock(side_effect=preflight)
        self.addCleanup(release.set)
        self.check(-11)
        self.engine.preflight_callback.assert_not_called()
        self.check(-10)
        self.assertTrue(started.wait(1))
        self.check(-8)
        self.assertEqual(self.check(-5), [self.lesson])
        self.engine.preflight_callback.assert_called_once_with(self.lesson)

    @patch("sleep_guard.sys.platform", "darwin")
    @patch("sleep_guard.subprocess.Popen")
    def test_sleep_window_and_toggle(self, popen):
        popen.return_value.poll.return_value = None
        self.check(-10)
        self.engine.keep_awake = True
        self.check(-11)
        popen.assert_not_called()
        self.check(-10)
        self.check(0)
        self.check(80)
        popen.assert_called_once()
        self.assertIn("-i", popen.call_args.args[0])
        popen.return_value.terminate.assert_not_called()
        self.check(90)
        popen.return_value.terminate.assert_called_once()

    @patch("sleep_guard.sys.platform", "win32")
    @patch("sleep_guard.ctypes.windll", create=True)
    def test_windows_thread_cleanup(self, windll):
        calls = []
        ready = threading.Event()

        def record(flags):
            calls.append((threading.current_thread(), flags))
            ready.set()
            return 1

        windll.kernel32.SetThreadExecutionState.side_effect = record
        self.engine.keep_awake = True
        check = self.engine.check_and_trigger
        with patch.object(self.engine, "check_and_trigger", side_effect=lambda: check(self.now)):
            self.engine.start()
            try:
                self.assertTrue(ready.wait(1))
            finally:
                self.engine.stop()
        self.assertEqual(calls, [(self.engine._thread, 0x80000001),
                                 (self.engine._thread, 0x80000000)])

    def test_manual_choice_remains_active(self):
        other = dict(self.lesson, desc="B")
        self.schedule["Monday"].append(other)
        self.assertTrue(self.engine.attempt(other, self.now).success)
        self.assertEqual(self.check(1), [])
        self.join.assert_called_once_with(dict(other, date="2026-10-12"))
        self.conflict.assert_called_once_with(self.lesson, other)

    def test_midnight_uses_lesson_date(self):
        self.lesson["hour"] = "00:02"
        self.lesson["end_time"] = "00:30"
        self.assertEqual(self.check(-542), [self.lesson])
        self.assertEqual(self.check(-537), [])
        self.join.assert_called_once_with(dict(self.lesson, date="2026-10-12"))
        self.assertNotIn("date", self.lesson)
        self.assertIn("2026-10-12:Monday:00:02:A", self.engine.joined_keys)

    @patch("sleep_guard.sys.platform", "darwin")
    @patch("sleep_guard.subprocess.Popen", side_effect=OSError)
    def test_power_api_failure_does_not_block_join(self, popen):
        self.engine.keep_awake = True
        with self.assertLogs("sleep_guard", level="WARNING"):
            self.assertEqual(self.check(0), [self.lesson])

    @patch("sleep_guard.sys.platform", "darwin")
    @patch("sleep_guard.subprocess.Popen")
    def test_disable_during_lesson(self, popen):
        popen.return_value.poll.return_value = None
        self.engine.keep_awake = True
        self.check(0)
        self.engine.keep_awake = False
        self.check(1)
        self.engine.stop()
        popen.return_value.terminate.assert_called_once()

    @patch("scheduler.threading.Thread")
    def test_no_preflight_while_blocked_or_during_join(self, thread):
        self.engine.preflight_callback = Mock()
        self.engine.auth_blocked = lambda: True
        self.check(-8)
        self.engine.auth_blocked = lambda: False
        self.assertEqual(self.check(-5), [self.lesson])
        thread.assert_not_called()

    def test_legacy_window_boundary_matches_tracking(self):
        del self.lesson["end_time"]
        now = self.now.replace(minute=45)
        self.assertFalse(self.engine.is_lesson_in_window("09:00", now)[0])
        self.assertEqual(self.check(45), [])

    def test_missed_lessons_are_only_the_unnoticed_ones(self):
        since, week_later = self.now, self.now + dt.timedelta(days=7)
        end = self.now.replace(hour=10, minute=30)
        self.assertEqual(self.engine.missed_between(since, end - dt.timedelta(seconds=1)), [])
        self.assertEqual(self.engine.missed_between(since, end), [(self.now.date(), self.lesson)])
        self.assertEqual(self.engine.missed_between(end, end + dt.timedelta(hours=1)), [])
        # A long absence reports only the last week.
        self.assertEqual(len(self.engine.missed_between(since - dt.timedelta(days=60), week_later)), 1)
        self.join.return_value = False
        self.check(0)  # Tracked but never opened: reported at the time.
        self.assertEqual(self.engine.missed_between(since, end), [])
        self.engine.last_attempt_timestamps.clear()
        self.join.return_value = True
        self.check(1)
        self.assertEqual(self.engine.missed_between(since, end), [])
