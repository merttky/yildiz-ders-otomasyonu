"""UI-independent LMS schedule import and Zoom launch decisions."""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Dict, List, Optional

from schedule_store import DAYS_CANONICAL, DAY_TR_NAMES, load_schedule, save_schedule, sort_schedule, validate_hour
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
                  now: datetime.datetime, *, launcher=None) -> JoinResult:
    if not session:
        return JoinResult(False, "MISSING_CREDENTIALS", ERROR_MESSAGES["MISSING_CREDENTIALS"])
    hour, minute = map(int, lesson["hour"].split(":"))
    date = datetime.date.fromisoformat(lesson["date"]) if lesson.get("date") else now.date()
    link = session.get_zoom_link_safe(
        course_name=lesson["desc"], program_no=lesson.get("program_no"),
        target_time=datetime.datetime.combine(date, datetime.time(hour, minute), now.tzinfo),
    )
    if not link:
        code = session.last_error or "LINK_NOT_FOUND"
        return JoinResult(False, code, ERROR_MESSAGES.get(code, "Ders bilgisi alınamadı."))

    outcome = (launcher or open_zoom_link)(link)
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


@dataclass(frozen=True)
class SchedulePreview:
    summary: str
    before: Dict
    after: Dict

    @property
    def changed(self) -> bool:
        return self.before != self.after


def schedules_for_sync() -> List[Dict]:
    courses = {}
    for lessons in load_schedule(strict=True).values():
        for lesson in lessons:
            number = lesson.get("program_no")
            if number:
                courses.setdefault(number, {"name": lesson["desc"], "no": number})
    return list(courses.values())


def _classify_slots(slots, today):
    """Only a current recurring pattern supports retiring existing hours."""
    weekly, single, recent = {}, {}, {}
    for slot in slots:
        day, hour = slot["day"], slot["start_time"].strip()
        end = slot.get("end_time")
        if day not in DAYS_CANONICAL or not validate_hour(hour):
            raise ValueError
        if end is not None and (not validate_hour(end) or end <= hour):
            raise ValueError
        if "dates" not in slot:
            weekly[day, hour, None] = end
            continue
        dates = sorted({datetime.date.fromisoformat(value) for value in slot["dates"]})
        if not dates or any(DAYS_CANONICAL[d.weekday()] != day for d in dates):
            raise ValueError
        if dates[-1] >= today:
            if len(dates) == 1:
                single[day, hour, dates[0].isoformat()] = end
            else:
                weekly[day, hour, None] = end
        elif (today - dates[-1]).days <= 7:
            recent[day, hour, None] = end
    # A partial week can confirm an existing hour without establishing a new pattern.
    retain = set(recent) | {(day, hour, None) for day, hour, _ in single}
    if weekly:
        return {**weekly, **single}, True, retain
    return {**recent, **single}, False, retain


def _slot_label(day, lesson):
    when = DAY_TR_NAMES[day] + " " + lesson["hour"]
    if lesson.get("end_time"):
        when += "–" + lesson["end_time"]
    if lesson.get("date"):
        return f"{lesson['date']} {when} (tek sefer)"
    return when + " (haftalık)"


def _merge_course(schedule, name, number, proposed, replace, retain):
    existing = {}
    for day, lessons in schedule.items():
        for lesson in lessons:
            if lesson.get("program_no") == number or (
                not lesson.get("program_no") and lesson["desc"] == name
            ):
                existing[day, lesson["hour"], lesson.get("date")] = lesson

    changes = []
    removed = {
        key: lesson for key, lesson in existing.items()
        if replace and key not in proposed and key not in retain and lesson.get("program_no") == number
        and (not lesson.get("date") or lesson.get("source") == "lms")
    }
    for (day, _, _), lesson in removed.items():
        schedule[day].remove(lesson)
        changes.append("Kaldırılacak • " + _slot_label(day, lesson))

    # Pair changed weekly hours chronologically within each day. Each skip belongs
    # to only one class, even when multiple hours move at once.
    old_weekly = [key for key in removed if not key[2]]
    new_weekly = [key for key in proposed if not key[2] and key not in existing]
    moved = {}
    for day in DAYS_CANONICAL:
        old = sorted(key for key in old_weekly if key[0] == day)
        new = sorted(key for key in new_weekly if key[0] == day)
        moved.update(zip(new, old))
    unmatched_old = set(old_weekly) - set(moved.values())
    unmatched_new = set(new_weekly) - set(moved)
    if len(unmatched_old) == len(unmatched_new) == 1:
        moved[unmatched_new.pop()] = unmatched_old.pop()

    for (day, hour, date), end in proposed.items():
        if date and ((day, hour, None) in existing or (day, hour, None) in proposed):
            # One isolated occurrence must not duplicate a weekly slot or undo a skip.
            continue
        original = existing.get((day, hour, date))
        if original:
            if not end or end == original.get("end_time") or not original.get("program_no"):
                continue
            if date and original.get("source") != "lms":
                continue
            lesson = dict(original, end_time=end)
            schedule[day][schedule[day].index(original)] = lesson
            changes.append(f"{_slot_label(day, original)} → {_slot_label(day, lesson)}")
            continue

        lesson = dict(desc=name, program_no=number, hour=hour, source="lms")
        if end:
            lesson["end_time"] = end
        if date:
            lesson["date"] = date
        else:
            previous = removed.get(moved.get((day, hour, None)), {})
            if previous.get("skip_dates"):
                lesson["skip_dates"] = previous["skip_dates"]
        schedule.setdefault(day, []).append(lesson)
        changes.append("Eklenecek • " + _slot_label(day, lesson))
        if lesson.get("skip_dates"):
            for skipped in lesson["skip_dates"]:
                if datetime.date.fromisoformat(skipped).weekday() == DAYS_CANONICAL.index(day):
                    changes.append(f"Atlama korunacak • {skipped}")
                else:
                    changes.append(f"{skipped} tarihli atlama yeni gün için geçerli değil. "
                                   "Gerekirse yeni tarihi listeden atlayın.")
    return changes


def preview_schedules(session: YTUSessionManager, courses: List[Dict]) -> SchedulePreview:
    before = load_schedule(strict=True)
    after = sort_schedule(before)
    lines = []
    today = datetime.date.today()
    for course in courses:
        name, number = course["name"], str(course["no"])
        slots = session.get_course_schedule_safe(number)
        if not slots or session.last_error:
            reason = ERROR_MESSAGES.get(session.last_error, "Ders saati bulunamadı.")
            lines.append(f"{name} — {reason} Kayıtlar korundu.")
            continue
        try:
            proposed, replace, retain = _classify_slots(slots, today)
        except (ValueError, TypeError, KeyError, AttributeError):
            lines.append(f"{name} — Eksik veya geçersiz saat bilgisi. Kayıtlar korundu.")
            continue
        changes = _merge_course(after, name, number, proposed, replace, retain)
        if not replace:
            changes.append("Haftalık program doğrulanamadı. Eski saatler korunacak.")
        if changes:
            lines.append("\n".join([name, *changes]))
    after = sort_schedule(after)
    if before == after:
        lines.insert(0, "Programda değişiklik yok.")
    return SchedulePreview("\n\n".join(lines), before, after)


def apply_schedule_preview(preview: SchedulePreview) -> str:
    if not preview.changed:
        return preview.summary
    if load_schedule(strict=True) != preview.before:
        raise ValueError("Yerel program değişti. LMS karşılaştırmasını yeniden yapın.")
    save_schedule(preview.after)
    return "Ders programı güncellendi."
