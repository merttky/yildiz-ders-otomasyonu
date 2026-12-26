"""
YILDIZ Ders Otomasyonu - Main GUI & Application
v2.6 - Selenium-free, Lightweight & Thread-Safe
"""
from __future__ import annotations

import datetime
import logging
import queue
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk
import requests

import ui_theme as ui
from app_data import (
    acquire_single_instance, load_settings, prepare, request_show, save_settings, take_show_request,
)
from automation_service import (
    ERROR_MESSAGES, apply_schedule_preview, launch_lesson, preview_schedules,
)
from readiness import check_readiness, run_rehearsal, zoom_installed
from config import (
    APP_NAME,
    APP_VERSION,
    BASE_DIR,
    DATA_DIR,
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
from tray import Tray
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
    if hours >= 24:
        return f"{hours // 24} gün" + (f" {hours % 24} sa" if hours % 24 else "")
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
    _username = ""
    _password = ""
    _account_window = None
    telegram: Tuple[str, str] = ("", "")
    tray: Optional[Tray] = None

    def __init__(self, root: ctk.CTk):
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.minsize(620, 500)
        ui.place_main_window(root, 760, 640)

        # Thread-safe session manager
        self.session_manager: Optional[YTUSessionManager] = None
        self._events = queue.SimpleQueue()
        self._last_launch = ""
        self._closing = False
        self._saving = False
        self._status_after_id: Optional[str] = None
        self._settings = load_settings(DATA_DIR)
        self._last_seen = self._saved_last_seen()
        self._missed: List[Tuple[datetime.date, Dict]] = []

        # Build UI layout
        ui.setup(root)
        ui.set_icon(root)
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
        self._toggle_awake()
        self.tray = Tray(lambda: self.ui_call(self.show_window), lambda: self.ui_call(self.quit))
        self.scheduler.start()
        self.refresh_lesson_list()
        self._drain_events()

        # Closing the window keeps the automation running; quitting is a separate action.
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if sys.platform == "darwin":
            self.root.createcommand("::tk::mac::ReopenApplication", self.show_window)
            self.root.createcommand("::tk::mac::Quit", lambda: self.root.after(0, self.quit))
        take_show_request(DATA_DIR)
        self._watch_show_request()

    def _set_setting(self, key: str, value) -> None:
        if self._settings.get(key) != value:
            self._settings[key] = value
            save_settings(DATA_DIR, self._settings)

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
        self.root.configure(fg_color=ui.BACKGROUND)
        body = ctk.CTkFrame(self.root, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=16)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(5, weight=1)

        top = ctk.CTkFrame(body, fg_color="transparent")
        top.grid(row=0, sticky="ew", pady=(0, 12))
        self.state_dot = ui.label(top, "●", 12)
        self.state_dot.pack(side="left", padx=(2, 7))
        self.state_label = ui.label(top, "Otomasyon hazırlanıyor", weight="bold")
        self.state_label.pack(side="left")
        ui.button(top, "Bildirimler", self.open_settings_window, "quiet").pack(side="right")
        ui.button(top, "Hesap", self.open_account_window, "quiet").pack(side="right", padx=4)

        hero = ctk.CTkFrame(body, fg_color=ui.BRAND)
        hero.grid(row=1, sticky="ew")
        hero.grid_columnconfigure(0, weight=1)
        self.hero_eyebrow = ui.label(hero, size=14, color=ui.ON_BRAND)
        self.hero_eyebrow.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 0))
        self.hero_title = ui.label(hero, size=23, weight="bold", color=ui.ON_BRAND)
        self.hero_title.grid(row=1, column=0, sticky="ew", padx=20, pady=2)
        self.hero_detail = ui.label(hero, size=14, color=ui.ON_BRAND_MUTED)
        self.hero_detail.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        self.hero_button = ui.button(hero, "Derse Gir", self.handle_manual_join, "on_brand")
        self.hero_button.configure(height=42, width=132)
        self.hero_button.grid(row=0, rowspan=3, column=1, padx=(0, 20))

        def wrap_hero(event):
            width = hero.winfo_width() / hero._get_widget_scaling() - 212
            for item in (self.hero_eyebrow, self.hero_title, self.hero_detail):
                item.configure(wraplength=max(160, width))
        hero.bind("<Configure>", wrap_hero)

        self.activity_label = ui.label(body, size=12, color=ui.MUTED, wraplength=560)
        self.activity_label.grid(row=2, sticky="ew", padx=4, pady=(8, 0))
        self.activity_label.grid_remove()

        self.notice = ctk.CTkFrame(body)
        self.notice.grid(row=3, sticky="ew", pady=(12, 0))
        self.notice.grid_columnconfigure(0, weight=1)
        self.notice_label = ui.label(self.notice, color=ui.WARNING, wraplength=520)
        self.notice_label.grid(row=0, column=0, sticky="ew", padx=16, pady=10)
        ui.button(self.notice, "Tamam", self._dismiss_missed).grid(row=0, column=1, padx=12, pady=10)
        self.notice.grid_remove()

        heading = ctk.CTkFrame(body, fg_color="transparent")
        heading.grid(row=4, sticky="ew", pady=(16, 8))
        ui.label(heading, "Ders programı", 16, "bold").pack(side="left", padx=2)
        ui.button(heading, "Derslerimi Getir", self.open_course_selector).pack(side="right")

        self.lessons = ui.ScrollList(body)
        self.lessons.grid(row=5, sticky="nsew")
        self.lessons.grid_columnconfigure(0, weight=1)

        bottom = ctk.CTkFrame(body, fg_color="transparent")
        bottom.grid(row=6, sticky="ew", pady=(12, 0))
        self.awake_var = tk.BooleanVar(value=self._settings.get("keep_awake") is True)
        ctk.CTkSwitch(bottom, text="Ders sırasında bilgisayar uyumasın", variable=self.awake_var, onvalue=True,
                      offvalue=False, command=self._toggle_awake).pack(side="left", padx=2)
        ui.button(bottom, "Çıkış", self._confirm_quit, "quiet").pack(side="right")
        self.rehearse_button = ui.button(bottom, "Çevrimdışı Prova", self.rehearse, "quiet")
        self.rehearse_button.pack(side="right")

    def _toggle_awake(self):
        self.scheduler.keep_awake = self.awake_var.get()
        self._set_setting("keep_awake", self.scheduler.keep_awake)

    def rehearse(self):
        ui.set_enabled(self.rehearse_button, False)

        def finish(ok, message):
            ui.set_enabled(self.rehearse_button, True)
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
        self._username, self._password = username, password
        if username and password:
            self.session_manager = YTUSessionManager(username, password)

    def open_account_window(self) -> None:
        window = self._account_window = ui.dialog(self.root, "Hesap")
        body = ctk.CTkFrame(window, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=20)
        ui.label(body, "YTÜ Online girişi", 17, "bold").pack(fill="x")
        ui.label(body, "Derslerinizi almak ve otomatik girmek için kullanılır.\n"
                 "Parolanız bilgisayarınızın parola kasasında saklanır.", color=ui.MUTED).pack(fill="x", pady=(2, 14))
        session = self.session_manager
        entries = []
        for title, value, hidden in (
                ("Okul e-postası", session.username if session else self._username, False),
                ("Şifre", session.password if session else self._password, True)):
            ui.label(body, title).pack(fill="x")
            entry = ctk.CTkEntry(body, width=360, height=36, show="•" if hidden else "")
            entry.insert(0, value or "")
            entry.pack(fill="x", pady=(2, 12))
            entry.bind("<Return>", lambda event: self.save_user_credentials())
            entries.append(entry)
        self.username_entry, self.password_entry = entries
        self.account_error = ui.label(body, color=ui.DANGER, wraplength=360)
        self.account_save = ui.button(body, "Giriş Yap ve Kaydet", self.save_user_credentials, "primary")
        self.account_save.pack(side="right", pady=(6, 0))
        ui.button(body, "İptal", window.destroy).pack(side="right", padx=8, pady=(6, 0))
        entries[1 if entries[0].get() else 0].focus_set()

    def save_user_credentials(self) -> None:
        username = self.username_entry.get().strip()
        password = self.password_entry.get()

        if not username or not password:
            self.show_warning("Uyarı", "Kullanıcı adı ve şifre boş olamaz!")
            return

        if self._saving:
            return
        self._set_checking(True)

        def worker():
            # Keep using the current session until the new login is known to be good.
            session = YTUSessionManager(username, password, use_cache=False)
            code = "" if session.ensure_logged_in() else session.last_error or "SERVER"
            self.ui_call(self._login_checked, session, code)

        threading.Thread(target=worker, daemon=True).start()

    def _account_open(self) -> bool:
        return bool(self._account_window and self._account_window.winfo_exists())

    def _set_checking(self, checking: bool, error: str = "") -> None:
        self._saving = checking
        if self._account_open():
            self.account_save.configure(text="Kontrol ediliyor…" if checking else "Giriş Yap ve Kaydet")
            ui.set_enabled(self.account_save, not checking)
            self.account_error.configure(text=error)
            if error:
                self.account_error.pack(fill="x", before=self.account_save)
            else:
                self.account_error.pack_forget()
        elif error:
            self.show_error("Giriş yapılamadı", error)
        self._update_status()

    def _login_checked(self, session: YTUSessionManager, code: str) -> None:
        if code == "AUTH_FAILED":
            self._set_checking(False, "LMS girişi reddetti. E-posta ve şifrenizi kontrol edin.")
            return
        if code.startswith("LOGIN_") and not messagebox.askyesno(
                "Giriş doğrulanamadı", "LMS girişi onaylamadı. E-posta veya şifre yanlış olabilir.\n\n"
                "Yine de kaydedilsin mi?"):
            self._set_checking(False, "Giriş doğrulanamadı. Bilgiler kaydedilmedi.")
            return

        def worker():
            try:
                saved = save_credentials(username=session.username, password=session.password)
            except Exception:
                saved = False
            self.ui_call(self._save_finished, session, code, saved)

        threading.Thread(target=worker, daemon=True).start()

    def _save_finished(self, session: YTUSessionManager, code: str, saved: bool) -> None:
        self.session_manager = session
        self._last_launch = ""
        if self._account_open():
            self._account_window.destroy()
        self._account_window = None
        self._set_checking(False)
        first_setup = not code and not load_schedule()
        if not saved:
            self.show_warning("Kayıt tamamlanamadı", "Güvenli kayıt yapılamadı. Girdiğiniz bilgiler "
                              "bu oturumda kullanılacak. Sistem parola kasasını kontrol edin.")
        elif code:
            self.show_warning("Giriş denenemedi", f"{ERROR_MESSAGES.get(code, 'LMS yanıt vermedi.')}\n\n"
                              "Bilgileriniz kaydedildi. Giriş dersten önce yeniden denenecek.")
        elif not first_setup:
            self.show_info("Bilgi", "Giriş başarılı. Bilgileriniz kaydedildi.")
        if first_setup:
            self.ui_call(self.open_course_selector)

    def _auth_blocked(self) -> bool:
        return bool(self.session_manager and (
            self.session_manager.auth_failed or self.session_manager.last_error == "LOGIN_UNCONFIRMED"
        ))

    def _saved_session(self) -> Optional[YTUSessionManager]:
        if self._saving:
            self.show_info("Bilgi", "Giriş bilgileri kontrol ediliyor. Lütfen bekleyin.")
            return None
        session = self.session_manager
        if not session:
            self.open_account_window()
            return None
        return session

    @property
    def _channels(self) -> Channels:
        return Channels(self.webhook_url, *self.telegram)

    # ── Settings Window ──────────────────────────────────────────────────────

    def open_settings_window(self) -> None:
        window = ui.dialog(self.root, "Bildirim Ayarları")
        body = ctk.CTkFrame(window, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=18)
        ui.label(body, "Birini veya ikisini birden kullanabilirsiniz. Bir kanalı kapatmak için "
                 "alanlarını boşaltıp kaydedin.", color=ui.MUTED, wraplength=500).pack(fill="x", pady=(0, 12))

        def section(title, help_text, labels, values):
            card = ctk.CTkFrame(body)
            card.pack(fill="x", pady=(0, 12))
            frame = ctk.CTkFrame(card, fg_color="transparent")
            frame.pack(fill="x", padx=16, pady=14)
            frame.grid_columnconfigure(1, weight=1)
            ui.label(frame, title, 15, "bold").grid(row=0, columnspan=2, sticky="w")
            ui.label(frame, help_text, color=ui.MUTED, wraplength=460).grid(
                row=1, columnspan=2, sticky="w", pady=(2, 10))
            entries = []
            for row, (label, value, hidden) in enumerate(zip(labels, values, (True, False)), 2):
                ui.label(frame, label).grid(row=row, column=0, sticky="w", padx=(0, 12))
                entry = ctk.CTkEntry(frame, width=360, height=34, show="•" if hidden else "")
                entry.insert(0, value)
                entry.grid(row=row, column=1, sticky="ew", pady=4)
                entries.append(entry)
            buttons = ctk.CTkFrame(frame, fg_color="transparent")
            buttons.grid(row=len(labels) + 2, column=1, sticky="e", pady=(8, 0))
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
                    ui.set_enabled(button, True)
                    done(result)

            ui.set_enabled(button, False)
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

        discord_test = ui.button(discord_buttons, "Test Et", test_discord)
        discord_test.pack(side="left")
        find_button = ui.button(telegram_buttons, "Sohbeti Bul", find)
        find_button.pack(side="left", padx=(0, 8))
        telegram_test = ui.button(telegram_buttons, "Test Et", test_telegram)
        telegram_test.pack(side="left")
        ui.button(body, "Kaydet", save, "primary").pack(side="right")
        ui.button(body, "İptal", window.destroy).pack(side="right", padx=8)

    # ── Lesson Management ────────────────────────────────────────────────────

    def refresh_lesson_list(self) -> None:
        self.lessons.clear()
        schedule = load_schedule()
        today = datetime.date.today()
        self._list_date = today
        for weekday, day in enumerate(DAYS_CANONICAL):
            entries = schedule.get(day, [])
            if not entries:
                continue
            is_today = weekday == today.weekday()
            ui.label(self.lessons, DAY_TR_NAMES[day] + (" · bugün" if is_today else ""), 12, "bold",
                     ui.ACCENT if is_today else ui.MUTED).grid(sticky="w", padx=10, pady=(10, 2))
            for index, lesson in enumerate(entries):
                self._lesson_row(day, index, lesson, today)
        if not self.lessons.winfo_children():
            ui.label(self.lessons, "Henüz ders eklenmedi.\nDerslerimi Getir ile LMS'deki derslerinizi seçin.",
                     color=ui.MUTED, justify="center", anchor="center").grid(sticky="ew", pady=44)
        self._update_status()

    def _lesson_row(self, day: str, index: int, lesson: Dict, today: datetime.date) -> None:
        row = ctk.CTkFrame(self.lessons, fg_color="transparent")
        row.grid(sticky="ew", padx=(10, 4), pady=1)
        row.grid_columnconfigure(1, weight=1)
        date = datetime.date.fromisoformat(lesson["date"]) if lesson.get("date") else None
        color = ui.MUTED if date and date < today else ui.TEXT
        hour = lesson["hour"] + ("–" + lesson["end_time"] if lesson.get("end_time") else "")
        ui.label(row, hour, width=100, color=color).grid(row=0, column=0, sticky="nw", pady=2)
        name = ui.label(row, lesson["desc"], 14, color=color)
        name.grid(row=0, column=1, sticky="ew", padx=8, pady=2)
        if date:
            text = f"{date:%d.%m.%Y} · " + ("geçti" if date < today else "tek sefer")
            ui.label(row, text, 12, color=ui.MUTED).grid(row=1, column=1, sticky="w", padx=8, pady=(0, 4))
        remove = ui.button(row, "Sil", lambda: self.delete_lesson(day, index, lesson), "danger")
        remove.configure(width=52, height=28)
        remove.grid(row=0, column=2, sticky="n", pady=2)
        self.lessons.wrap(name, 218)

    def _automation_state(self) -> Tuple[str, Tuple[str, str]]:
        if self._saving:
            return "Giriş kontrol ediliyor", ui.WARNING
        if self._auth_blocked():
            return "Otomasyon duraklatıldı", ui.DANGER
        if not self.session_manager:
            return "Giriş bekleniyor", ui.WARNING
        if self.scheduler.is_running:
            return "Otomasyon açık", ui.SUCCESS
        return "Otomasyon durdu", ui.DANGER

    def _hero(self) -> Tuple[str, str, str, str, object]:
        """The one thing that matters now: eyebrow, title, detail, button text and its command."""
        if self._auth_blocked() and not self._saving:
            return ("Giriş doğrulanamadı", "Hesap bilgilerinizi kontrol edin",
                    "Hesabınızın kilitlenmemesi için otomatik denemeler durdu.", "Hesabı Aç", self.open_account_window)
        if not self.session_manager and not self._saving:
            return ("Başlarken", "YTÜ hesabınızı ekleyin", "Otomasyon, giriş bilgilerinizle derslerinizi takip eder.",
                    "Hesap Ekle", self.open_account_window)
        lesson = self.scheduler.get_next_lesson()
        if not lesson:
            return ("Program boş", "Yaklaşan ders yok", "Derslerinizi LMS'den seçerek ekleyin.",
                    "Ders Ekle", self.open_course_selector)
        hour = lesson["hour"] + ("–" + lesson["end_time"] if lesson.get("end_time") else "")
        day = lesson.get("day_label", "")
        # Only promise automatic entry while the scheduler will really try it.
        if lesson.get("launch"):
            eyebrow = {"requested": "Derse giriş isteği Zoom'a gönderildi",
                       "uncertain": "Zoom yanıt vermedi, derse girip girmediğinizi kontrol edin",
                       "failed": "Zoom açılamadı, Derse Gir ile tekrar deneyin"}[lesson["launch"]]
        elif not self.scheduler.is_running:
            eyebrow = "Otomatik giriş durdu, uygulamayı yeniden başlatın"
        elif lesson.get("is_now"):
            eyebrow = "Ders bağlantısı bekleniyor, açılınca otomatik girilecek"
        else:
            eyebrow = f"{format_delta_time(lesson.get('delta_seconds', 0))} sonra derse otomatik girilecek"
        return eyebrow, lesson.get("desc", ""), f"{day[:1].upper()}{day[1:]} {hour}", "Derse Gir", self.handle_manual_join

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
            self._check_missed(now)
            state, color = self._automation_state()
            self.state_label.configure(text=state)
            self.state_dot.configure(text_color=color)
            eyebrow, title, detail, action, command = self._hero()
            self.hero_eyebrow.configure(text=eyebrow)
            self.hero_title.configure(text=title)
            self.hero_detail.configure(text=detail)
            self.hero_button.configure(text=action, command=command)
            if self.tray:
                self.tray.update(self._tray_status(state))
            self.activity_label.configure(text=self._last_launch)
            if self._last_launch:
                self.activity_label.grid()
            else:
                self.activity_label.grid_remove()
        except Exception as e:
            logger.debug(f"Status update error: {e}")
        finally:
            self._status_after_id = self.root.after(30000, self._update_status)

    def _tray_status(self, state: str) -> str:
        lesson = self.scheduler.get_next_lesson()
        if self._auth_blocked() or not self.session_manager or not self.scheduler.is_running or not lesson:
            return state
        return f"Sıradaki: {lesson['desc']} · {lesson['day_label']} {lesson['hour']}"

    # ── Missed lessons ───────────────────────────────────────────────────────

    def _saved_last_seen(self) -> datetime.datetime:
        now = datetime.datetime.now()
        try:
            return min(now, datetime.datetime.fromisoformat(self._settings["last_seen"]))
        except (KeyError, TypeError, ValueError):
            return now

    def _check_missed(self, now: datetime.datetime) -> None:
        """Runs every 30 seconds, so a long gap means the app was closed or the computer slept."""
        since, self._last_seen = self._last_seen, now
        self._missed += self.scheduler.missed_between(since, now)
        saved = self._settings.get("last_seen", "")
        if not saved or saved[:15] != now.isoformat()[:15]:  # Write at most every ten minutes.
            self._set_setting("last_seen", now.isoformat(timespec="seconds"))
        if self._missed:
            names = [f"{DAY_TR_NAMES[DAYS_CANONICAL[date.weekday()]]} {lesson['hour']} {lesson['desc']}"
                     for date, lesson in self._missed]
            extra = f" ve {len(names) - 3} ders daha" if len(names) > 3 else ""
            self.notice_label.configure(
                text=f"Girilemeyen ders: {', '.join(names[:3])}{extra}\n"
                     "Uygulama kapalıydı, bilgisayar uykudaydı veya giriş duraklatılmıştı.")
            self.notice.grid()

    def _dismiss_missed(self) -> None:
        self._missed = []
        self.notice.grid_remove()

    def delete_lesson(self, day: str, idx: int, lesson: Dict) -> None:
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

        progress = ui.dialog(self.root, "Dersler yükleniyor")
        ui.label(progress, "Dersleriniz LMS'den alınıyor…").pack(padx=28, pady=(24, 12))
        bar = ctk.CTkProgressBar(progress, width=280, mode="indeterminate")
        bar.pack(padx=28, pady=(0, 26))
        bar.start()

        def on_done(courses, error):
            if not progress.winfo_exists():
                return
            bar.stop()
            progress.destroy()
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
        window = ui.dialog(self.root, "Ders Seçimi", width=620, height=480)
        ui.label(window, "Otomatik girilecek dersleri seçin", 17, "bold").pack(fill="x", padx=20, pady=(18, 10))
        buttons = ctk.CTkFrame(window, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", padx=20, pady=16)
        listing = ui.ScrollList(window)
        listing.pack(fill="both", expand=True, padx=20)
        listing.grid_columnconfigure(1, weight=1)
        choices: List[Tuple[tk.BooleanVar, Dict]] = []

        def selected():
            return [course for var, course in choices if var.get()]

        def changed():
            count = len(selected())
            add_button.configure(text=f"Seçilenleri Ekle ({count})" if count else "Seçilenleri Ekle")
            ui.set_enabled(add_button, count > 0)

        def add():
            chosen = selected()
            window.destroy()
            self._fetch_and_add_schedules_async(chosen)

        add_button = ui.button(buttons, "Seçilenleri Ekle", add, "primary")
        add_button.pack(side="right")
        ui.button(buttons, "İptal", window.destroy).pack(side="right", padx=8)

        for row, course in enumerate(courses):
            var = tk.BooleanVar(value=False)
            box = ctk.CTkCheckBox(listing, text="", width=24, variable=var, onvalue=True, offvalue=False,
                                  command=changed)
            box.grid(row=row, column=0, sticky="n", padx=(10, 4), pady=8)
            text = course["name"]
            details = " · ".join(filter(None, (course.get("code"), course.get("instructor"))))
            name = ui.label(listing, text + (f"\n{details}" if details else ""))
            name.grid(row=row, column=1, sticky="ew", pady=8)
            name.bind("<Button-1>", lambda event, box=box: box.toggle())
            listing.wrap(name, 70)
            choices.append((var, course))
        changed()

    def _fetch_and_add_schedules_async(self, selected_courses: List[Dict]) -> None:
        session = self._saved_session()
        if not session:
            return
        dialog = ui.dialog(self.root, "Ders saatlerini onayla", width=560, height=420)
        body = ctk.CTkFrame(dialog, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=18)
        status = ui.label(body, "Ders saatleri LMS'den alınıyor…")
        status.pack(fill="x", pady=(0, 10))
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", pady=(12, 0))
        close_button = ui.button(buttons, "Kapat", dialog.destroy)
        close_button.pack(side="right")
        summary = ctk.CTkTextbox(body, wrap="word", font=ui.font(13), state="disabled")
        summary.pack(fill="both", expand=True)

        def repeat_choices(preview):
            """Ask instead of guessing: one date can be a make-up lesson or the first week of term."""
            if not preview.one_offs:
                return lambda: preview
            # Packed before the summary, so that the summary gives up space first.
            frame = ui.ScrollList(body, height=min(132, 44 * len(preview.one_offs)))
            frame.pack(side="bottom", fill="x", before=summary)
            frame.grid_columnconfigure(0, weight=1)
            ui.label(body, "LMS'de tek tarihi görünen dersler ne sıklıkta?", weight="bold").pack(
                side="bottom", fill="x", pady=(12, 6), before=summary)
            choices = []
            for day, lesson in preview.one_offs:
                name = ui.label(frame, f"{lesson['desc']} · {DAY_TR_NAMES[day]} {lesson['hour']}", wraplength=290)
                choice = ctk.CTkSegmentedButton(frame, values=["Her hafta", "Tek sefer"])
                choice.set("Tek sefer" if preview.has_weekly(lesson) else "Her hafta")
                name.grid(column=0, sticky="w", padx=(10, 0), pady=6)
                choice.grid(row=name.grid_info()["row"], column=1, sticky="e", padx=(8, 0))
                choices.append((choice, day, lesson))
            return lambda: preview.with_weekly(
                [(day, lesson) for choice, day, lesson in choices if choice.get() == "Her hafta"])

        def finish(preview):
            if not dialog.winfo_exists():
                return
            if preview is None:
                dialog.destroy()
                self.show_error("Ders saatleri alınamadı", "LMS ve yerel programı kontrol edin. Kayıtlar değişmedi.")
                return
            status.configure(text="Yalnızca onayladığınızda program güncellenecek." if preview.changed
                             else "Kontrol tamamlandı.")
            summary.configure(state="normal")
            summary.insert("1.0", preview.summary)
            summary.configure(state="disabled")
            if preview.changed:
                chosen = repeat_choices(preview)

                def apply():
                    final = chosen()
                    dialog.destroy()
                    self._apply_preview(final)
                close_button.configure(text="Vazgeç")
                ui.button(buttons, "Değişiklikleri uygula", apply, "primary").pack(
                    side="right", padx=(8, 0), before=close_button)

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
            self.ui_call(self._show_ready, result)
        self.refresh_lesson_list()

    def _show_ready(self, result: str) -> None:
        lesson = self.scheduler.get_next_lesson()
        if lesson:
            result += (f"\n\nSıradaki ders: {lesson['desc']}, {lesson['day_label']} {lesson['hour']}. "
                       "Bilgisayar açık ve uygulama çalışıyorsa otomatik girilecek. Pencereyi kapatabilirsiniz.")
        messagebox.showinfo("Hazırsınız" if lesson else "Ders programı", result)
        if zoom_installed() is False and messagebox.askyesno(
                "Zoom bulunamadı", "Derslere girmek için Zoom uygulaması gerekli. İndirme sayfası açılsın mı?"):
            webbrowser.open("https://zoom.us/download")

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
                   "Elle açmak için Derse Gir'e basın.")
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
            self._choose_lesson(candidates)
        else:
            self._open_lesson(*candidates[0])

    def _choose_lesson(self, candidates: List[Tuple[datetime.datetime, Dict]]) -> None:
        window = ui.dialog(self.root, "Ders seçin")
        ui.label(window, "Hangi derse girmek istiyorsunuz?", 16, "bold").pack(fill="x", padx=20, pady=(18, 10))

        def choose(start, entry):
            window.destroy()
            self._open_lesson(start, entry)

        for start, entry in candidates:
            ui.button(window, f"{entry['hour']}   {entry['desc']}", lambda s=start, e=entry: choose(s, e),
                      anchor="w").pack(fill="x", padx=20, pady=3)
        ui.button(window, "İptal", window.destroy, "quiet").pack(side="right", padx=20, pady=(8, 16))

    def _open_lesson(self, start: datetime.datetime, entry: Dict) -> None:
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
        self._last_launch = f"{datetime.datetime.now():%H:%M} · {name} · {message}"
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
        self.ui_call(self.show_window)
        self.show_error(
            "Giriş Başarısız (Hesap Koruması)",
            "Giriş bilgileri doğrulanamadı.\n\n"
            "Üniversite hesabınızın kilitlenmesini önlemek için otomatik denemeler durduruldu.\n"
            "Lütfen bilgilerinizi kontrol edip Hesap penceresinden yeniden kaydedin."
        )

    # ── Background mode ──────────────────────────────────────────────────────

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self._update_status()

    def _watch_show_request(self) -> None:
        """Opening the app again shows the window of the copy that is already running."""
        if take_show_request(DATA_DIR):
            self.show_window()
        if not self._closing:
            self.root.after(500, self._watch_show_request)

    def on_close(self) -> None:
        """Hide the window. Explain it the first time, so that nobody is left guessing."""
        if self.root.grab_current():
            self.root.grab_current().winfo_toplevel().lift()
        elif self._settings.get("background_explained"):
            self._hide()
        else:
            self._explain_background()

    def _hide(self) -> None:
        if self.tray and self.tray.active:
            self.root.withdraw()
            self.tray.announce(self.root.after)
        else:
            self.root.iconify()

    def _explain_background(self) -> None:
        if not (self.tray and self.tray.active):
            where = "Pencere küçültülecek."
        elif sys.platform == "darwin":
            where = "Ekranın sağ üstündeki mavi yıldız simgesi, uygulamanın çalıştığını gösterir."
        else:
            where = ("Saatin yanındaki mavi yıldız simgesi, uygulamanın çalıştığını gösterir. "
                     "Göremezseniz ^ işaretine basın.")
        window = ui.dialog(self.root, "Arka planda çalışacak")
        body = ctk.CTkFrame(window, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=20)
        ui.label(body, "Uygulama arka planda çalışmaya devam edecek", 17, "bold").pack(fill="x")
        ui.label(body, f"Derslerinize pencere kapalıyken de otomatik girilir.\n\n{where} Pencereyi oradan "
                 "yeniden açabilir veya uygulamadan çıkabilirsiniz.", wraplength=420).pack(fill="x", pady=(8, 18))

        def hide():
            self._set_setting("background_explained", True)
            window.destroy()
            self._hide()

        proceed = ui.button(body, "Arka Planda Çalış", hide, "primary")
        proceed.pack(side="right")
        ui.button(body, "Uygulamadan Çık", self.quit).pack(side="right", padx=8)
        window.bind("<Return>", lambda event: hide())
        window.after(50, window.focus_force)

    def _confirm_quit(self) -> None:
        if messagebox.askyesno("Uygulamadan çık", "Çıkarsanız derslere otomatik girilmez. "
                               "Çalışmaya devam etmesi için pencereyi kapatmanız yeterli.\n\nYine de çıkılsın mı?"):
            self.quit()

    def quit(self) -> None:
        """Gracefully shuts down scheduler, cancels status timers, and closes UI."""
        if self._closing:
            return
        self._closing = True
        self._set_setting("last_seen", datetime.datetime.now().isoformat(timespec="seconds"))
        if self.tray:
            self.tray.stop()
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


