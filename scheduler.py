"""
YILDIZ Ders Otomasyonu - Scheduler Engine
Pure-logic background scheduler with date-keyed deduplication,
catch-up window, state-based notifications (anti-spam), and account lockout prevention.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from config import (
    CHECK_INTERVAL,
    HISTORY_FILE,
    SCHEDULER_JOIN_AFTER,
    SCHEDULER_JOIN_BEFORE,
    SCHEDULER_RETRY_INTERVAL,
)
from schedule_store import (
    DAYS_CANONICAL,
    DAY_TR_NAMES,
    get_current_day,
    load_schedule,
)

logger = logging.getLogger(__name__)


@dataclass
class JoinResult:
    """Result of an automated join attempt."""
    success: bool
    status: str = "LINK_NOT_FOUND"
    message: str = ""


class LessonScheduler:
    """Schedule launch requests and share a single launch guard with manual actions."""

    def __init__(
        self,
        join_callback: Callable[[Dict], Union[JoinResult, bool]],
        notify_waiting_callback: Optional[Callable[[str, str], None]] = None,
        notify_still_waiting_callback: Optional[Callable[[str, str, int], None]] = None,
        notify_missed_callback: Optional[Callable[[str, str, str], None]] = None,
        notify_auth_failed_callback: Optional[Callable[[str, str], None]] = None,
        on_auth_failed_alert: Optional[Callable[[], None]] = None,
        schedule_file: Optional[Path] = None,
        history_file: Optional[Path] = None,
        check_interval: int = CHECK_INTERVAL,
        join_before_sec: int = SCHEDULER_JOIN_BEFORE,
        join_after_sec: int = SCHEDULER_JOIN_AFTER,
        retry_interval_sec: int = SCHEDULER_RETRY_INTERVAL,
        still_waiting_sec: int = 15 * 60,
        today: Callable[[], datetime.date] = datetime.date.today,
        auth_blocked: Callable[[], bool] = lambda: False,
        notify_error_callback: Optional[Callable[[str, str, str], None]] = None,
    ):
        self.auth_blocked = auth_blocked
        self.notify_error_callback = notify_error_callback
        self.join_callback = join_callback
        self.notify_waiting_callback = notify_waiting_callback
        self.notify_still_waiting_callback = notify_still_waiting_callback
        self.notify_missed_callback = notify_missed_callback
        self.notify_auth_failed_callback = notify_auth_failed_callback
        self.on_auth_failed_alert = on_auth_failed_alert

        self.schedule_file = schedule_file
        self.history_file = Path(history_file or HISTORY_FILE)
        self.check_interval = check_interval
        self.join_before_sec = join_before_sec
        self.join_after_sec = join_after_sec
        self.retry_interval_sec = retry_interval_sec
        self.still_waiting_sec = still_waiting_sec

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

        # State tracking sets (date-scoped keys)
        # Load persistent join history across app restarts
        self.uncertain_keys: Set[str] = set()
        self.joined_keys: Set[str] = self._load_history()
        self.notified_waiting_keys: Set[str] = set()
        self.notified_still_waiting_keys: Set[str] = set()
        self.notified_missed_keys: Set[str] = set()
        self.notified_auth_failed_keys: Set[str] = set()

        self.last_attempt_timestamps: Dict[str, float] = {}
        self._attempt_lock = threading.Lock()
        self._last_errors: Dict[str, str] = {}
        self._launch_failures: Dict[str, int] = {}

        # Prune keys older than 7 days on startup
        self.prune_old_keys(today())

    def _load_history(self) -> Set[str]:
        """Loads persistently stored joined lesson keys from history_file."""
        if not self.history_file or not self.history_file.exists():
            return set()

        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                keys = data.get("joined_keys", [])
                self.uncertain_keys = {k for k in data.get("uncertain_keys", []) if isinstance(k, str)}
            elif isinstance(data, list):
                keys = data
            else:
                keys = []
            loaded = {str(k) for k in keys if isinstance(k, (str, int))}
            logger.info(f"Loaded {len(loaded)} joined lesson history entries from {self.history_file}")
            return loaded
        except Exception as e:
            logger.warning(f"Could not load attendance history from {self.history_file}: {e}")
            return set()

    def _save_history(self) -> None:
        """
        Atomically saves joined_keys to history_file with 0600 permissions.
        Ensures attendance history survives app restarts.
        """
        if not self.history_file:
            return

        try:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "joined_keys": sorted(self.joined_keys),
                "uncertain_keys": sorted(self.uncertain_keys),
                "updated_at": datetime.datetime.now().isoformat()
            }

            temp_dir = self.history_file.parent
            temp_fd, temp_path_str = tempfile.mkstemp(
                prefix="history_",
                suffix=".tmp",
                dir=temp_dir
            )
            temp_path = Path(temp_path_str)

            try:
                with os.fdopen(temp_fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())

                os.replace(temp_path, self.history_file)
                try:
                    os.chmod(self.history_file, 0o600)
                except OSError:
                    pass
                logger.debug(f"Attendance history saved ({len(self.joined_keys)} keys) to {self.history_file}")
            except Exception:
                if temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass
                raise
        except Exception as e:
            logger.error(f"Failed to save attendance history to {self.history_file}: {e}")

    def record_joined_lesson(
        self,
        lesson: Dict,
        target_dt: Optional[datetime.datetime] = None
    ) -> str:
        """
        Marks a lesson as joined (e.g. from manual join UI) and persists history.
        Prevents duplicate Zoom launches if app restarts or scheduler checks again today.
        """
        dt = target_dt or datetime.datetime.now()
        date_str = dt.strftime("%Y-%m-%d")
        day = get_current_day(dt)
        lesson_key = self.build_lesson_key(date_str, day, lesson)
        with self._lock:
            self.uncertain_keys.discard(lesson_key)
            self.joined_keys.add(lesson_key)
            self._save_history()
        logger.info("Recorded Zoom launch request")
        return lesson_key

    def build_lesson_key(self, date_str: str, day: str, lesson: Dict) -> str:
        """
        Builds date-scoped unique key for a lesson.
        Example: '2026-10-12:Monday:09:00:130766' or '2026-10-12:Monday:09:00:Matematik'
        """
        hour = lesson.get("hour", "00:00")
        prog_or_desc = lesson.get("program_no") or lesson.get("desc", "")
        return f"{date_str}:{day}:{hour}:{prog_or_desc}"

    def prune_old_keys(self, current_date: datetime.date) -> None:
        """Removes keys older than 7 days from in-memory sets and persists updated history."""
        with self._lock:
            cutoff = current_date - datetime.timedelta(days=7)
            cutoff_str = cutoff.strftime("%Y-%m-%d")

            def filter_set(s: Set[str]) -> Set[str]:
                return {k for k in s if k.split(":")[0] >= cutoff_str}

            previous_count = len(self.joined_keys) + len(self.uncertain_keys)
            self.uncertain_keys = filter_set(self.uncertain_keys)
            self.joined_keys = filter_set(self.joined_keys)
            self.notified_waiting_keys = filter_set(self.notified_waiting_keys)
            self.notified_still_waiting_keys = filter_set(self.notified_still_waiting_keys)
            self.notified_missed_keys = filter_set(self.notified_missed_keys)
            self.notified_auth_failed_keys = filter_set(self.notified_auth_failed_keys)

            self.last_attempt_timestamps = {
                k: v for k, v in self.last_attempt_timestamps.items()
                if k.split(":")[0] >= cutoff_str
            }

            for mapping in (self._last_errors, self._launch_failures):
                for key in list(mapping):
                    if key.split(":")[0] < cutoff_str:
                        del mapping[key]

            if len(self.joined_keys) + len(self.uncertain_keys) != previous_count:
                self._save_history()

    def is_lesson_in_window(
        self,
        lesson_hour: str,
        now: datetime.datetime
    ) -> Tuple[bool, float]:
        """
        Checks if current time is within [start - join_before, start + join_after].
        Returns (in_window, diff_seconds).
        Negative diff = before start time; Positive diff = after start time.
        """
        try:
            h, m = map(int, lesson_hour.split(":"))
            lesson_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        except Exception:
            return False, 0.0

        diff_seconds = (now - lesson_dt).total_seconds()
        in_window = (-self.join_before_sec <= diff_seconds <= self.join_after_sec)
        return in_window, diff_seconds

    def attempt(self, lesson: Dict, now: datetime.datetime, reopen: bool = False) -> JoinResult:
        """Check and record under one guard. Never queue a second launch behind the first."""
        if not self._attempt_lock.acquire(blocking=False):
            return JoinResult(False, "BUSY", "Başka bir ders açılıyor.")
        try:
            key = self.build_lesson_key(now.date().isoformat(), get_current_day(now), lesson)
            if not reopen and (key in self.joined_keys or key in self.uncertain_keys):
                return JoinResult(False, "ALREADY", "Bu ders için daha önce açma isteği gönderildi.")
            result = self.join_callback(lesson)
            if isinstance(result, bool):
                result = JoinResult(result, "SUCCESS" if result else "LINK_NOT_FOUND")
            if result.success:
                self.record_joined_lesson(lesson, now)
            elif result.status == "UNKNOWN":
                with self._lock:
                    self.uncertain_keys.add(key)
                    self._save_history()
            return result
        except Exception:
            logger.exception("Lesson launch failed")
            return JoinResult(False, "ERROR", "Ders açılırken beklenmeyen bir hata oluştu.")
        finally:
            self._attempt_lock.release()

    @staticmethod
    def _notify(callback, *args):
        if callback:
            try:
                callback(*args)
            except Exception:
                logger.warning("Notification failed")

    def check_and_trigger(self, now: Optional[datetime.datetime] = None) -> List[Dict]:
        current = now or datetime.datetime.now()
        day = get_current_day(current)
        self.prune_old_keys(current.date())
        triggered = []
        for lesson in load_schedule(self.schedule_file).get(day, []):
            hour, name = lesson["hour"], lesson.get("desc", "")
            key = self.build_lesson_key(current.date().isoformat(), day, lesson)
            if key in self.joined_keys or key in self.uncertain_keys:
                continue

            in_window, diff = self.is_lesson_in_window(hour, current)
            if not in_window:
                if (diff > self.join_after_sec and key in self.last_attempt_timestamps
                        and key not in self.notified_missed_keys):
                    self.notified_missed_keys.add(key)
                    reason = self._last_errors.get(key) or "Takip süresinde Zoom başlatılamadı."
                    self._notify(self.notify_missed_callback, name, hour, reason)
                continue

            if self.auth_blocked() or self._launch_failures.get(key, 0) >= 3:
                continue
            timestamp = time.monotonic()
            previous = self.last_attempt_timestamps.get(key)
            if previous is not None and timestamp - previous < self.retry_interval_sec:
                continue

            result = self.attempt(lesson, current)
            if result.status in ("ALREADY", "BUSY"):
                continue
            self.last_attempt_timestamps[key] = timestamp
            if result.success:
                triggered.append(lesson)
            elif result.status == "AUTH_FAILED":
                if key not in self.notified_auth_failed_keys:
                    self.notified_auth_failed_keys.add(key)
                    self._notify(self.notify_auth_failed_callback, name, hour)
                    self._notify(self.on_auth_failed_alert)
                self._last_errors[key] = result.message
            elif result.status == "LINK_NOT_FOUND":
                self._last_errors.pop(key, None)
                if key not in self.notified_waiting_keys:
                    self.notified_waiting_keys.add(key)
                    self._notify(self.notify_waiting_callback, name, hour)
                if diff >= self.still_waiting_sec and key not in self.notified_still_waiting_keys:
                    self.notified_still_waiting_keys.add(key)
                    self._notify(self.notify_still_waiting_callback, name, hour, int(diff // 60))
            else:
                if result.status == "LAUNCH_FAILED":
                    self._launch_failures[key] = self._launch_failures.get(key, 0) + 1
                if self._last_errors.get(key) != result.message:
                    self._notify(self.notify_error_callback, name, hour, result.message)
                self._last_errors[key] = result.message
        return triggered

    def _run_loop(self) -> None:
        """Background thread execution loop."""
        logger.info(
            f"Scheduler loop started (check_interval={self.check_interval}s, "
            f"window=[-{self.join_before_sec // 60}m, +{self.join_after_sec // 60}m], "
            f"retry={self.retry_interval_sec}s)"
        )
        while not self._stop_event.is_set():
            try:
                self.check_and_trigger()
            except Exception as e:
                logger.error(f"Scheduler loop error: {e}", exc_info=True)

            self._stop_event.wait(self.check_interval)

        logger.info("Scheduler loop terminated")

    def start(self) -> None:
        """Starts background scheduler thread."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                logger.warning("Scheduler thread is already running")
                return

            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="SchedulerThread",
                daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Stops background scheduler thread."""
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    @property
    def is_running(self) -> bool:
        """Thread-safe property checking if background scheduler is currently alive."""
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def get_next_lesson(self, now: Optional[datetime.datetime] = None) -> Optional[Dict]:
        """
        Pure function finding the currently ongoing or upcoming next lesson.
        Does not perform network calls or disk writes.
        Returns None if schedule is completely empty.

        Returned dictionary structure:
        {"day": str, "day_label": str, "hour": str, "desc": str, "delta_seconds": int, "is_now": bool}
        """
        current_dt = now or datetime.datetime.now()
        schedule = load_schedule(self.schedule_file)
        if not schedule:
            return None

        today_canonical = get_current_day(current_dt)

        def _parse_time(hour_str: str) -> Optional[Tuple[int, int]]:
            try:
                parts = hour_str.strip().split(":")
                return int(parts[0]), int(parts[1])
            except Exception:
                return None

        def _sort_key(lesson: Dict) -> Tuple[int, int]:
            t = _parse_time(lesson.get("hour", ""))
            return t if t is not None else (99, 99)

        # 1. Check today's lessons
        today_lessons = sorted(schedule.get(today_canonical, []), key=_sort_key)

        # 1a. Check for currently ongoing lesson within attendance window
        for lesson in today_lessons:
            hour = lesson.get("hour", "")
            in_win, diff = self.is_lesson_in_window(hour, current_dt)
            if in_win:
                t = _parse_time(hour)
                if t:
                    lesson_dt = current_dt.replace(hour=t[0], minute=t[1], second=0, microsecond=0)
                    delta = int((lesson_dt - current_dt).total_seconds())
                    delta_seconds = max(0, delta)
                else:
                    delta_seconds = 0

                return {
                    "day": today_canonical,
                    "day_label": "bugün",
                    "hour": hour,
                    "desc": lesson.get("desc", ""),
                    "delta_seconds": delta_seconds,
                    "is_now": True,
                }

        # 1b. Check for upcoming lesson later today
        for lesson in today_lessons:
            hour = lesson.get("hour", "")
            t = _parse_time(hour)
            if not t:
                continue
            lesson_dt = current_dt.replace(hour=t[0], minute=t[1], second=0, microsecond=0)
            if lesson_dt > current_dt:
                delta = int((lesson_dt - current_dt).total_seconds())
                return {
                    "day": today_canonical,
                    "day_label": "bugün",
                    "hour": hour,
                    "desc": lesson.get("desc", ""),
                    "delta_seconds": delta,
                    "is_now": False,
                }

        # 2. Today has no remaining lessons. Search following days (tomorrow and beyond)
        try:
            today_idx = DAYS_CANONICAL.index(today_canonical)
        except ValueError:
            today_idx = 0

        for offset in range(1, 8):
            next_idx = (today_idx + offset) % 7
            next_day = DAYS_CANONICAL[next_idx]
            day_lessons = sorted(schedule.get(next_day, []), key=_sort_key)
            if day_lessons:
                first_lesson = day_lessons[0]
                hour = first_lesson.get("hour", "")
                t = _parse_time(hour)
                h, m = t if t else (0, 0)

                target_date = current_dt.date() + datetime.timedelta(days=offset)
                target_dt = datetime.datetime.combine(target_date, datetime.time(h, m))
                delta = max(0, int((target_dt - current_dt).total_seconds()))

                if offset == 1:
                    day_label = "yarın"
                else:
                    day_label = DAY_TR_NAMES.get(next_day, next_day)

                return {
                    "day": next_day,
                    "day_label": day_label,
                    "hour": hour,
                    "desc": first_lesson.get("desc", ""),
                    "delta_seconds": delta,
                    "is_now": False,
                }

        return None
