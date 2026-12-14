"""HTTP client for Orthanc PACS REST API (DICOM Router forwarding)."""

from __future__ import annotations

from contextlib import suppress
from datetime import date
import re
import threading
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import requests
import urllib3

from mobilejkn.config import OrthancConfig

_ORTHANC_STUDY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ORTHANC_MODALITY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _validate_study_id(study_id: str) -> str:
    """Ensure an Orthanc Study ID is a single safe path segment."""
    clean_id = study_id.strip()
    if not clean_id:
        raise ValueError("Study ID Orthanc kosong.")
    if not _ORTHANC_STUDY_ID_RE.fullmatch(clean_id):
        raise ValueError("Study ID Orthanc tidak valid.")
    return clean_id


def _validate_modality(modality: str) -> str:
    """Ensure an Orthanc modality name is a single safe path segment."""
    clean_mod = modality.strip()
    if not clean_mod:
        raise ValueError("Modality Orthanc kosong.")
    if ".." in clean_mod or not _ORTHANC_MODALITY_RE.fullmatch(clean_mod):
        raise ValueError("Modality Orthanc tidak valid.")
    return clean_mod


def _build_orthanc_base_url(raw_url: str, port: int) -> str:
    """Normalize Orthanc base URL, appending ``port`` only when not already in netloc."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlsplit(cleaned)
    netloc = parsed.netloc
    if netloc and ":" not in netloc.rsplit("]", 1)[-1]:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path.rstrip("/"), "", ""))


class OrthancClient:
    """Thread-safe Orthanc PACS REST client matching Khanza's ApiOrthanc behavior."""

    def __init__(
        self,
        config: OrthancConfig,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._injected_session = session
        self._thread_local = threading.local()
        self._owned_sessions: list[requests.Session] = []
        self._sessions_lock = threading.Lock()
        if not config.verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def is_enabled(self) -> bool:
        """Return True when Orthanc sync is enabled and URL is configured."""
        return bool(self._config.enabled and self._config.url.strip())

    def is_configured(self) -> bool:
        """Return True when Orthanc URL is filled (for manual UI crosscheck)."""
        return bool(self.base_url())

    @property
    def auto_update_accession(self) -> bool:
        """Return True when safe 1-to-1 automatic AccessionNumber update is enabled."""
        return bool(self._config.auto_update_accession)

    @property
    def modality(self) -> str:
        """Return the configured target modality name."""
        return (self._config.modality or "DICOMROUTER").strip() or "DICOMROUTER"

    def base_url(self) -> str:
        return _build_orthanc_base_url(self._config.url, self._config.port)

    def _get_session(self) -> requests.Session:
        if self._injected_session is not None:
            return self._injected_session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._thread_local.session = sess
            with self._sessions_lock:
                self._owned_sessions.append(sess)
        return sess

    def _auth(self) -> tuple[str, str] | None:
        user = self._config.username.strip()
        password = self._config.password
        if user or password:
            return (user, password)
        return None

    def close(self) -> None:
        """Close underlying HTTP sessions cleanly."""
        if self._injected_session is not None:
            close_fn = getattr(self._injected_session, "close", None)
            if callable(close_fn):
                with suppress(Exception):
                    close_fn()
            return
        with self._sessions_lock:
            sessions = list(self._owned_sessions)
            self._owned_sessions.clear()
        for sess in sessions:
            with suppress(Exception):
                sess.close()

    def find_studies(
        self, patient_id: str | None, tgl1: date, tgl2: date
    ) -> list[dict[str, Any]]:
        """Query Orthanc ``POST /tools/find`` for Study objects matching StudyDate and optional PatientID."""
        base = self.base_url()
        if not base:
            raise ValueError("URL Orthanc belum diisi.")
        query: dict[str, str] = {"StudyDate": f"{tgl1:%Y%m%d}-{tgl2:%Y%m%d}"}
        clean_pid = (patient_id or "").strip()
        if clean_pid:
            query["PatientID"] = clean_pid
        payload = {"Level": "Study", "Expand": True, "Query": query}
        resp = self._get_session().post(
            f"{base}/tools/find",
            json=payload,
            auth=self._auth(),
            timeout=self._config.timeout_seconds,
            verify=self._config.verify_ssl,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []

    def modify_accession(self, study_id: str, accession_number: str) -> str:
        """Update DICOM ``AccessionNumber`` on an Orthanc study and return the new Study ID."""
        base = self.base_url()
        if not base:
            raise ValueError("URL Orthanc belum diisi.")
        clean_id = _validate_study_id(study_id)
        clean_acc = accession_number.strip()
        if not clean_acc:
            raise ValueError("Accession Number tidak boleh kosong.")
        payload = {
            "Replace": {"AccessionNumber": clean_acc},
            "KeepSource": False,
        }
        safe_id = quote(clean_id, safe="")
        resp = self._get_session().post(
            f"{base}/studies/{safe_id}/modify",
            json=payload,
            auth=self._auth(),
            timeout=self._config.timeout_seconds,
            verify=self._config.verify_ssl,
        )
        resp.raise_for_status()
        try:
            data = resp.json()
            if isinstance(data, dict):
                new_id = str(data.get("ID") or "").strip()
                if new_id:
                    return new_id
        except ValueError:
            pass
        return clean_id

    def send_study_to_modality(self, study_id: str, modality: str | None = None) -> dict[str, Any]:
        """Forward an Orthanc Study ID via ``POST /modalities/{modality}/store``."""
        base = self.base_url()
        if not base:
            raise ValueError("URL Orthanc belum diisi.")
        clean_id = _validate_study_id(study_id)
        target_modality = _validate_modality(modality or self.modality)
        safe_modality = quote(target_modality, safe="")
        resp = self._get_session().post(
            f"{base}/modalities/{safe_modality}/store",
            json=[clean_id],
            auth=self._auth(),
            timeout=self._config.timeout_seconds,
            verify=self._config.verify_ssl,
        )
        resp.raise_for_status()
        try:
            data = resp.json()
            return data if isinstance(data, dict) else {"result": data}
        except ValueError:
            return {}

    def test_connection(self) -> tuple[bool, str]:
        """Verify Orthanc REST API connectivity via ``GET /system`` and check target modality."""
        base = self.base_url()
        if not base:
            return (False, "URL Orthanc belum diisi.")
        try:
            resp = self._get_session().get(
                f"{base}/system",
                auth=self._auth(),
                timeout=self._config.timeout_seconds,
                verify=self._config.verify_ssl,
            )
            resp.raise_for_status()
            data = resp.json()
            name = str(data.get("Name") or "Orthanc").strip() if isinstance(data, dict) else "Orthanc"
        except Exception as exc:
            return (False, str(exc))

        target_modality = self.modality
        try:
            mod_resp = self._get_session().get(
                f"{base}/modalities",
                auth=self._auth(),
                timeout=self._config.timeout_seconds,
                verify=self._config.verify_ssl,
            )
            mod_resp.raise_for_status()
            mods = mod_resp.json()
            if isinstance(mods, list):
                mod_names = {str(m).strip() for m in mods if str(m).strip()}
                if target_modality in mod_names:
                    return (
                        True,
                        f"Koneksi Orthanc berhasil ({name}, modality '{target_modality}' terdaftar).",
                    )
                avail = ", ".join(sorted(mod_names)) or "(kosong)"
                return (
                    False,
                    f"Koneksi Orthanc berhasil ({name}), tetapi modality '{target_modality}' belum terdaftar (tersedia: {avail}).",
                )
        except Exception:
            pass
        return (True, f"Koneksi Orthanc berhasil ({name}).")
