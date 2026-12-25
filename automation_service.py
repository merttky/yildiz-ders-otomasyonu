"""UI-independent LMS schedule import and Zoom launch decisions."""
from __future__ import annotations

import datetime
from typing import Dict, List, Optional

from schedule_store import DAYS_CANONICAL, load_schedule, save_schedule, validate_hour
from scheduler import JoinResult
from ytu_client import YTUSessionManager
from zoom_launcher import LaunchResult, open_zoom_link


ERROR_MESSAGES = {
    "NETWORK": "Ağ bağlantısı kurulamadı.",
    "SERVER": "LMS isteği tamamlanamadı.",
    "PARSE_ERROR": "LMS yanıtı okunamadı.",
    "COURSE_NOT_FOUND": "Kayıtlı ders eşleşmedi. Dersi LMS listesinden yeniden ekleyin.",
    "AMBIGUOUS": "Birden fazla eşleşme var. Dersi LMS'den kontrol edin.",
    "LOGIN_UNCERTAIN": "LMS girişi doğrulanamadı. Bilgilerinizi kontrol edin.",
    "LOGIN_UNCONFIRMED": "Giriş doğrulanamadı. Denemeler durdu. Bilgilerinizi kontrol edip yeniden kaydedin.",
    "AUTH_FAILED": "Giriş reddedildi. Bilgilerinizi kontrol edip yeniden kaydedin.",
    "MISSING_CREDENTIALS": "Giriş bilgilerinizi kaydedin.",
    "LINK_NOT_FOUND": "Ders bağlantısı henüz hazır değil.",
}


def launch_lesson(session: Optional[YTUSessionManager], lesson: Dict,
                  now: datetime.datetime) -> JoinResult:
    if not session:
        return JoinResult(False, "MISSING_CREDENTIALS", ERROR_MESSAGES["MISSING_CREDENTIALS"])
    hour, minute = map(int, lesson["hour"].split(":"))
    link = session.get_zoom_link_safe(
        course_name=lesson["desc"], program_no=lesson.get("program_no"),
        target_time=now.replace(hour=hour, minute=minute, second=0, microsecond=0),
    )
    if not link:
        code = session.last_error or "LINK_NOT_FOUND"
        return JoinResult(False, code, ERROR_MESSAGES.get(code, "Ders bilgisi alınamadı."))

    outcome = open_zoom_link(link)
    if outcome == LaunchResult.REQUESTED:
        return JoinResult(True, "REQUESTED", "Zoom'a açma isteği gönderildi. Katılımı Zoom'dan kontrol edin.")
    if outcome == LaunchResult.BROWSER:
        return JoinResult(True, "BROWSER", "Bağlantı tarayıcıya gönderildi. Zoom'a geçiş için onay gerekebilir.")
    if outcome == LaunchResult.UNKNOWN:
        return JoinResult(False, "UNKNOWN", "Zoom yanıt vermedi. Otomatik tekrar durdu. Zoom'u kontrol edin.")
    if outcome == LaunchResult.INVALID:
        return JoinResult(False, "INVALID", "Zoom bağlantısı doğrulanamadı. Dersi LMS'den kontrol edin.")
    return JoinResult(False, "LAUNCH_FAILED", "Zoom veya tarayıcı başlatılamadı.")


def import_schedules(session: YTUSessionManager, courses: List[Dict]) -> str:
    """Merge only validated slots. An empty API result must never invent a lesson."""
    schedule = load_schedule(strict=True)
    added = duplicates = 0
    missing = []
    for course in courses:
        name, number = course["name"], str(course["no"])
        slots = session.get_course_schedule_safe(number)
        valid = [s for s in slots if s.get("day") in DAYS_CANONICAL and validate_hour(s.get("start_time"))]
        if not valid:
            reason = ERROR_MESSAGES.get(session.last_error, "Ders saati bulunamadı.")
            missing.append(f"{name} — {reason}")
        for slot in valid:
            lessons = schedule.setdefault(slot["day"], [])
            hour = slot["start_time"].strip()
            if any(item["hour"] == hour and (
                item.get("program_no") == number or
                (not item.get("program_no") and item.get("desc") == name)
            ) for item in lessons):
                duplicates += 1
                continue
            lessons.append({"hour": hour, "desc": name, "program_no": number})
            added += 1
    if added:
        save_schedule(schedule)
    summary = f"{added} ders saati eklendi. {duplicates} saat zaten kayıtlı."
    if missing:
        summary += "\n\nEklenemeyen dersler\n" + "\n".join(missing)
    return summary
