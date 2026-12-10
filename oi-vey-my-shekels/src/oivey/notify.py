"""Where alerts go: Telegram (bot) and, optionally, a Windows desktop notification.

Secrets come from .env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID). The bot token is part of every
Telegram URL, and network errors quote the URL - so every message we raise or log has the token
scrubbed out.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any, Protocol

import requests

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_LIMIT = 4096  # max characters per message


class NotifyError(Exception):
    """A channel failed; the message says what to fix. Never contains secrets."""


class Notifier(Protocol):
    name: str

    def send(self, text: str) -> None: ...


def chunks(text: str, limit: int = TELEGRAM_LIMIT - 96) -> list[str]:
    """Split on line breaks where possible so long summaries arrive readable."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single monster line
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            out.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        out.append(cur)
    return [c.rstrip("\n") for c in out] or [""]


class TelegramNotifier:
    name = "telegram"

    def __init__(
        self,
        token: str,
        chat_id: str | None,
        session: Any = None,
        api_base: str = TELEGRAM_API,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 15,
    ) -> None:
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is empty")
        self._token = token
        self.chat_id = chat_id
        self._session = session or requests.Session()
        self._base = api_base.rstrip("/")
        self._sleep = sleep
        self._timeout = timeout

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "<bot-token>")

    def _call(self, method: str, payload: dict, retry: bool = True) -> Any:
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            resp = self._session.post(url, json=payload, timeout=self._timeout)
        except requests.RequestException as exc:
            # `from None`: the original exception text contains the URL (and so the token).
            raise NotifyError(self._scrub(f"Can't reach Telegram ({type(exc).__name__}). Check your internet.")) from None
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code == 429 and retry:
            wait = (data.get("parameters") or {}).get("retry_after", 5)
            if isinstance(wait, (int, float)) and 0 < wait <= 30:
                self._sleep(float(wait))
                return self._call(method, payload, retry=False)
        if not data.get("ok"):
            desc = str(data.get("description") or f"HTTP {resp.status_code}")
            raise NotifyError(self._scrub(_telegram_hint(resp.status_code, desc)))
        return data.get("result")

    def send(self, text: str) -> None:
        if not self.chat_id:
            raise NotifyError("TELEGRAM_CHAT_ID is missing in .env. Message your bot, then run: oivey-watch --find-chat-id")
        for part in chunks(text):
            self._call("sendMessage", {"chat_id": self.chat_id, "text": part, "disable_web_page_preview": True})

    def find_chats(self) -> list[dict]:
        """Chats that recently messaged the bot: [{'id', 'name', 'type'}]. Used once during setup."""
        updates = self._call("getUpdates", {"timeout": 0, "allowed_updates": ["message"]}) or []
        seen: dict[int, dict] = {}
        for u in updates:
            msg = u.get("message") or u.get("channel_post") or {}
            chat = msg.get("chat") or {}
            if "id" in chat:
                name = chat.get("title") or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) \
                    or chat.get("username") or "?"
                seen[chat["id"]] = {"id": chat["id"], "name": name, "type": chat.get("type", "?")}
        return list(seen.values())


def _telegram_hint(status: int, desc: str) -> str:
    low = desc.lower()
    if status == 401 or "unauthorized" in low:
        return f"Telegram says: {desc}. TELEGRAM_BOT_TOKEN is wrong - copy it again from @BotFather into .env."
    if "chat not found" in low:
        return (f"Telegram says: {desc}. TELEGRAM_CHAT_ID is wrong, or you never pressed Start in a chat with "
                "your bot. Message the bot, then run: oivey-watch --find-chat-id")
    if "blocked by the user" in low:
        return f"Telegram says: {desc}. Unblock your bot in Telegram."
    if status == 409:
        return f"Telegram says: {desc}. Another program is reading this bot's updates (webhook set?)."
    return f"Telegram says: {desc}"


# Windows toast via the built-in WinRT API in Windows PowerShell 5.1 (pwsh 7 can't load it).
# Title/body are passed in environment variables and XML-escaped inside PowerShell, so alert text
# can never be interpreted as script.
_TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [System.Security.SecurityElement]::Escape($env:OIVEY_TOAST_TITLE)
$b = [System.Security.SecurityElement]::Escape($env:OIVEY_TOAST_BODY)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template=`"ToastGeneric`"><text>$t</text><text>$b</text></binding></visual></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


class DesktopNotifier:
    """Windows 10/11 notification. Best effort: turn on with OIVEY_DESKTOP_NOTIFY=1 in .env."""

    name = "desktop"

    def __init__(self, runner: Callable[..., Any] = subprocess.run) -> None:
        self._run = runner

    def send(self, text: str) -> None:
        if sys.platform != "win32":
            raise NotifyError("Desktop notifications are Windows-only.")
        title, _, body = text.partition("\n")
        env = dict(os.environ, OIVEY_TOAST_TITLE=title[:120], OIVEY_TOAST_BODY=body[:600])
        try:
            res = self._run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _TOAST_PS],
                env=env, capture_output=True, text=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NotifyError(f"Desktop notification failed: {exc}") from None
        if res.returncode != 0:
            raise NotifyError(f"Desktop notification failed: {(res.stderr or '').strip()[:300]}")


def build_notifiers(settings) -> tuple[list[Notifier], list[str]]:
    """Configured channels + human notes about what's missing."""
    out: list[Notifier] = []
    notes: list[str] = []
    if settings.telegram_bot_token:
        out.append(TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id))
        if not settings.telegram_chat_id:
            notes.append("TELEGRAM_CHAT_ID missing: message your bot, then run oivey-watch --find-chat-id")
    else:
        notes.append("Telegram off: put TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env (see README)")
    if getattr(settings, "desktop_notify", False):
        out.append(DesktopNotifier())
    return out, notes
