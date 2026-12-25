"""
YILDIZ Ders Otomasyonu - Main GUI & Application
v2.3 - Selenium-free, Lightweight & Thread-Safe
"""
from __future__ import annotations

import datetime
import logging
import queue
import threading
from typing import Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from automation_service import (
    ERROR_MESSAGES, apply_schedule_preview, launch_lesson, preview_schedules,
)
from readiness import check_readiness, run_rehearsal
from config import (
    APP_NAME,
    APP_VERSION,
    MANUAL_JOIN_AFTER,
    MANUAL_JOIN_BEFORE,
    setup_logging,
)
from credentials import (
    load_credentials,
    load_telegram,
    save_credentials,
    save_telegram,
    save_webhook_url,
)
from discord_notifier import (
    COLOR_WARNING,
    Channels,
    send_notification,
    notify_auth_failed,
    notify_lesson_failed,
    notify_launch_requested,
    notify_lesson_missed,
    notify_still_waiting_for_link,
    notify_waiting_for_link,
    test_webhook,
)
from schedule_store import (
    DAYS_CANONICAL,
    delete_lesson as store_delete_lesson,
    DAY_TR_NAMES,
    lessons_for_date,
    load_schedule,
)
from scheduler import JoinResult, LessonScheduler
from telegram_notifier import find_chat, send_message, valid_token
from ytu_client import YTUSessionManager

logger = logging.getLogger(__name__)


def format_delta_time(delta_sec: int) -> str:
    """Formats delta seconds into human readable Turkish time string (e.g. '12 dk', '1 sa 05 dk', '45 sn')."""
    if delta_sec < 60:
        return f"{max(0, delta_sec)} sn"
    total_minutes = delta_sec // 60
    if total_minutes < 60:
        return f"{total_minutes} dk"
    hours = total_minutes // 60
    mins = total_minutes % 60
    return f"{hours} sa {mins:02d} dk"


def manual_candidates(schedule: Dict, now: datetime.datetime) -> List[Tuple[datetime.datetime, Dict]]:
    candidates = []
    for offset in (-1, 0, 1):
        date = now.date() + datetime.timedelta(days=offset)
        for lesson in lessons_for_date(schedule, date):
            start = datetime.datetime.combine(date, datetime.time.fromisoformat(lesson["hour"]))
            if (start - now).total_seconds() > MANUAL_JOIN_BEFORE:
                continue
            if lesson.get("end_time"):
                if now >= datetime.datetime.combine(date, datetime.time.fromisoformat(lesson["end_time"])):
                    continue
            elif (now - start).total_seconds() > MANUAL_JOIN_AFTER:
                continue
            candidates.append((start, lesson))
    return candidates


