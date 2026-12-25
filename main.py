"""
YILDIZ Ders Otomasyonu - Main GUI & Application
v2.1 - Selenium-free, Lightweight & Thread-Safe
"""
from __future__ import annotations

import datetime
import logging
import queue
import threading
from typing import Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import messagebox, ttk

from automation_service import ERROR_MESSAGES, import_schedules, launch_lesson
from config import (
    APP_NAME,
    APP_VERSION,
    MANUAL_JOIN_AFTER,
    MANUAL_JOIN_BEFORE,
    setup_logging,
)
from credentials import (
    load_credentials,
    save_credentials,
    save_webhook_url,
)
from discord_notifier import (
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
    get_current_day,
    get_day_display_name,
    load_schedule,
)
from scheduler import JoinResult, LessonScheduler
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


class AutomationApp:
    """
    Main application controller and Tkinter interface.
    All background tasks dispatch UI updates through root.after.
    """

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.resizable(False, False)

        # Thread-safe session manager
        self.session_manager: Optional[YTUSessionManager] = None
        self._events = queue.SimpleQueue()
        self._last_launch = ""
        self._closing = False
        self._saving = False
        self._status_after_id: Optional[str] = None

        # Build UI layout
        self._setup_styles()
        self._build_ui()

        # Initialize credentials and data
        self._load_saved_credentials()

        # Initialize background scheduler with anti-spam and circuit breaker callbacks
        self.scheduler = LessonScheduler(
            join_callback=self._scheduler_join_callback,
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

    def _setup_styles(self) -> None:
        self.style = ttk.Style()
        self.style.configure("Green.TButton", font=("Arial", 10))
        self.style.configure("Blue.TButton", font=("Arial", 10))

    def _build_ui(self) -> None:
        # 1. Credentials section
        tk.Label(self.root, text="Okul Maili:").grid(row=0, column=0, padx=5, pady=5, sticky="e")
        self.username_entry = tk.Entry(self.root, width=25)
        self.username_entry.grid(row=0, column=1, padx=5, pady=5)

        tk.Label(self.root, text="Şifre:").grid(row=1, column=0, padx=5, pady=5, sticky="e")
        self.password_entry = tk.Entry(self.root, show="*", width=25)
        self.password_entry.grid(row=1, column=1, padx=5, pady=5)

        tk.Button(
            self.root,
            text="Bilgileri Kaydet",
            command=self.save_user_credentials,
            width=20
        ).grid(row=2, column=0, columnspan=2, pady=5)

        tk.Frame(self.root, height=1, bg="gray").grid(row=3, column=0, columnspan=2, sticky="ew", padx=5)

        # 2. Action buttons (row 4)
        btn_frame = tk.Frame(self.root)
        btn_frame.grid(row=4, column=0, columnspan=2, pady=5)

        ttk.Button(
            btn_frame,
            text="Derslerimi Getir (API)",
            command=self.open_course_selector,
            width=22,
            style="Green.TButton"
        ).pack(pady=2)

        ttk.Button(
            btn_frame,
            text="Şimdi Derse Gir",
            command=self.handle_manual_join,
            width=22,
            style="Blue.TButton"
        ).pack(pady=2)

        ttk.Button(
            btn_frame,
            text="Seçili Dersi Sil",
            command=self.delete_selected_lesson,
            width=22
        ).pack(pady=2)

        ttk.Button(
            btn_frame,
            text="Ayarlar (Webhook)",
            command=self.open_settings_window,
            width=22
        ).pack(pady=2)

        # 3. Status indicator (row 5)
        self.status_label = tk.Label(self.root, text="Otomasyon hazırlanıyor", anchor="w", wraplength=340, justify="left")
        self.status_label.grid(row=5, column=0, columnspan=2, padx=10, pady=(8, 2), sticky="ew")

        # 4. Lesson listbox (rows 6 & 7)
        tk.Label(self.root, text="Kayıtlı Dersler:").grid(row=6, column=0, columnspan=2, pady=(10, 0))
        self.lesson_listbox = tk.Listbox(self.root, width=42, height=10)
        self.lesson_listbox.grid(row=7, column=0, columnspan=2, padx=5, pady=5)
        self.lesson_mapping: List[Tuple[str, int]] = []

        # 5. Version label (row 8)
        tk.Label(
            self.root,
            text=f"{APP_VERSION} | Selenium-free, Hafif & Hızlı",
            fg="gray",
            font=("Arial", 8)
        ).grid(row=8, column=0, columnspan=2)

    # ── Credentials ──────────────────────────────────────────────────────────

    def _load_saved_credentials(self) -> None:
        username, password, self.webhook_url = load_credentials()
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

    # ── Settings Window ──────────────────────────────────────────────────────

    def open_settings_window(self) -> None:
        current_url = self.webhook_url

        settings_window = tk.Toplevel(self.root)
        settings_window.title("Ayarlar - Discord Webhook")
        settings_window.geometry("500x200")
        settings_window.transient(self.root)
        settings_window.grab_set()

        tk.Label(
            settings_window,
            text="Discord Webhook Ayarları",
            font=("Arial", 12, "bold")
        ).pack(pady=10)

        tk.Label(
            settings_window,
            text="Ders katılım bildirimlerini Discord'a göndermek için webhook URL'i girin.",
            wraplength=450
        ).pack(pady=5)

        url_frame = tk.Frame(settings_window)
        url_frame.pack(fill="x", padx=20, pady=10)

        tk.Label(url_frame, text="Webhook URL:").pack(side="left")
        url_entry = tk.Entry(url_frame, width=50, show="*")
        url_entry.pack(side="left", padx=10, fill="x", expand=True)
        url_entry.insert(0, current_url)

        btn_frame = tk.Frame(settings_window)
        btn_frame.pack(pady=15)

        def on_test():
            url = url_entry.get().strip()
            if not url:
                messagebox.showwarning("Uyarı", "Webhook URL'i giriniz!")
                return

            def done(ok):
                if settings_window.winfo_exists():
                    test_button.config(state="normal")
                    if ok:
                        messagebox.showinfo("Başarılı", "Test bildirimi gönderildi!")
                    else:
                        messagebox.showerror("Hata", "Webhook testi başarısız. Adresi kontrol edin.")

            test_button.config(state="disabled")
            threading.Thread(target=lambda: self.ui_call(done, test_webhook(url)), daemon=True).start()

        def on_save():
            url = url_entry.get().strip()
            if not save_webhook_url(url):
                messagebox.showerror("Kayıt başarısız", "Webhook ayarı kaydedilemedi. Sistem kasasını kontrol edin.")
                return
            self.webhook_url = url
            messagebox.showinfo("Bilgi", "Webhook kaydedildi." if url else "Bildirimler kapatıldı.")
            settings_window.destroy()

        def on_clear():
            url_entry.delete(0, tk.END)
            on_save()

        test_button = ttk.Button(btn_frame, text="Test Et", command=on_test, width=12)
        test_button.pack(side="left", padx=5)
        ttk.Button(btn_frame, text="Kaydet", command=on_save, width=12).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="Temizle", command=on_clear, width=12).pack(side="left", padx=5)

    # ── Lesson Management ────────────────────────────────────────────────────

    def refresh_lesson_list(self) -> None:
        self.lesson_listbox.delete(0, tk.END)
        self.lesson_mapping = []
        schedule = load_schedule()

        for day in DAYS_CANONICAL:
            lessons = schedule.get(day, [])
            display_day = get_day_display_name(day)
            for idx, lesson in enumerate(lessons):
                text = f"{display_day}: {lesson['hour']} - {lesson.get('desc', '')}"
                self.lesson_listbox.insert(tk.END, text)
                self.lesson_mapping.append((day, idx))

        self._update_status()

    def _update_status(self) -> None:
        """Periodic status indicator update running on Tk main thread."""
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
                status_text = f"{status_prefix} · Program boş — 'Derslerimi Getir' ile ekle"
            else:
                desc = next_lesson.get("desc", "")
                hour = next_lesson.get("hour", "")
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
        selected = self.lesson_listbox.curselection()
        if not selected:
            self.show_warning("Uyarı", "Silinecek dersi seçiniz!")
            return

        day, idx = self.lesson_mapping[selected[0]]
        deleted = store_delete_lesson(day, idx)
        if deleted:
            self.show_info("Bilgi", "Ders silindi!")
            self.refresh_lesson_list()
        else:
            self.show_error("Hata", "Ders bulunamadı veya silinemedi!")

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
        """
        Background worker to fetch schedules for selected courses
        without blocking the UI.
        """
        session = self._saved_session()
        if not session:
            return

        # Show modal progress
        progress_dialog = tk.Toplevel(self.root)
        progress_dialog.title("Program Alınıyor...")
        progress_dialog.geometry("350x120")
        progress_dialog.transient(self.root)
        progress_dialog.grab_set()

        status_label = tk.Label(progress_dialog, text="Ders saatleri API'den alınıyor...")
        status_label.pack(expand=True, pady=10)

        def on_finish(summary, error=False):
            progress_dialog.destroy()
            self.refresh_lesson_list()
            if error:
                messagebox.showerror("Program kaydedilemedi", summary)
            else:
                messagebox.showinfo("Ders programı", summary)

        def worker():
            try:
                self.ui_call(on_finish, import_schedules(session, selected_courses))
            except Exception:
                logger.exception("Could not import schedule")
                self.ui_call(on_finish, "Ders programı alınamadı veya kaydedilemedi. Mevcut programı kontrol edin.", True)

        threading.Thread(target=worker, daemon=True).start()

    # ── Automation Logic ─────────────────────────────────────────────────────

    def get_current_lesson(self) -> Optional[Tuple[str, str, Optional[str]]]:
        """
        Finds scheduled lesson within manual join window
        (15m before to 60m after).
        Returns (course_name, hour, program_no) or None.
        Python 3.8 compatible return typing.
        """
        now = datetime.datetime.now()
        current_day = get_current_day(now)
        schedule = load_schedule()

        if current_day not in schedule:
            return None

        best_match = None
        min_diff = float('inf')

        for lesson in schedule[current_day]:
            try:
                h, m = map(int, lesson["hour"].split(":"))
                lesson_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
            except Exception:
                continue

            time_until_lesson = (lesson_time - now).total_seconds()

            # Window: 60m after to 15m before class starts
            if -MANUAL_JOIN_AFTER <= time_until_lesson <= MANUAL_JOIN_BEFORE:
                abs_diff = abs(time_until_lesson)
                if abs_diff < min_diff:
                    min_diff = abs_diff
                    best_match = (
                        lesson.get('desc', ''),
                        lesson.get('hour', ''),
                        lesson.get('program_no')
                    )

        return best_match

    def handle_manual_join(self) -> None:
        """Handler for 'Şimdi Derse Gir' button."""
        lesson = self.get_current_lesson()
        if lesson is None:
            self.show_warning(
                "Uyarı",
                "Şu an için uygun bir ders bulunamadı!\n\n"
                "Tolerans Penceresi: Dersten 15 dk önce ~ Dersten 60 dk sonra.\n"
                "Lütfen ders programınızı kontrol edin."
            )
            return

        if not self._saved_session():
            return
        name, hour, number = lesson
        entry = {"desc": name, "hour": hour, "program_no": number}

        def finish(result):
            if result.status == "ALREADY":
                if messagebox.askyesno("Tekrar aç", f"{name} için açma isteği gönderildi. Tekrar açılsın mı?"):
                    threading.Thread(target=worker, args=(True,), daemon=True).start()
            elif result.success:
                self.show_info(name, result.message)
            else:
                self.show_warning(name, result.message)

        def worker(reopen=False):
            result = self.scheduler.attempt(entry, datetime.datetime.now(), reopen=reopen)
            self.ui_call(finish, result)

        threading.Thread(target=worker, daemon=True).start()

    def _scheduler_join_callback(self, lesson: Dict) -> JoinResult:
        """Run on a worker with the saved session, never read Tk fields here."""
        result = launch_lesson(self.session_manager, lesson, datetime.datetime.now())
        self.ui_call(self._display_result, lesson["desc"], result.message)
        if result.success:
            try:
                notify_launch_requested(self.webhook_url, lesson["desc"], lesson["hour"], result.message)
            except Exception:
                logger.warning("Could not queue launch notification")
        return result

    def _display_result(self, name: str, message: str) -> None:
        self._last_launch = f"Son işlem · {name} · {message}"
        self._update_status()

    def _on_notify_error(self, course_name: str, hour: str, reason: str) -> None:
        notify_lesson_failed(self.webhook_url, course_name, reason, hour)

    def _on_notify_waiting(self, course_name: str, hour: str) -> None:
        notify_waiting_for_link(self.webhook_url, course_name, hour)

    def _on_notify_still_waiting(self, course_name: str, hour: str, minutes_elapsed: int) -> None:
        notify_still_waiting_for_link(self.webhook_url, course_name, hour, minutes_elapsed)

    def _on_notify_missed(self, course_name: str, hour: str, reason: str) -> None:
        notify_lesson_missed(self.webhook_url, course_name, hour, reason)

    def _on_notify_auth_failed(self, course_name: str, hour: str) -> None:
        notify_auth_failed(self.webhook_url, course_name, hour)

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
