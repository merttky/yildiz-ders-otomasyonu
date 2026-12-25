"""Temporary idle sleep prevention, owned by the scheduler thread."""
import ctypes
import logging
import os
import subprocess
import sys

logger = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class SleepGuard:
    def __init__(self):
        self._process = None
        self._windows_active = False

    def update(self, enabled: bool) -> None:
        """Best effort only. Power API failures must not prevent a launch."""
        try:
            if sys.platform == "darwin":
                self._update_mac(enabled)
            elif sys.platform == "win32" and enabled != self._windows_active:
                flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enabled else 0)
                if not ctypes.windll.kernel32.SetThreadExecutionState(flags):
                    raise OSError("SetThreadExecutionState failed")
                self._windows_active = enabled
        except Exception:
            logger.warning("Could not update idle sleep prevention", exc_info=True)

    def _update_mac(self, enabled: bool) -> None:
        if self._process is not None and self._process.poll() is not None:
            self._process = None
        if enabled and self._process is None:
            # Release even if the scheduler process exits without cleanup.
            self._process = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
            )
        elif not enabled and self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=1)
            self._process = None
