"""
Telegram Bot Notifier for YILDIZ Ders Otomasyonu
Only sends messages; the bot never accepts commands.
"""
from __future__ import annotations

import logging
import re
from typing import Tuple

import requests

logger = logging.getLogger(__name__)

NETWORK_ERROR = "Telegram'a ulaşılamadı. İnternet bağlantınızı kontrol edin."
TOKEN_ERROR = "Bot token'ı geçersiz. BotFather'ın verdiği token'ı eksiksiz yapıştırın."


def valid_token(token: str) -> bool:
    return bool(re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token))


def _call(token: str, method: str, payload: dict, timeout: int) -> Tuple[object, str]:
    """Return (result, error). The URL holds the token, so never log it or the exception text."""
    if not valid_token(token):
        return None, TOKEN_ERROR
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=timeout)
    except requests.RequestException as error:
        logger.warning("Telegram request failed (%s)", type(error).__name__)
        return None, NETWORK_ERROR
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code == 200 and isinstance(data, dict) and data.get("ok"):
        return data.get("result"), ""
    logger.warning("Telegram returned status: %s", response.status_code)
    return None, {
        400: "Sohbet bulunamadı. Sohbet ID'sini kontrol edin.",
        401: TOKEN_ERROR,
        403: "Bot size yazamıyor. Telegram'da botu açıp Başlat'a basın.",
        404: TOKEN_ERROR,
        409: "Bu bot başka bir uygulamada kullanılıyor. Yeni bir bot oluşturun veya Sohbet ID'sini elle girin.",
    }.get(response.status_code, f"Telegram isteği tamamlanamadı ({response.status_code}).")


def send_message(token: str, chat_id: str, text: str, timeout: int = 8) -> str:
    """Send plain text. Returns an empty string on success, otherwise a user-facing error."""
    return _call(token, "sendMessage", {"chat_id": chat_id, "text": text}, timeout)[1]


def find_chat(token: str, timeout: int = 8) -> Tuple[str, str, str]:
    """Return (chat_id, display name, error) for the latest private message sent to the bot."""
    updates, error = _call(token, "getUpdates", {"allowed_updates": ["message"]}, timeout)
    if error:
        return "", "", error
    for update in reversed(updates or []):
        chat = (update.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            name = " ".join(filter(None, (chat.get("first_name"), chat.get("last_name"))))
            return str(chat["id"]), name or chat.get("username") or "adsız hesap", ""
    return "", "", "Mesaj bulunamadı. Telegram'da botunuza bir mesaj gönderip tekrar deneyin."