def self_test(root: ctk.CTk, app: AutomationApp) -> int:
    """Check that a packaged build is complete, without accounts or network. Used by the release build."""
    try:
        import keyring
        from bs4 import BeautifulSoup

        root.update()
        ready, message = run_rehearsal()
        checks = {
            "rehearsal": ready,
            "keyring": type(keyring.get_keyring()).__module__ != "keyring.backends.fail",
            "parser": BeautifulSoup("<p>ok</p>", "lxml").p.text == "ok",
            "certificates": Path(requests.certs.where()).is_file(),
            "tray": app.tray.active,
            "icon": (BASE_DIR / "assets" / "icon.ico").is_file(),
        }
        failed = [name for name, passed in checks.items() if not passed]
        report = "OK" if not failed else "FAILED: " + ", ".join(failed)
    except Exception as error:
        failed = [str(error)]
        report = f"FAILED: {type(error).__name__}: {error}"
    (DATA_DIR / "self-test.txt").write_text(report, encoding="utf-8")
    return 1 if failed else 0


def main() -> int:
    ctk.set_appearance_mode("system")
    root = ctk.CTk()
    try:
        prepare(DATA_DIR, BASE_DIR)
        lock = acquire_single_instance(DATA_DIR)
    except OSError as error:
        root.withdraw()
        messagebox.showerror(APP_NAME, f"Veri klasörü kullanılamıyor.\n{DATA_DIR}\n\n{error.strerror}")
        return 1
    if lock is None:
        request_show(DATA_DIR)
        root.destroy()
        return 0
    setup_logging()
    app = AutomationApp(root)
    if "--self-test" in sys.argv:
        code = self_test(root, app)
        app.quit()
        return code
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
