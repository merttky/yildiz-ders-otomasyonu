"""Read-only preflight checks and an isolated, offline scheduler rehearsal."""
from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional, Tuple

from automation_service import ERROR_MESSAGES, launch_lesson
from schedule_store import get_current_day, save_schedule
from scheduler import LessonScheduler
from turkish_utils import turkish_casefold
from ytu_client import YTUSessionManager
from zoom_launcher import LaunchResult, convert_to_zoom_protocol


def _zoom_installed() -> Optional[bool]:
    """Look for Zoom in common locations without invoking any protocol handler."""
    try:
        if sys.platform == "darwin":
            roots = [Path("/Applications"), Path.home() / "Applications"]
            binaries = [root / "zoom.us.app/Contents/MacOS/zoom.us" for root in roots]
        elif sys.platform == "win32":
            keys = ("APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
            binaries = [Path(os.environ[key]) / "Zoom/bin/Zoom.exe"
                        for key in keys if os.environ.get(key)]
        else:
            return None
        return any(path.is_file() for path in binaries) if binaries else None
    except (OSError, RuntimeError):
        return None


def check_readiness(session: Optional[YTUSessionManager], lesson: dict) -> Tuple[bool, str]:
    """Verify only the course list, never request an attendance link."""
    if session is None:
        return False, ERROR_MESSAGES["MISSING_CREDENTIALS"]
    courses = session.get_courses_safe()
    if not courses and session.last_error:
        return False, ERROR_MESSAGES.get(session.last_error, "LMS oturumu doğrulanamadı.")

    number = str(lesson.get("program_no") or "").strip()
    if number:
        matches = [card for card in courses if str(card["no"]) == number]
    else:
        name = turkish_casefold(" ".join(lesson.get("desc", "").split()))
        matches = [card for card in courses
                   if name and turkish_casefold(" ".join(card["name"].split())) == name]
    if len(matches) != 1:
        return False, ERROR_MESSAGES["AMBIGUOUS" if matches else "COURSE_NOT_FOUND"]

    installed = _zoom_installed()
    if installed is None:
        return False, "LMS ve ders hazır. Zoom kurulumu doğrulanamadı."
    if not installed:
        return False, "LMS ve ders hazır. Zoom standart konumlarda bulunamadı."
    return True, "LMS oturumu ve ders doğrulandı. Zoom bulundu."


class _RehearsalSession:
    last_error = "LINK_NOT_FOUND"
    link = None

    def get_zoom_link_safe(self, *, course_name, program_no, target_time):
        return self.link


def _simulate(directory: Path) -> bool:
    now = datetime.datetime(2026, 1, 5, 10)
    lesson = {"hour": "10:00", "desc": "Prova", "program_no": "1"}
    schedule = directory / "schedule.json"
    save_schedule({get_current_day(now): [lesson]}, schedule)
    session = _RehearsalSession()
    notifications = []
    converted = []

    def simulate_launch(link):
        protocol = convert_to_zoom_protocol(link)
        converted.append(protocol)
        return LaunchResult.REQUESTED if protocol else LaunchResult.INVALID

    def scheduler():
        return LessonScheduler(
            join_callback=lambda item: launch_lesson(session, item, now, launcher=simulate_launch),
            notify_waiting_callback=lambda name, hour: notifications.append((name, hour)),
            schedule_file=schedule,
            history_file=directory / "history.json",
            today=now.date,
            retry_interval_sec=0,
        )

    engine = scheduler()
    engine.check_and_trigger(now)
    session.link = "https://zoom.us/j/000000000"
    triggered = engine.check_and_trigger(now)
    # A fresh scheduler must also suppress a duplicate via the temporary history.
    repeated = scheduler().check_and_trigger(now)
    return (notifications == [(lesson["desc"], lesson["hour"])]
            and triggered == [lesson] and not repeated
            and converted == ["zoommtg://zoom.us/join?confno=000000000"])


def run_rehearsal() -> Tuple[bool, str]:
    """Run the real scheduler synchronously with local substitutes for all external services."""
    try:
        with TemporaryDirectory() as directory:
            if _simulate(Path(directory)):
                return True, ("Prova başarılı. Zamanlama, bekleme bildirimi, Zoom bağlantısı "
                              "dönüşümü ve tekrar engeli çalıştı. Zoom açılmadı, bildirim gönderilmedi.")
    except OSError:
        return False, "Prova dosyaları kullanılamadı. Geçici klasörü kontrol edin."
    return False, "Prova başarısız. Otomatik açma akışı doğrulanamadı."
