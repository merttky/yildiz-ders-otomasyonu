"""Menu bar (macOS) or notification area (Windows) icon, shown for as long as the app is running."""
from __future__ import annotations

import logging
import sys
from typing import Callable

from config import APP_NAME, BASE_DIR

logger = logging.getLogger(__name__)
RUNNING = "Arka planda çalışıyor"


class Tray:
    """Callbacks run outside Tk's control: they must only queue work, never touch widgets.

    Create and use it on the main thread, which AppKit requires.
    """

    def __init__(self, on_show: Callable[[], None], on_quit: Callable[[], None]):
        self._status = ""
        self._icon = None
        self._notified = False
        if sys.platform not in ("darwin", "win32"):
            return
        try:
            import pystray
            from PIL import Image

            menu = pystray.Menu(
                pystray.MenuItem(lambda item: self._status or APP_NAME, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Pencereyi aç", lambda icon, item: on_show(), default=True),
                pystray.MenuItem("Çıkış (otomatik giriş durur)", lambda icon, item: on_quit()),
            )
            image = Image.open(BASE_DIR / "assets" / "icon.png")
            icon = pystray.Icon("yildiz-ders", image, APP_NAME, menu)
            # The default setup would show the icon from another thread.
            icon.run_detached(setup=lambda icon: None)
            icon.visible = True
            icon.update_menu()
            if sys.platform == "darwin":
                self._sharpen(icon)
            self._icon = icon
        except Exception:
            logger.warning("Tray icon unavailable", exc_info=True)

    @staticmethod
    def _sharpen(icon) -> None:
        """Let macOS scale the full image; the library's own copy is blurry on Retina screens."""
        import AppKit
        image = AppKit.NSImage.alloc().initWithContentsOfFile_(str(BASE_DIR / "assets" / "icon.png"))
        image.setSize_((18, 18))
        button = icon._status_item.button()
        button.setImage_(image)
        button.setImagePosition_(AppKit.NSImageLeft)

    @property
    def active(self) -> bool:
        return self._icon is not None

    def update(self, status: str) -> None:
        if self._icon and status != self._status:
            self._status = status
            try:
                # Windows rejects longer tooltips.
                self._icon.title = f"{APP_NAME}\n{status}"[:120]
                self._icon.update_menu()
            except Exception:
                logger.warning("Could not update tray icon", exc_info=True)

    def announce(self, after: Callable) -> None:
        """Point at the icon when the window disappears."""
        if not self._icon:
            return
        try:
            if sys.platform == "darwin":
                button = self._icon._status_item.button()
                button.setTitle_(" " + RUNNING)
                after(6000, lambda: button.setTitle_(""))
            elif not self._notified:
                self._notified = True
                self._icon.notify(self._status or "Ders saatinde otomatik girilecek.", RUNNING)
        except Exception:
            logger.warning("Could not announce background mode", exc_info=True)

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon:
            try:
                icon.visible = False
                if sys.platform == "win32":
                    icon.stop()
            except Exception:
                logger.warning("Could not remove tray icon", exc_info=True)
