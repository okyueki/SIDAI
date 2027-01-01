"""HTTP client for self-hosted Evolution API v2 (evolution-foundation/evolution-api)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

from mobilejkn.config import EvolutionConfig


class EvolutionApiError(Exception):
    """Raised when an Evolution API request fails or returns an error status."""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status

    @property
    def is_auth_error(self) -> bool:
        return self.http_status in {401, 403}


class EvolutionClient:
    """Pooled HTTP client for Evolution API v2 instance, group, presence, and text endpoints."""

    def __init__(
        self,
        config: EvolutionConfig,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        if session is not None:
            self._session = session
        else:
            self._session = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
            self._session.mount("http://", adapter)
            self._session.mount("https://", adapter)

    def close(self) -> None:
        self._session.close()

    @property
    def is_configured(self) -> bool:
        return bool(
            self._config.enabled
            and self._config.base_url.strip()
            and self._config.api_key.strip()
            and self._config.instance_name.strip()
        )

    def _base_url(self) -> str:
        return self._config.base_url.strip().rstrip("/")

    def _instance_path(self) -> str:
        name = self._config.instance_name.strip()
        if not name:
            raise EvolutionApiError("Evolution instance_name belum dikonfigurasi.")
        return quote(name, safe="")

    def _headers(self) -> dict[str, str]:
        return {
            "apikey": self._config.api_key.strip(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        base = self._base_url()
        if not base:
            raise EvolutionApiError("Evolution base_url belum dikonfigurasi.")
        url = f"{base}{path}"
        try:
            resp = self._session.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=max(1, int(self._config.timeout_seconds)),
                verify=bool(self._config.verify_ssl),
            )
        except requests.RequestException as exc:
            raise EvolutionApiError(f"Gagal menghubungi Evolution API: {exc}") from exc

        if resp.status_code >= 400:
            detail = ""
            try:
                payload = resp.json()
                if isinstance(payload, dict):
                    detail = str(payload.get("message") or payload.get("error") or "")
            except ValueError:
                detail = resp.text[:200]
            msg = f"Evolution API HTTP {resp.status_code}"
            if detail:
                msg = f"{msg}: {detail}"
            raise EvolutionApiError(msg, http_status=resp.status_code)

        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return {"raw": resp.text}

    def get_connection_state(self) -> str:
        """Return normalized instance connection state (e.g. 'open', 'connecting', 'close')."""
        inst = self._instance_path()
        data = self._request("GET", f"/instance/connectionState/{inst}")
        if isinstance(data, dict):
            nested = data.get("instance")
            if isinstance(nested, dict) and nested.get("state") is not None:
                return str(nested["state"]).strip().lower()
            if data.get("state") is not None:
                return str(data["state"]).strip().lower()
        return "unknown"

    def fetch_all_groups(self) -> list[dict[str, Any]]:
        """Fetch WhatsApp groups joined by the instance without participant lists."""
        inst = self._instance_path()
        data = self._request(
            "GET",
            f"/group/fetchAllGroups/{inst}",
            params={"getParticipants": "false"},
        )
        raw_items: list[Any]
        if isinstance(data, list):
            raw_items = data
        elif isinstance(data, dict) and isinstance(data.get("groups"), list):
            raw_items = data["groups"]
        else:
            raw_items = []

        groups: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            jid = str(item.get("id") or item.get("jid") or "").strip()
            if not jid:
                continue
            subject = str(item.get("subject") or item.get("name") or jid).strip()
            size_val = item.get("size")
            try:
                size = int(size_val) if size_val is not None else 0
            except (TypeError, ValueError):
                size = 0
            groups.append({"jid": jid, "subject": subject, "size": size})

        groups.sort(key=lambda g: g["subject"].casefold())
        return groups

    def send_presence(self, number: str, delay_ms: int, presence: str = "composing") -> Any:
        """Send chat presence (e.g. 'composing') before message delivery."""
        inst = self._instance_path()
        return self._request(
            "POST",
            f"/chat/sendPresence/{inst}",
            json_body={
                "number": number.strip(),
                "delay": max(0, int(delay_ms)),
                "presence": presence,
            },
        )

    def send_text(
        self,
        number: str,
        text: str,
        *,
        delay_ms: int = 0,
        link_preview: bool = False,
        mentioned: list[str] | None = None,
    ) -> Any:
        """Send a text message via Evolution API v2."""
        inst = self._instance_path()
        body: dict[str, Any] = {
            "number": number.strip(),
            "text": text,
            "linkPreview": bool(link_preview),
        }
        if delay_ms > 0:
            body["delay"] = int(delay_ms)
        if mentioned:
            body["mentioned"] = list(mentioned)
        return self._request("POST", f"/message/sendText/{inst}", json_body=body)
