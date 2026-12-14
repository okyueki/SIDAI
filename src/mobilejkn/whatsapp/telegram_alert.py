"""Lightweight Telegram Bot API client for IT fallback alerts."""

from __future__ import annotations

from html import escape
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from mobilejkn.config import TelegramConfig


class TelegramAlertClient:
    """Sends HTML-formatted operational alerts and detects recent chat IDs via Telegram Bot API."""

    def __init__(
        self,
        config: TelegramConfig,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        if session is not None:
            self._session = session
        else:
            self._session = requests.Session()
            adapter = HTTPAdapter(pool_connections=2, pool_maxsize=4)
            self._session.mount("https://", adapter)

    def close(self) -> None:
        self._session.close()

    @property
    def is_configured(self) -> bool:
        return bool(
            self._config.enabled
            and self._config.bot_token.strip()
            and self._config.chat_id.strip()
        )

    def send_alert(self, title: str, detail: str) -> dict[str, Any]:
        """Send an alert message, returning ``{'ok': bool, 'error': str | None}`` without raising."""
        if not self.is_configured:
            return {"ok": False, "error": "Telegram belum dikonfigurasi/diaktifkan."}

        token = self._config.bot_token.strip()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        text = f"<b>{escape(title)}</b>\n{escape(detail)}"
        payload: dict[str, Any] = {
            "chat_id": self._config.chat_id.strip(),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        thread_id = self._config.thread_id.strip()
        if thread_id:
            try:
                payload["message_thread_id"] = int(thread_id)
            except ValueError:
                pass

        try:
            resp = self._session.post(
                url,
                json=payload,
                timeout=max(1, int(self._config.timeout_seconds)),
            )
            if resp.status_code >= 400:
                return {"ok": False, "error": f"Telegram HTTP {resp.status_code}: {resp.text[:160]}"}
            data = resp.json() if resp.content else {}
            if isinstance(data, dict) and data.get("ok") is True:
                return {"ok": True, "error": None}
            return {"ok": False, "error": str(data)}
        except (requests.RequestException, ValueError) as exc:
            safe_err = str(exc).replace(token, "***") if token else str(exc)
            return {"ok": False, "error": safe_err}

    def fetch_recent_chats(self) -> list[dict[str, Any]]:
        """Read recent chats/topics from Bot API ``getUpdates`` so admins can pick Chat ID easily."""
        token = self._config.bot_token.strip()
        if not token:
            raise ValueError("Bot Token Telegram belum diisi di config.json / .env.")
        url = f"https://api.telegram.org/bot{token}/getUpdates"
        try:
            resp = self._session.get(
                url,
                params={"limit": 20},
                timeout=max(1, int(self._config.timeout_seconds)),
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Telegram HTTP {resp.status_code}: {resp.text[:160]}")
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            safe_err = str(exc).replace(token, "***") if token else str(exc)
            raise RuntimeError(safe_err) from exc

        seen: dict[tuple[str, str], dict[str, Any]] = {}
        for upd in data.get("result") or []:
            msg = upd.get("message") or upd.get("channel_post") or {}
            chat = msg.get("chat") or {}
            cid = str(chat.get("id") or "").strip()
            if not cid:
                continue
            tid = str(msg.get("message_thread_id") or "").strip()
            title = str(
                chat.get("title")
                or " ".join(p for p in (chat.get("first_name"), chat.get("last_name")) if p)
                or chat.get("username")
                or cid
            ).strip()
            seen[(cid, tid)] = {
                "chat_id": cid,
                "thread_id": tid,
                "title": title,
                "type": str(chat.get("type") or ""),
            }
        return list(seen.values())