class AutomationApp:
    """
    Main application controller and Tkinter interface.
    All background tasks dispatch UI updates through root.after.
    """

    webhook_url = ""
    telegram: Tuple[str, str] = ("", "")

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.minsize(680, 460)

        # Thread-safe session manager
        self.session_manager: Optional[YTUSessionManager] = None
        self._events = queue.SimpleQueue()
        self._last_launch = ""
        self._closing = False
        self._saving = False
        self._status_after_id: Optional[str] = None

        # Build UI layout
        self._build_ui()

        # Initialize credentials and data
        self._load_saved_credentials()

        # Initialize background scheduler with anti-spam and circuit breaker callbacks
        self.scheduler = LessonScheduler(
            join_callback=self._scheduler_join_callback,
            preflight_callback=self._preflight,
            notify_conflict_callback=self._conflict,
            auth_blocked=self._auth_blocked,
            notify_error_callback=self._on_notify_error,
            notify_waiting_callback=self._on_notify_waiting,
            notify_still_waiting_callback=self._on_notify_still_waiting,
            notify_missed_callback=self._on_notify_missed,
            notify_auth_failed_callback=self._on_notify_auth_failed,
            on_auth_failed_alert=self._on_auth_failed_alert,
        )
        self.scheduler.start()
        self.refresh_lesson_list()
        self._drain_events()

        # Bind window close event
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ── Thread-Safe UI Helpers ───────────────────────────────────────────────

    def ui_call(self, func, *args, **kwargs) -> None:
        """Schedules a function to run on the Tkinter main thread."""
        self._events.put((func, args, kwargs))

    def _drain_events(self) -> None:
        while not self._closing:
            try:
                func, args, kwargs = self._events.get_nowait()
            except queue.Empty:
                self.root.after(100, self._drain_events)
                return
            try:
                func(*args, **kwargs)
            except Exception:
                logger.exception("UI callback failed")

    def show_info(self, title: str, message: str) -> None:
        self.ui_call(messagebox.showinfo, title, message)

    def show_warning(self, title: str, message: str) -> None:
        self.ui_call(messagebox.showwarning, title, message)

    def show_error(self, title: str, message: str) -> None:
        self.ui_call(messagebox.showerror, title, message)

    # ── UI Construction ──────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        body = ttk.Frame(self.root, padding=(18, 14))
        body.pack(fill="both", expand=True)

        login = ttk.Frame(body)
        login.pack(fill="x")
        login.columnconfigure(1, weight=2)
        login.columnconfigure(3, weight=1)
        ttk.Label(login, text="Okul e-postası").grid(row=0, column=0)
        self.username_entry = ttk.Entry(login, width=24)
        self.username_entry.grid(row=0, column=1, padx=(8, 14), sticky="ew")
        ttk.Label(login, text="Şifre").grid(row=0, column=2)
        self.password_entry = ttk.Entry(login, show="*", width=15)
        self.password_entry.grid(row=0, column=3, padx=8, sticky="ew")
        ttk.Button(login, text="Bilgileri Kaydet", command=self.save_user_credentials).grid(row=0, column=4)
        ttk.Separator(body).pack(fill="x", pady=12)

        self.status_label = ttk.Label(body, text="Otomasyon hazırlanıyor", wraplength=640, justify="left")
        self.status_label.pack(fill="x", pady=(0, 10))
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Label(actions, text="Ders programı", font="TkHeadingFont").pack(side="left")
        for label, command in (("Şimdi Derse Gir", self.handle_manual_join),
                               ("Derslerimi Getir (API)", self.open_course_selector)):
            ttk.Button(actions, text=label, command=command).pack(side="right", padx=(5, 0))

        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        self.lessons = ttk.Treeview(table, columns=("name", "day", "time", "repeat"),
                                    show="headings", height=9, selectmode="browse")
        for key, label, width in (("name", "Ders", 240), ("day", "Gün / tarih", 118),
                                  ("time", "Saat", 110), ("repeat", "Tekrar", 156)):
            self.lessons.heading(key, text=label, anchor="w")
            self.lessons.column(key, width=width, anchor="w", stretch=key == "name")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.lessons.yview)
        self.lessons.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.lessons.pack(fill="both", expand=True)
        self.lessons.bind("<<TreeviewSelect>>", self._selection_changed)
        self.lesson_mapping = {}

        edit = ttk.Frame(body)
        edit.pack(fill="x", pady=(6, 10))
        self.delete_button = ttk.Button(edit, text="Seçili Dersi Sil", command=self.delete_selected_lesson)
        self.delete_button.pack(side="left")
        self.delete_button.state(["disabled"])

        ttk.Separator(body).pack(fill="x", pady=(0, 8))
        options = ttk.Frame(body)
        options.pack(fill="x")
        self.awake_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="Ders sırasında uykuya geçmeyi önle", variable=self.awake_var,
                        command=self._toggle_awake).pack(side="left")
        ttk.Button(options, text="Bildirim Ayarları", command=self.open_settings_window).pack(side="right")
        self.rehearse_button = ttk.Button(options, text="Çevrimdışı Prova", command=self.rehearse)
        self.rehearse_button.pack(side="right", padx=6)

    def _toggle_awake(self):
        self.scheduler.keep_awake = self.awake_var.get()

    def rehearse(self):
        self.rehearse_button.state(["disabled"])

        def finish(ok, message):
            self.rehearse_button.state(["!disabled"])
            (self.show_info if ok else self.show_warning)("Çevrimdışı prova", message)

        def worker():
            try:
                self.ui_call(finish, *run_rehearsal())
            except Exception:
                self.ui_call(finish, False, "Prova tamamlanamadı.")

        threading.Thread(target=worker, daemon=True).start()

    # ── Credentials ──────────────────────────────────────────────────────────

    def _load_saved_credentials(self) -> None:
        username, password, self.webhook_url = load_credentials()
        self.telegram = load_telegram()
        if username:
            self.username_entry.delete(0, tk.END)
            self.username_entry.insert(0, username)
        if password:
            self.password_entry.delete(0, tk.END)
            self.password_entry.insert(0, password)

        if username and password:
            self.session_manager = YTUSessionManager(username, password)

    def save_user_credentials(self) -> None:
        username = self.username_entry.get().strip()
        password = self.password_entry.get()

        if not username or not password:
            self.show_warning("Uyarı", "Kullanıcı adı ve şifre boş olamaz!")
            return

        if self._saving:
            return
        self._saving = True
        session = self.session_manager

        def worker():
            try:
                saved = save_credentials(username=username, password=password)
                if session is None:
                    updated = YTUSessionManager(username, password)
                else:
                    session.update_credentials(username, password)
                    session.reset_auth_lockout()
                    updated = session
                self.ui_call(self._save_finished, updated, saved)
            except Exception:
                self.ui_call(self._save_finished, None, False)

        threading.Thread(target=worker, daemon=True).start()

    def _save_finished(self, session: Optional[YTUSessionManager], saved: bool) -> None:
        self._saving = False
        if session is None:
            self.show_error("Hata", "Giriş bilgileri güncellenemedi.")
            return
        self.session_manager = session
        self._last_launch = ""
        self._update_status()
        if saved:
            self.show_info("Bilgi", "Bilgiler kaydedildi. Oturum ilk istekte doğrulanacak.")
        else:
            self.show_warning("Kayıt tamamlanamadı", "Güvenli kayıt yapılamadı. Girdiğiniz bilgiler "
                              "bu oturumda kullanılacak. Sistem parola kasasını kontrol edin.")

    def _auth_blocked(self) -> bool:
        return self._saving or bool(self.session_manager and (
            self.session_manager.auth_failed or self.session_manager.last_error == "LOGIN_UNCONFIRMED"
        ))

    def _saved_session(self) -> Optional[YTUSessionManager]:
        if self._saving:
            self.show_info("Bilgi", "Giriş bilgileri kaydediliyor. Lütfen bekleyin.")
            return None
        session = self.session_manager
        if not session or (self.username_entry.get().strip(), self.password_entry.get()) != (
                session.username, session.password):
            self.show_warning("Bilgiler kaydedilmedi", "Önce Bilgileri Kaydet düğmesine basın.")
            return None
        return session

    @property
    def _channels(self) -> Channels:
        return Channels(self.webhook_url, *self.telegram)

    # ── Settings Window ──────────────────────────────────────────────────────

    def open_settings_window(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Bildirim Ayarları")
        window.resizable(False, False)
        window.transient(self.root)
        window.grab_set()
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Birini veya ikisini birden kullanabilirsiniz. Bir kanalı kapatmak için "
                  "alanlarını boşaltıp kaydedin.", wraplength=500).pack(anchor="w", pady=(0, 10))

        def section(title, help_text, labels, values):
            frame = ttk.LabelFrame(body, text=title, padding=12)
            frame.pack(fill="x", pady=(0, 12))
            frame.columnconfigure(1, weight=1)
            ttk.Label(frame, text=help_text, wraplength=470, justify="left").grid(
                row=0, columnspan=2, sticky="w", pady=(0, 8))
            entries = []
            for row, (label, value, hidden) in enumerate(zip(labels, values, (True, False)), 1):
                ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
                entry = ttk.Entry(frame, width=44, show="*" if hidden else "")
                entry.insert(0, value)
                entry.grid(row=row, column=1, sticky="ew", pady=3)
                entries.append(entry)
            buttons = ttk.Frame(frame)
            buttons.grid(row=len(labels) + 1, column=1, sticky="e", pady=(6, 0))
            return entries, buttons

        (url_entry,), discord_buttons = section(
            "Discord", "Kanal ayarları › Entegrasyonlar bölümünden aldığınız webhook adresini yapıştırın.",
            ("Webhook URL",), (self.webhook_url,))
        (token_entry, chat_entry), telegram_buttons = section(
            "Telegram", "1. Telegram'da @BotFather'a /newbot yazın ve verdiği token'ı yapıştırın.\n"
            "2. Oluşturduğunuz botu açıp Başlat'a basın.\n"
            "3. Sohbeti Bul düğmesine basın, ardından test edip kaydedin.",
            ("Bot token", "Sohbet ID"), self.telegram)

        def run(button, work, done):
            """Do network work off the Tk thread; ignore the answer if the window was closed."""
            def finish(result):
                if window.winfo_exists():
                    button.state(["!disabled"])
                    done(result)

            button.state(["disabled"])
            threading.Thread(target=lambda: self.ui_call(finish, work()), daemon=True).start()

        def test_discord():
            url = url_entry.get().strip()
            if not url:
                messagebox.showwarning("Discord", "Webhook URL'i girin.", parent=window)
                return
            run(discord_test, lambda: test_webhook(url), lambda ok: show_test(
                "Discord", "" if ok else "Webhook testi başarısız. Adresi kontrol edin."))

        def show_test(channel, error):
            if error:
                messagebox.showerror(channel, error, parent=window)
            else:
                messagebox.showinfo(channel, "Test bildirimi gönderildi.", parent=window)

        def test_telegram():
            token, chat_id = token_entry.get().strip(), chat_entry.get().strip()
            if not token or not chat_id:
                messagebox.showwarning("Telegram", "Bot token ve Sohbet ID gerekli.", parent=window)
                return
            run(telegram_test, lambda: send_message(token, chat_id, "✅ YILDIZ Ders Otomasyonu bağlandı."),
                lambda error: show_test("Telegram", error))

        def find():
            token = token_entry.get().strip()

            def done(result):
                chat_id, name, error = result
                if error:
                    messagebox.showwarning("Telegram", error, parent=window)
                elif token_entry.get().strip() == token and messagebox.askyesno(
                        "Telegram", f"Bildirimler {name} hesabına gönderilsin mi?", parent=window):
                    chat_entry.delete(0, tk.END)
                    chat_entry.insert(0, chat_id)

            run(find_button, lambda: find_chat(token), done)

        def save():
            url = url_entry.get().strip()
            telegram = token_entry.get().strip(), chat_entry.get().strip()
            if any(telegram) and not (valid_token(telegram[0]) and telegram[1]):
                messagebox.showwarning("Telegram", "Geçerli bir bot token ve Sohbet ID girin ya da "
                                       "iki alanı da boş bırakın.", parent=window)
                return
            failed = []
            if url != self.webhook_url:
                if save_webhook_url(url):
                    self.webhook_url = url
                else:
                    failed.append("Discord")
            if telegram != self.telegram:
                if save_telegram(*telegram):
                    self.telegram = telegram
                else:
                    failed.append("Telegram")
            if failed:
                messagebox.showerror("Kayıt başarısız", f"{' ve '.join(failed)} ayarı kaydedilemedi. "
                                     "Sistem parola kasasını kontrol edin.", parent=window)
                return
            window.destroy()

        discord_test = ttk.Button(discord_buttons, text="Test Et", command=test_discord)
        discord_test.pack(side="left")
        find_button = ttk.Button(telegram_buttons, text="Sohbeti Bul", command=find)
        find_button.pack(side="left", padx=(0, 6))
        telegram_test = ttk.Button(telegram_buttons, text="Test Et", command=test_telegram)
        telegram_test.pack(side="left")
        ttk.Button(body, text="Kaydet", command=save).pack(side="right")
        ttk.Button(body, text="İptal", command=window.destroy).pack(side="right", padx=6)

    # ── Lesson Management ────────────────────────────────────────────────────

    def refresh_lesson_list(self) -> None:
        self.lessons.delete(*self.lessons.get_children())
        self.lesson_mapping.clear()
        schedule = load_schedule()
        now = datetime.datetime.now()
        self._list_date = now.date()
        for day in DAYS_CANONICAL:
            for index, item in enumerate(schedule.get(day, [])):
                when = DAY_TR_NAMES[day]
                repeat = "Haftalık"
                if item.get("date"):
                    date = datetime.date.fromisoformat(item["date"])
                    when = date.strftime("%d.%m.%Y")
                    repeat = "Tek sefer" if date >= now.date() else "Geçti"
                hour = item["hour"] + ("–" + item["end_time"] if item.get("end_time") else "")
                row = self.lessons.insert("", "end", values=(item["desc"], when, hour, repeat))
                self.lesson_mapping[row] = day, index, item
        self._selection_changed()
        self._update_status()

    def _selection(self):
        selected = self.lessons.selection()
        return self.lesson_mapping.get(selected[0]) if selected else None

    def _selection_changed(self, event=None):
        self.delete_button.state(["!disabled" if self._selection() else "disabled"])

    def _update_status(self) -> None:
        """Periodic status indicator update running on Tk main thread."""
        now = datetime.datetime.now()
        if self._list_date != now.date():
            self.refresh_lesson_list()
            return
        if self._status_after_id:
            try:
                self.root.after_cancel(self._status_after_id)
            except Exception:
                pass
            self._status_after_id = None

        try:
            is_active = bool(self.scheduler and self.scheduler.is_running)
            status_prefix = "● Otomasyon açık" if is_active else "○ Otomasyon durdu"
            if self._saving:
                status_prefix = "Bilgiler kaydediliyor"
            elif self._auth_blocked():
                status_prefix = "Giriş kontrolü gerekli · Otomasyon duraklatıldı"
            elif not self.session_manager:
                status_prefix = "Giriş bilgileri gerekli"

            next_lesson = self.scheduler.get_next_lesson() if self.scheduler else None
            if not next_lesson:
                status_text = f"{status_prefix} · Yaklaşan ders yok"
            else:
                desc = next_lesson.get("desc", "")
                hour = next_lesson.get("hour", "")
                if next_lesson.get("end_time"):
                    hour += "–" + next_lesson["end_time"]
                day_label = next_lesson.get("day_label", "")
                is_now = next_lesson.get("is_now", False)
                delta_sec = next_lesson.get("delta_seconds", 0)

                if is_now:
                    detail = f"Takip aralığı: {desc} · {hour}"
                else:
                    time_str = format_delta_time(delta_sec)
                    if day_label == "bugün":
                        detail = f"Sıradaki: {desc} · {hour} ({time_str})"
                    elif day_label == "yarın":
                        detail = f"Sıradaki: {desc} · yarın {hour} ({time_str})"
                    else:
                        detail = f"Sıradaki: {desc} · {day_label} {hour} ({time_str})"

                status_text = f"{status_prefix} · {detail}"

            if hasattr(self, "status_label"):
                if self._last_launch:
                    status_text += "\n" + self._last_launch
                self.status_label.config(text=status_text)
        except Exception as e:
            logger.debug(f"Status update error: {e}")
        finally:
            self._status_after_id = self.root.after(30000, self._update_status)

    def delete_selected_lesson(self) -> None:
        selected = self._selection()
        if not selected:
            return
        day, idx, lesson = selected
        if not messagebox.askyesno("Dersi sil", f"{lesson['desc']} · {lesson['hour']} kaydı silinsin mi?"):
            return
        try:
            if not store_delete_lesson(day, idx, expected=lesson):
                self.show_warning("Ders değişti", "Güncel listeden tekrar seçin.")
        except (OSError, ValueError):
            self.show_error("Silinemedi", "Ders programını kontrol edin.")
        self.refresh_lesson_list()

    # ── Course Selector (LMS API) ────────────────────────────────────────────

    def open_course_selector(self) -> None:
        session = self._saved_session()
        if not session:
            return

        # Progress window on main thread
        progress_window = tk.Toplevel(self.root)
        progress_window.title("Dersler Yükleniyor...")
        progress_window.geometry("300x100")
        progress_window.transient(self.root)
        progress_window.grab_set()

        progress_label = tk.Label(progress_window, text="Dersler API'den çekiliyor...\nLütfen bekleyin.")
        progress_label.pack(expand=True)

        def on_done(courses, error):
            progress_window.destroy()
            if not courses:
                messagebox.showwarning("Dersler alınamadı", ERROR_MESSAGES.get(error, "Ders bulunamadı."))
            else:
                self._show_course_selection_dialog(courses)

        def fetch_worker():
            try:
                courses = session.get_courses_safe()
                self.ui_call(on_done, courses, session.last_error)
            except Exception:
                self.ui_call(on_done, [], "SERVER")

        threading.Thread(target=fetch_worker, daemon=True).start()

    def _show_course_selection_dialog(self, courses: List[Dict]) -> None:
        selector_window = tk.Toplevel(self.root)
        selector_window.title("Ders Seçimi - YILDIZ")
        selector_window.geometry("700x450")
        selector_window.transient(self.root)
        selector_window.grab_set()

        tk.Label(
            selector_window,
            text="Otomatik katılmak istediğiniz dersleri seçin:",
            font=("Arial", 11, "bold")
        ).pack(pady=10)

        # Scrollable container
        canvas = tk.Canvas(selector_window)
        scrollbar = tk.Scrollbar(selector_window, orient="vertical", command=canvas.yview)
        scrollable_frame = tk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True, padx=10)
        scrollbar.pack(side="right", fill="y")

        course_vars: Dict[str, Tuple[tk.BooleanVar, Dict]] = {}

        for course in courses:
            var = tk.BooleanVar(value=False)
            frame = tk.Frame(scrollable_frame)
            frame.pack(fill="x", pady=2)

            cb = tk.Checkbutton(frame, variable=var, anchor="w")
            cb.pack(side="left")

            label_text = course['name']
            if course.get('code'):
                label_text = f"[{course['code']}] {label_text}"
            if course.get('instructor'):
                label_text += f" ({course['instructor']})"

            tk.Label(frame, text=label_text, anchor="w", wraplength=550).pack(side="left", fill="x")
            course_vars[course['no']] = (var, course)

        btn_frame = tk.Frame(selector_window)
        btn_frame.pack(pady=10)

        def on_add_selected():
            selected = [data for var, data in course_vars.values() if var.get()]
            if not selected:
                messagebox.showwarning("Uyarı", "Hiç ders seçilmedi!")
                return

            selector_window.destroy()
            self._fetch_and_add_schedules_async(selected)

        ttk.Button(btn_frame, text="Seçilenleri Ekle", command=on_add_selected, width=15).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="İptal", command=selector_window.destroy, width=15).pack(side="left", padx=5)

    def _fetch_and_add_schedules_async(self, selected_courses: List[Dict]) -> None:
        session = self._saved_session()
        if not session:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Ders saatlerini onayla")
        dialog.transient(self.root)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        status = ttk.Label(body, text="Ders saatleri LMS'den alınıyor…")
        status.pack(anchor="w", pady=(0, 10))
        summary = ScrolledText(body, wrap="word", height=14, width=60, font="TkDefaultFont",
                               state="disabled", padx=8, pady=8)
        summary.pack(fill="both", expand=True)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Kapat", command=dialog.destroy).pack(side="left")

        def finish(preview):
            if not dialog.winfo_exists():
                return
            if preview is None:
                dialog.destroy()
                self.show_error("Ders saatleri alınamadı", "LMS ve yerel programı kontrol edin. Kayıtlar değişmedi.")
                return
            status.config(text="Yalnızca onayladığınızda program güncellenecek." if preview.changed
                          else "Kontrol tamamlandı.")
            summary.config(state="normal")
            summary.insert("1.0", preview.summary)
            summary.config(state="disabled")
            if preview.changed:
                def apply():
                    dialog.destroy()
                    self._apply_preview(preview)
                ttk.Button(buttons, text="Değişiklikleri uygula", command=apply).pack(side="right")

        def worker():
            try:
                self.ui_call(finish, preview_schedules(session, selected_courses))
            except Exception:
                logger.exception("Could not preview schedules")
                self.ui_call(finish, None)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_preview(self, preview):
        try:
            result = apply_schedule_preview(preview)
        except (OSError, ValueError):
            self.show_error("Güncelleme başarısız", "Program değişmiş veya yazılamıyor. Derslerinizi yeniden getirin.")
        else:
            self.show_info("Ders programı", result)
        self.refresh_lesson_list()

    def _preflight(self, lesson):
        try:
            ready, message = check_readiness(self.session_manager, lesson)
        except Exception:
            ready, message = False, "Ders öncesi kontrol tamamlanamadı."
        if self._closing:
            return
        self.ui_call(self._display_result, lesson["desc"], "Ön kontrol · " + message)
        if not ready:
            send_notification(self._channels, "Ders öncesi kontrol", message, COLOR_WARNING,
                              lesson["desc"], lesson["hour"])

    def _conflict(self, lesson, priority):
        message = (f"{priority['desc']} öncelikli. Dersinizin süresi içinde öncelik kalkarsa tekrar denenecek. "
                   "Elle açmak için listeden dersi seçin.")
        self.ui_call(self._display_result, lesson["desc"], message)
        send_notification(self._channels, "Ders çakışması", message, COLOR_WARNING,
                          lesson["desc"], lesson["hour"])

    # ── Automation Logic ─────────────────────────────────────────────────────

    def handle_manual_join(self) -> None:
        candidates = manual_candidates(load_schedule(), datetime.datetime.now())
        if not candidates:
            self.show_warning("Uyarı", "Uygun ders yok. Manuel açma, başlangıçtan 15 dakika önce "
                              "etkinleşir ve ders bitince kapanır. Bitiş bilinmiyorsa süre 60 dakikadır.")
            return
        if not self._saved_session():
            return

        if len(candidates) > 1:
            selected = self._selection()
            candidates = [(date, item) for date, item in candidates if selected and item == selected[2]]
            if len(candidates) != 1:
                self.show_warning("Ders seçin", "Birden fazla uygun ders var. Açmak istediğiniz dersi listeden seçin.")
                return
            if not messagebox.askyesno("Ders seçimi", f"{candidates[0][1]['desc']} açılsın mı?"):
                return

        start, entry = candidates[0]
        name = entry["desc"]

        def finish(result):
            if result.status == "ALREADY":
                if messagebox.askyesno("Tekrar aç", f"{name} için açma isteği gönderildi. Tekrar açılsın mı?"):
                    threading.Thread(target=worker, args=(True,), daemon=True).start()
            elif result.success:
                self.show_info(name, result.message)
            else:
                self.show_warning(name, result.message)

        def worker(reopen=False):
            result = self.scheduler.attempt(entry, start, reopen=reopen)
            self.ui_call(finish, result)

        threading.Thread(target=worker, daemon=True).start()

    def _scheduler_join_callback(self, lesson: Dict) -> JoinResult:
        """Run on a worker with the saved session, never read Tk fields here."""
        result = launch_lesson(self.session_manager, lesson, datetime.datetime.now())
        self.ui_call(self._display_result, lesson["desc"], result.message)
        if result.success:
            try:
                notify_launch_requested(self._channels, lesson["desc"], lesson["hour"], result.message)
            except Exception:
                logger.warning("Could not queue launch notification")
        return result

    def _display_result(self, name: str, message: str) -> None:
        self._last_launch = f"Son işlem · {name} · {message}"
        self._update_status()

    def _on_notify_error(self, course_name: str, hour: str, reason: str) -> None:
        notify_lesson_failed(self._channels, course_name, reason, hour)

    def _on_notify_waiting(self, course_name: str, hour: str) -> None:
        notify_waiting_for_link(self._channels, course_name, hour)

    def _on_notify_still_waiting(self, course_name: str, hour: str, minutes_elapsed: int) -> None:
        notify_still_waiting_for_link(self._channels, course_name, hour, minutes_elapsed)

    def _on_notify_missed(self, course_name: str, hour: str, reason: str) -> None:
        notify_lesson_missed(self._channels, course_name, hour, reason)

    def _on_notify_auth_failed(self, course_name: str, hour: str) -> None:
        notify_auth_failed(self._channels, course_name, hour)

    def _on_auth_failed_alert(self) -> None:
        self.show_error(
            "Giriş Başarısız (Hesap Koruması)",
            "Giriş bilgileri doğrulanamadı.\n\n"
            "Üniversite hesabınızın kilitlenmesini önlemek için otomatik denemeler durduruldu.\n"
            "Lütfen bilgilerinizi kontrol edip 'Bilgileri Kaydet' butonuyla güncelleyin."
        )

    def on_close(self) -> None:
        """Gracefully shuts down scheduler, cancels status timers, and closes UI."""
        self._closing = True
        logger.info("Application closing...")
        if self._status_after_id:
            try:
                self.root.after_cancel(self._status_after_id)
            except Exception:
                pass
            self._status_after_id = None
        try:
            self.scheduler.stop()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    setup_logging()
    root = tk.Tk()
    app = AutomationApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
