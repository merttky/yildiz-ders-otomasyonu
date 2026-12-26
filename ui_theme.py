"""
Shared look and small widget helpers for YILDIZ Ders Otomasyonu.
Colors are (light, dark) pairs; CustomTkinter follows the system appearance.
"""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from tkinter import font as tkfont
from typing import Tuple

import customtkinter as ctk

from config import BASE_DIR

BACKGROUND = ("#EEF2F6", "#11171D")
SURFACE = ("#FFFFFF", "#1A222B")
LINE = ("#D5DDE5", "#2C3742")
TEXT = ("#15202B", "#E7EDF3")
MUTED = ("#566573", "#9BA9B7")
HOVER = ("#E1E8EF", "#25303B")

# The blue used by the university's own LMS.
BRAND = ("#005192", "#0C4371")
ACCENT = ("#005192", "#2272B5")
ACCENT_HOVER = ("#003F73", "#1B609A")
ON_BRAND = "#FFFFFF"
ON_BRAND_MUTED = "#C9DDEE"

SUCCESS = ("#1B7F43", "#54C585")
WARNING = ("#9A6200", "#E3B04B")
DANGER = ("#B3261E", "#F2857D")

_BUTTONS = {
    "primary": dict(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#FFFFFF"),
    "secondary": dict(fg_color=SURFACE, hover_color=HOVER, text_color=TEXT, border_width=1, border_color=LINE),
    "quiet": dict(fg_color="transparent", hover_color=HOVER, text_color=MUTED),
    "danger": dict(fg_color=("#FBE6E4", "#43242A"), hover_color=("#F5CFCB", "#5A2D34"), text_color=DANGER),
    "on_brand": dict(fg_color="#FFFFFF", hover_color="#DCE9F4", text_color="#003F73",
                     text_color_disabled="#7C93A8"),
}


def setup(root: tk.Misc) -> None:
    """Apply defaults once, before any widget is created."""
    theme = ctk.ThemeManager.theme
    # The bundled families are not installed on most machines; use the system's own.
    theme["CTkFont"]["family"] = tkfont.nametofont("TkDefaultFont", root).actual("family")
    changes = {
        "CTkToplevel": dict(fg_color=BACKGROUND),
        "CTkFrame": dict(corner_radius=12, fg_color=SURFACE, top_fg_color=SURFACE),
        "CTkButton": dict(corner_radius=8, text_color_disabled=MUTED),
        "CTkLabel": dict(text_color=TEXT),
        "CTkEntry": dict(corner_radius=8, border_width=1, fg_color=SURFACE, border_color=("#93A1AF", "#53616F"),
                         text_color=TEXT, placeholder_text_color=MUTED),
        "CTkCheckBox": dict(border_width=2, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                            border_color=("#6B7A88", "#7E8D9B"), checkmark_color="#FFFFFF", text_color=TEXT),
        "CTkSwitch": dict(progress_color=ACCENT, fg_color=("#8A98A6", "#4A5866"), button_color="#FFFFFF",
                          button_hover_color="#FFFFFF", text_color=TEXT),
        "CTkSegmentedButton": dict(corner_radius=8, selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                   fg_color=("#66747F", "#3B4855"), unselected_color=("#66747F", "#3B4855"),
                                   unselected_hover_color=("#53616C", "#4A5866"),
                                   text_color=("#FFFFFF", "#FFFFFF")),
        "CTkProgressBar": dict(progress_color=ACCENT, fg_color=LINE),
        "CTkTextbox": dict(corner_radius=8, border_width=1, fg_color=SURFACE, border_color=LINE, text_color=TEXT),
        "CTkScrollbar": dict(button_color=("#B4C0CB", "#3B4855"), button_hover_color=("#8A98A6", "#53616F")),
    }
    for widget, values in changes.items():
        theme[widget].update(values)


def set_icon(window) -> None:
    """macOS takes the icon from the bundle; Windows needs it on every window."""
    if sys.platform == "win32":
        try:
            window.iconbitmap(str(BASE_DIR / "assets" / "icon.ico"))
        except tk.TclError:
            pass


def font(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(size=size, weight=weight)


def label(master, text: str = "", size: int = 13, weight: str = "normal", color=TEXT, **options) -> ctk.CTkLabel:
    options.setdefault("anchor", "w")
    options.setdefault("justify", "left")
    return ctk.CTkLabel(master, text=text, font=font(size, weight), text_color=color, **options)


def button(master, text: str, command, kind: str = "secondary", **options) -> ctk.CTkButton:
    """A themed button that, unlike the stock one, can be reached and pressed from the keyboard."""
    style = dict(_BUTTONS[kind], height=34, width=0, **options)
    widget = ctk.CTkButton(master, text=text, command=command, font=font(13, "bold" if kind in (
        "primary", "on_brand") else "normal"), **style)
    normal = dict(border_width=style.get("border_width", 0), border_color=style.get("border_color", LINE))
    clicked = []

    def focus_in(event):
        # Clicking also moves focus; only draw the ring for keyboard users.
        if clicked:
            clicked.clear()
        else:
            widget.configure(border_width=2, border_color=WARNING)

    widget._canvas.configure(takefocus=1)
    widget.bind("<Button-1>", lambda event: clicked.append(1), add=True)
    widget.bind("<FocusIn>", focus_in, add=True)
    widget.bind("<FocusOut>", lambda event: (clicked.clear(), widget.configure(**normal)), add=True)
    for key in ("<Return>", "<space>"):
        widget.bind(key, lambda event: widget.invoke(), add=True)
    return widget


def set_enabled(widget: ctk.CTkButton, enabled: bool) -> None:
    if not hasattr(widget, "enabled_color"):
        widget.enabled_color = widget.cget("fg_color")
    filled = widget.enabled_color == ACCENT
    widget.configure(state="normal" if enabled else "disabled",
                     fg_color=LINE if filled and not enabled else widget.enabled_color)


# Title bar plus taskbar or Dock; Tk only reports the full screen height.
SCREEN_MARGIN = 90


def keep_inside(position: int, size: int, screen: int, margin: int) -> int:
    """Move a window up or left so that its end, where the buttons are, stays visible."""
    return max(0, min(position, screen - size - margin))


def screen_size(window) -> Tuple[int, int]:
    """Tk on Windows can keep the size from before display scaling was enabled; ask the system."""
    if sys.platform == "win32":
        metrics = ctypes.windll.user32.GetSystemMetrics
        width, height = metrics(0), metrics(1)
        if width and height:
            return width, height
    return window.winfo_screenwidth(), window.winfo_screenheight()


def place_main_window(root: ctk.CTk, width: int, height: int) -> None:
    """Open centered, and shorter than planned on small screens."""
    scale = root._get_window_scaling()
    screen_width, screen_height = screen_size(root)
    height = min(height, int((screen_height - SCREEN_MARGIN) / scale))
    x = max(0, int((screen_width - width * scale) / 2))
    y = keep_inside(int((screen_height - height * scale) / 3), int(height * scale), screen_height, SCREEN_MARGIN)
    root.geometry(f"{width}x{height}+{x}+{y}")


def dialog(parent, title: str, *, width: int = 0, height: int = 0) -> ctk.CTkToplevel:
    """Create a modal window over the parent. A fixed size makes it resizable."""
    window = ctk.CTkToplevel(parent)
    window.title(title)
    set_icon(window)
    window.transient(parent)
    if width:
        window.geometry(f"{width}x{height}")
        window.minsize(width * 3 // 4, height * 3 // 4)
    else:
        window.resizable(False, False)
    window.bind("<Escape>", lambda event: window.destroy())

    def place():
        if not window.winfo_exists():
            return
        window.update_idletasks()
        # Windows still reports a placeholder size here, so use the size that was asked for.
        scale = window._get_window_scaling()
        w = int(width * scale) or window.winfo_reqwidth()
        h = int(height * scale) or window.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - h) // 3)
        screen_width, screen_height = screen_size(window)
        x = keep_inside(x, w, screen_width, 10)
        y = keep_inside(y, h, screen_height, SCREEN_MARGIN)
        tk.Toplevel.geometry(window, f"+{x}+{y}")
        window.lift()

    window.after(10, place)
    window.grab_set()
    return window


def touchpad_dy(packed: int) -> int:
    """Tk 9 packs two signed 16-bit scroll distances into one number; return the vertical one."""
    low = packed & 0xFFFF
    return low - 0x10000 if low >= 0x8000 else low


class ScrollList(ctk.CTkScrollableFrame):
    """Scrollable frame that also understands Tk 9 trackpads and wheel units."""

    def __init__(self, master, **options):
        super().__init__(master, **options)
        self._scrollbar.configure(height=0)  # Its default height would override a shorter list.
        self._wrapped = []
        self._wrap_reserved = 0
        self.bind("<Configure>", self._rewrap, add=True)
        if tk.TkVersion >= 9:
            self.winfo_toplevel().bind("<TouchpadScroll>", lambda e: self.scroll(touchpad_dy(e.delta)), add=True)

    def _mouse_wheel_all(self, event):
        if tk.TkVersion < 9:
            super()._mouse_wheel_all(event)
        elif self._check_if_valid_scroll(event.widget):
            self.scroll(event.delta / 120 * 48)

    def scroll(self, pixels: float) -> None:
        height = self.winfo_height()
        top, bottom = self._parent_canvas.yview()
        if height > 1 and (top, bottom) != (0.0, 1.0):
            self._parent_canvas.yview_moveto(min(1.0, max(0.0, top - pixels / height)))

    def clear(self) -> None:
        for child in self.winfo_children():
            child.destroy()
        self._wrapped = []

    def wrap(self, widget: ctk.CTkLabel, reserved: int) -> None:
        """Keep a label's text inside the list, leaving `reserved` pixels for its neighbours."""
        self._wrapped.append(widget)
        self._wrap_reserved = reserved
        self._rewrap()

    def _rewrap(self, event=None) -> None:
        width = self.winfo_width() / self._get_widget_scaling() - self._wrap_reserved
        if width > 80:
            for widget in self._wrapped:
                widget.configure(wraplength=width)
