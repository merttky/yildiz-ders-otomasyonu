"""
YILDIZ Ders Otomasyonu - Credentials Management
Uses system keyring (macOS Keychain, Windows Credential Manager, Linux SecretService)
with automatic migration from legacy shelve storage and read-only fallback support.
"""
from __future__ import annotations

import json
import logging
import os
import shelve
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from config import CREDENTIALS_FILE, LEGACY_USER_FILE

logger = logging.getLogger(__name__)

SERVICE_NAME = "YILDIZ_Ders_Otomasyonu"

WEBHOOK_SERVICE = SERVICE_NAME + ".discord"
TELEGRAM_SERVICE = SERVICE_NAME + ".telegram"

try:
    import keyring
    KEYRING_AVAILABLE = True
except ImportError:
    keyring = None
    KEYRING_AVAILABLE = False


def _set_file_permissions(path: Path, mode: int = 0o600) -> None:
    """Set restrictive file permissions (owner only read/write)."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _save_json_atomic(data: dict, file_path: Path) -> None:
    """Saves dictionary to JSON atomically with 0600 permissions."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = file_path.parent
    temp_fd, temp_path_str = tempfile.mkstemp(
        prefix="cred_",
        suffix=".tmp",
        dir=temp_dir
    )
    temp_path = Path(temp_path_str)

    try:
        with os.fdopen(temp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())

        _set_file_permissions(temp_path, 0o600)
        os.replace(temp_path, file_path)
        _set_file_permissions(file_path, 0o600)
    except Exception as e:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise e


def _load_json_settings() -> Optional[dict]:
    """Distinguish missing settings from unreadable data to avoid overwriting it."""
    try:
        with CREDENTIALS_FILE.open(encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    logger.warning("Could not read credentials.json")
    return None


def _legacy_exists() -> bool:
    return any(LEGACY_USER_FILE.with_suffix(ext).exists() for ext in ("", ".db", ".dat"))


def _read_legacy() -> Tuple[str, str, str]:
    with shelve.open(str(LEGACY_USER_FILE), flag="r") as db:
        return (str(db.get("username") or ""), str(db.get("password") or ""),
                str(db.get("discord_webhook_url") or ""))


def migrate_legacy_shelve_if_needed() -> None:
    if not CREDENTIALS_FILE.exists() and _legacy_exists():
        load_credentials()


def _store_secret(service: str, account: str, value: str) -> None:
    # Some disabled backends silently ignore writes.
    keyring.set_password(service, account, value)
    if keyring.get_password(service, account) != value:
        raise RuntimeError("Keyring write could not be verified")


def _save(username: Optional[str], password: str, webhook_url: Optional[str],
          telegram: Optional[Tuple[str, str]] = None) -> bool:
    settings = _load_json_settings()
    if settings is None or not KEYRING_AVAILABLE:
        return False
    try:
        # A webhook-only edit must not hide an as-yet unmigrated login, or vice versa.
        if not CREDENTIALS_FILE.exists() and _legacy_exists() and (
            username is None or webhook_url is None
        ):
            old_user, old_password, old_hook = _read_legacy()
            if username is None and old_user:
                username, password = old_user, old_password
            if webhook_url is None:
                webhook_url = old_hook

        if username is not None:
            _store_secret(SERVICE_NAME, username, password)
            settings["username"] = username
            settings.pop("fallback_password", None)
        if webhook_url is not None:
            url = webhook_url.strip()
            if url:
                _store_secret(WEBHOOK_SERVICE, "webhook", url)
            elif settings.get("webhook_in_keyring"):
                keyring.delete_password(WEBHOOK_SERVICE, "webhook")
            settings["webhook_in_keyring"] = bool(url)
            settings.pop("discord_webhook_url", None)
        if telegram is not None:
            token, chat_id = telegram
            if token and chat_id:
                _store_secret(TELEGRAM_SERVICE, "bot_token", token)
                settings["telegram_chat_id"] = chat_id
            else:
                if keyring.get_password(TELEGRAM_SERVICE, "bot_token"):
                    keyring.delete_password(TELEGRAM_SERVICE, "bot_token")
                settings.pop("telegram_chat_id", None)
        _save_json_atomic(settings, CREDENTIALS_FILE)
        return True
    except Exception:
        logger.warning("Could not securely save credentials")
        return False


def save_credentials(
    username: str, password: str, webhook_url: Optional[str] = None
) -> bool:
    """Preserve password whitespace and never create a plaintext fallback."""
    username = (username or "").strip()
    return bool(username) and _save(username, password, webhook_url)


def _get_secret(service: str, account: str) -> str:
    if KEYRING_AVAILABLE:
        try:
            return keyring.get_password(service, account) or ""
        except Exception:
            logger.warning("Could not read system keyring")
    return ""


def _webhook(settings: dict) -> str:
    if settings.get("webhook_in_keyring"):
        return _get_secret(WEBHOOK_SERVICE, "webhook")
    return settings.get("discord_webhook_url", "")


def load_credentials() -> Tuple[str, str, str]:
    """Leave the original shelf in place, even when migration succeeds."""
    if not CREDENTIALS_FILE.exists() and _legacy_exists():
        try:
            username, password, hook = _read_legacy()
        except Exception:
            logger.warning("Could not read legacy credentials")
            return "", "", ""
        if username or hook:
            _save(username or None, password, hook)
        return username, password, hook

    settings = _load_json_settings() or {}
    username = settings.get("username", "")
    if "fallback_password" in settings:
        password = settings["fallback_password"]
    else:
        password = _get_secret(SERVICE_NAME, username) if username else ""
    return username, password, _webhook(settings)


def save_webhook_url(url: str) -> bool:
    return _save(None, "", url)


def load_webhook_url() -> str:
    return _webhook(_load_json_settings() or {})


def save_telegram(token: str, chat_id: str) -> bool:
    """Keep the bot token in the keyring only. Empty values turn Telegram off."""
    return _save(None, "", None, (token.strip(), chat_id.strip()))


def load_telegram() -> Tuple[str, str]:
    chat_id = (_load_json_settings() or {}).get("telegram_chat_id", "")
    token = _get_secret(TELEGRAM_SERVICE, "bot_token") if chat_id else ""
    return (token, chat_id) if token else ("", "")


def clear_credentials() -> None:
    """Do not automatically reimport a retained legacy shelf after clearing."""
    settings = _load_json_settings() or {}
    if KEYRING_AVAILABLE:
        accounts = [(SERVICE_NAME, settings.get("username"))]
        if settings.get("webhook_in_keyring"):
            accounts.append((WEBHOOK_SERVICE, "webhook"))
        if settings.get("telegram_chat_id"):
            accounts.append((TELEGRAM_SERVICE, "bot_token"))
        for service, account in accounts:
            if account:
                try:
                    keyring.delete_password(service, account)
                except Exception:
                    logger.warning("Could not remove secret from system keyring")
    if _legacy_exists():
        _save_json_atomic({}, CREDENTIALS_FILE)
    elif CREDENTIALS_FILE.exists():
        CREDENTIALS_FILE.unlink()
