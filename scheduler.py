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
    lessons_for_date,
)

from sleep_guard import SleepGuard

logger = logging.getLogger(__name__)
MAX_LAUNCH_FAILURES = 3


@dataclass
class JoinResult:
    """Result of an automated join attempt."""
    success: bool
    status: str = "LINK_NOT_FOUND"
    message: str = ""


@dataclass
class _Slot:
    lesson: Dict
    start: datetime.datetime
    end: datetime.datetime
    key: str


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
        preflight_callback: Optional[Callable[[Dict], None]] = None,
        notify_conflict_callback: Optional[Callable[[Dict, Dict], None]] = None,
        keep_awake: bool = False,
    ):
        self.keep_awake = keep_awake
        self._sleep_guard = SleepGuard()
        self.preflight_callback = preflight_callback
        self.notify_conflict_callback = notify_conflict_callback
        self._preflight_keys: Set[str] = set()
        self._conflict_keys: Set[str] = set()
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
            self._preflight_keys = filter_set(self._preflight_keys)
            self._conflict_keys = filter_set(self._conflict_keys)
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
        Checks if current time is within [start - join_before, start + join_after).
        Returns (in_window, diff_seconds).
        Negative diff = before start time; Positive diff = after start time.
        """
        try:
            h, m = map(int, lesson_hour.split(":"))
            lesson_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        except Exception:
            return False, 0.0

        diff_seconds = (now - lesson_dt).total_seconds()
        in_window = (-self.join_before_sec <= diff_seconds < self.join_after_sec)
        return in_window, diff_seconds

    def attempt(self, lesson: Dict, now: datetime.datetime, reopen: bool = False) -> JoinResult:
        """Check and record under one guard. Never queue a second launch behind the first."""
        if not self._attempt_lock.acquire(blocking=False):
            return JoinResult(False, "BUSY", "Başka bir ders açılıyor.")
        try:
            key = self.build_lesson_key(now.date().isoformat(), get_current_day(now), lesson)
            if not reopen and (key in self.joined_keys or key in self.uncertain_keys):
                return JoinResult(False, "ALREADY", "Bu ders için daha önce açma isteği gönderildi.")
            # Give the launcher the occurrence date even for weekly lessons.
            # A join window can straddle midnight. Keep the stored entry weekly.
            result = self.join_callback(dict(lesson, date=now.date().isoformat()))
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

    def _slots(self, schedule, date, tz):
        day = get_current_day(date)
        for lesson in sorted(lessons_for_date(schedule, date), key=lambda item: item["hour"]):
            start = datetime.datetime.combine(date, datetime.time.fromisoformat(lesson["hour"]), tz)
            if lesson.get("end_time"):
                end = datetime.datetime.combine(date, datetime.time.fromisoformat(lesson["end_time"]), tz)
            else:
                end = start + datetime.timedelta(seconds=self.join_after_sec)
            yield _Slot(lesson, start, end, self.build_lesson_key(date.isoformat(), day, lesson))

    def _preflight(self, slot: _Slot, diff: float) -> None:
        if (self.preflight_callback and -600 <= diff < -300
                and slot.key not in self._preflight_keys and not self.auth_blocked()):
            self._preflight_keys.add(slot.key)
            # A slow connectivity check must never delay the join loop.
            try:
                threading.Thread(target=self._notify, args=(self.preflight_callback, slot.lesson.copy()),
                                 name="LessonPreflight", daemon=True).start()
            except RuntimeError:
                logger.warning("Could not start lesson preflight")

    def check_and_trigger(self, now: Optional[datetime.datetime] = None) -> List[Dict]:
        current = now or datetime.datetime.now()
        self.prune_old_keys(current.date())
        schedule = load_schedule(self.schedule_file)
        # Include catch-up and preflight windows crossing midnight.
        slots = [slot for offset in (-1, 0, 1)
                 for slot in self._slots(schedule, current.date() + datetime.timedelta(days=offset),
                                         current.tzinfo)]
        self._sleep_guard.update(self.keep_awake and any(
            slot.start - datetime.timedelta(minutes=10) <= current < slot.end for slot in slots
        ))
        triggered = []
        # Respect existing launches, including a manual choice of a later lesson.
        occupied = [slot for slot in slots if current < slot.end
                    and (slot.key in self.joined_keys or slot.key in self.uncertain_keys)]
        pending = []
        for slot in slots:
            lesson, key = slot.lesson, slot.key
            hour, name = lesson["hour"], lesson.get("desc", "")
            recorded = key in self.joined_keys or key in self.uncertain_keys
            diff = (current - slot.start).total_seconds()
            if current >= slot.end:
                if (not recorded and key in self.last_attempt_timestamps
                        and key not in self.notified_missed_keys):
                    self.notified_missed_keys.add(key)
                    reason = self._last_errors.get(key) or "Takip süresinde Zoom başlatılamadı."
                    self._notify(self.notify_missed_callback, name, hour, reason)
                continue

            if recorded:
                continue
            self._preflight(slot, diff)
            if diff < -self.join_before_sec:
                continue
            if self.auth_blocked() or self._launch_failures.get(key, 0) >= MAX_LAUNCH_FAILURES:
                continue
            # Give a pending launch priority only during the next lesson's early
            # window. Once it starts, only confirmed or uncertain launches block it.
            blockers = occupied + pending if diff < 0 else occupied
            priority = next((other for other in blockers
                             if slot.start < other.end and other.start < slot.end), None)
            if priority:
                if key not in self._conflict_keys:
                    self._conflict_keys.add(key)
                    self._notify(self.notify_conflict_callback, lesson, priority.lesson)
                continue
            timestamp = time.monotonic()
            previous = self.last_attempt_timestamps.get(key)
            if previous is not None and timestamp - previous < self.retry_interval_sec:
                pending.append(slot)
                continue

            result = self.attempt(lesson, slot.start)
            if result.status == "LAUNCH_FAILED":
                self._launch_failures[key] = self._launch_failures.get(key, 0) + 1
            if result.success or result.status in ("ALREADY", "UNKNOWN"):
                occupied.append(slot)
            elif self._launch_failures.get(key, 0) < MAX_LAUNCH_FAILURES:
                pending.append(slot)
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
                if self._last_errors.get(key) != result.message:
                    self._notify(self.notify_error_callback, name, hour, result.message)
                self._last_errors[key] = result.message
        return triggered

    def missed_between(self, since: datetime.datetime, now: datetime.datetime) -> List[Tuple[datetime.date, Dict]]:
        """Lessons that ended unnoticed: the app was closed, the computer slept or logins were paused.

        Attempted and conflicting lessons were already reported when it happened.
        """
        # Launch history is only kept for a week.
        since = max(since, now - datetime.timedelta(days=7))
        schedule = load_schedule(self.schedule_file)
        known = (self.joined_keys, self.uncertain_keys, self.last_attempt_timestamps, self._conflict_keys)
        missed = []
        for offset in range((now.date() - since.date()).days + 1):
            date = since.date() + datetime.timedelta(days=offset)
            for slot in self._slots(schedule, date, now.tzinfo):
                if since < slot.end <= now and not any(slot.key in keys for keys in known):
                    missed.append((date, slot.lesson))
        return missed

    def _run_loop(self) -> None:
        """Background thread execution loop."""
        logger.info(
            f"Scheduler loop started (check_interval={self.check_interval}s, "
            f"window=[-{self.join_before_sec // 60}m, +{self.join_after_sec // 60}m], "
            f"retry={self.retry_interval_sec}s)"
        )
        try:
            while not self._stop_event.is_set():
                try:
                    self.check_and_trigger()
                except Exception as e:
                    self._sleep_guard.update(False)
                    logger.error(f"Scheduler loop error: {e}", exc_info=True)

                self._stop_event.wait(self.check_interval)
        finally:
            self._sleep_guard.update(False)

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
        if self._thread is None:
            self._sleep_guard.update(False)
        elif self._thread is not threading.current_thread() and self._thread.is_alive():
            self._thread.join(timeout=3)

    @property
    def is_running(self) -> bool:
        """Thread-safe property checking if background scheduler is currently alive."""
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def get_next_lesson(self, now: Optional[datetime.datetime] = None) -> Optional[Dict]:
        """Find the earliest ongoing or upcoming occurrence without scanning distant dates."""
        current = now or datetime.datetime.now()
        today = current.date()
        schedule = load_schedule(self.schedule_file)
        candidates = {today - datetime.timedelta(days=1), today}
        for weekday, day in enumerate(DAYS_CANONICAL):
            for lesson in schedule.get(day, []):
                if lesson.get("date"):
                    date = datetime.date.fromisoformat(lesson["date"])
                    if date > today:
                        candidates.add(date)
                else:
                    # Today is already covered, including any remaining lessons.
                    date = today + datetime.timedelta(days=(weekday - today.weekday()) % 7 or 7)
                    candidates.add(date)

        for date in sorted(candidates):
            for slot in self._slots(schedule, date, current.tzinfo):
                if current >= slot.end:
                    continue
                day = get_current_day(date)
                offset = (date - today).days
                label = {-1: "dün", 0: "bugün", 1: "yarın"}.get(offset, DAY_TR_NAMES[day])
                if offset >= 7:
                    label = f"{label} ({date:%d.%m.%Y})"
                delta = (slot.start - current).total_seconds()
                return {
                    "day": day,
                    "day_label": label,
                    "date": date.isoformat(),
                    "hour": slot.lesson["hour"],
                    "end_time": slot.lesson.get("end_time"),
                    "desc": slot.lesson.get("desc", ""),
                    "delta_seconds": max(0, int(delta)),
                    "is_now": delta <= self.join_before_sec,
                    "launch": ("requested" if slot.key in self.joined_keys else
                               "uncertain" if slot.key in self.uncertain_keys else
                               "failed" if self._launch_failures.get(slot.key, 0) >= MAX_LAUNCH_FAILURES else ""),
                }
        return None
