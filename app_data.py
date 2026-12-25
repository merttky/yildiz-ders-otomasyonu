"""
Startup helpers for the per-user data folder.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import IO, Optional

logger = logging.getLogger(__name__)

# Settings come last: their presence marks a finished copy.
_FILES = ("join_history.json", ".ytu_session.json", "schedule.json", "credentials.json")
_LEGACY = ("user_info", "user_info.db", "user_info.dat", "user_info.dir", "user_info.bak")


def prepare(data_dir: Path, old_dir: Path) -> None:
    """Create the data folder and, once, copy what older versions kept next to the code.

    Originals are left in place so that an older version still works.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(data_dir, 0o700)
    if data_dir == old_dir or any((data_dir / name).exists() for name in _FILES + _LEGACY):
        return
    names = _FILES if (old_dir / "credentials.json").exists() else _LEGACY + _FILES
    copied = []
    try:
        for name in names:
            if (old_dir / name).is_file():
                copied.append(data_dir / name)
                shutil.copy2(old_dir / name, data_dir / name)
                if os.name == "posix":
                    os.chmod(data_dir / name, 0o600)
    except OSError:
        # Never leave half a copy behind: it would block the next attempt.
        for path in copied:
            path.unlink(missing_ok=True)
        raise


def acquire_single_instance(data_dir: Path) -> Optional[IO[str]]:
    """Return an open lock file, or None if the app is already running.

    Two running copies would open every lesson twice. The system frees the lock on exit or crash.
    """
    handle = open(data_dir / "app.lock", "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle
