"""
YILDIZ Ders Otomasyonu - Zoom Launcher
Cross-platform Zoom URL opener with direct protocol launching, host validation,
and Windows os.startfile support (bypassing cmd.exe & character splitting).
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import webbrowser
from enum import Enum
from typing import Optional
from urllib.parse import parse_qs, quote, urlparse

logger = logging.getLogger(__name__)

# Allowed Zoom domains
ALLOWED_ZOOM_DOMAIN_PATTERN = re.compile(
    r'^(?:[a-zA-Z0-9-]+\.)*zoom\.us$',
    re.IGNORECASE
)


def is_valid_zoom_host(host: str) -> bool:
    """Verifies that the hostname belongs to zoom.us or a subdomain."""
    if not host:
        return False
    name, separator, port = host.partition(':')
    return (not separator or port == '443') and bool(ALLOWED_ZOOM_DOMAIN_PATTERN.fullmatch(name))


def _valid_destination(url: str) -> bool:
    if not isinstance(url, str) or any(c.isspace() for c in url):
        return False
    try:
        parsed = urlparse(url)
        return parsed.scheme == 'https' and is_valid_zoom_host(parsed.netloc)
    except ValueError:
        return False


def convert_to_zoom_protocol(zoom_url: str) -> Optional[str]:
    """
    Convert https://*.zoom.us URL to zoommtg:// protocol.
    Bypasses the browser's "Open Zoom?" prompt.

    Supported formats:
        https://zoom.us/j/123456789?pwd=abc
        https://yildiz-edu-tr.zoom.us/w/123456789?tk=xyz&pwd=abc
        https://sub.zoom.us/wc/123456789/join?pwd=abc

    Returns:
        zoommtg:// protocol URL or None
    """
    if not _valid_destination(zoom_url):
        return None

    try:
        parsed = urlparse(zoom_url.strip())
        host = parsed.hostname

        path_parts = [p for p in parsed.path.split('/') if p]

        # Extract meeting ID from path (/j/123, /w/123, /wc/123, /join/123, etc.)
        meeting_id = None
        for i, part in enumerate(path_parts):
            if part in ['j', 'w', 'wc', 'join'] and i + 1 < len(path_parts):
                next_part = path_parts[i + 1]
                if next_part.isdigit() and len(next_part) >= 9:
                    meeting_id = next_part
                    break
            elif part.isdigit() and len(part) >= 9:
                meeting_id = part
                break

        if not meeting_id:
            logger.warning("Could not extract meeting ID from Zoom URL")
            return None

        # Extract query parameters
        params = parse_qs(parsed.query)
        password = params.get('pwd', [''])[0]
        token = params.get('tk', [''])[0]

        # Build Zoom protocol URL with URL-encoded parameters
        protocol_url = f"zoommtg://{host}/join?confno={meeting_id}"

        if password:
            protocol_url += f"&pwd={quote(password)}"

        if token:
            protocol_url += f"&tk={quote(token)}"

        return protocol_url

    except ValueError:
        logger.warning("Invalid Zoom link format")
        return None


class LaunchResult(Enum):
    REQUESTED = "requested"
    BROWSER = "browser"
    UNKNOWN = "unknown"
    FAILED = "failed"
    INVALID = "invalid"


def open_with_protocol(zoom_protocol_url: str) -> LaunchResult:
    """Ask the OS to open Zoom. A timeout is not safe to retry automatically."""
    try:
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(zoom_protocol_url)
            return LaunchResult.REQUESTED
        if sys.platform == "win32":
            command = "explorer.exe"
        elif sys.platform == "darwin":
            command = "open"
        elif sys.platform.startswith("linux"):
            command = "xdg-open"
        else:
            return LaunchResult.FAILED

        result = subprocess.run([command, zoom_protocol_url], capture_output=True, timeout=5)
        return LaunchResult.REQUESTED if result.returncode == 0 else LaunchResult.FAILED
    except subprocess.TimeoutExpired:
        logger.warning("Zoom launch timed out, outcome unknown")
        return LaunchResult.UNKNOWN
    except OSError:
        logger.warning("Zoom protocol handler unavailable")
        return LaunchResult.FAILED


def open_zoom_link(zoom_url: str) -> LaunchResult:
    """Only fall back to the browser for a trusted Zoom HTTPS destination."""
    if not _valid_destination(zoom_url):
        logger.warning("Rejected invalid Zoom destination")
        return LaunchResult.INVALID

    logger.info("Requesting Zoom launch")
    protocol_url = convert_to_zoom_protocol(zoom_url)
    if protocol_url:
        result = open_with_protocol(protocol_url)
        if result != LaunchResult.FAILED:
            return result

    try:
        return LaunchResult.BROWSER if webbrowser.open(zoom_url) else LaunchResult.FAILED
    except Exception:
        logger.warning("Browser launch failed")
        return LaunchResult.FAILED
