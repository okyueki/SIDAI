"""SQLite WAL store for SIDAI Go Windows Endpoint Agent (sidai-service / rs-agent)."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any

from mobilejkn.auth.store import _dict_factory, _hash_token as _hash_key, _iso_utc, _parse_iso, _utc_now

ALLOWED_COMMAND_TYPES = frozenset({"list_processes", "capture_desktop", "stream_screen", "kill_pid", "restart_pc"})
ONLINE_THRESHOLD_SECONDS = 45
COMMAND_TTL_SECONDS = 300
_PRUNE_INTERVAL_SECONDS = 3600
_MAX_RATE_BUCKETS = 1000
_REGISTER_RATE_LIMIT = 20
_REGISTER_RATE_WINDOW = 60

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL DEFAULT '',
    identity_conflict INTEGER NOT NULL DEFAULT 0,
    api_key_hash TEXT NOT NULL,
    hostname TEXT NOT NULL DEFAULT '',
    computer_name TEXT NOT NULL DEFAULT '',
    display_label TEXT NOT NULL DEFAULT '',
    room TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    mac_address TEXT NOT NULL DEFAULT '',
    agent_version TEXT NOT NULL DEFAULT '',
    is_critical INTEGER NOT NULL DEFAULT 0,
    operating_hours_json TEXT NOT NULL DEFAULT '',
    hardware_json TEXT NOT NULL DEFAULT '{}',
    critical_software_json TEXT NOT NULL DEFAULT '[]',
    usb_json TEXT NOT NULL DEFAULT '{}',
    sensors_json TEXT NOT NULL DEFAULT '{}',
    suspicious_processes_json TEXT NOT NULL DEFAULT '[]',
    inventory_hash TEXT NOT NULL DEFAULT '',
    cpu_percent REAL NOT NULL DEFAULT 0,
    ram_percent REAL NOT NULL DEFAULT 0,
    disk_percent REAL NOT NULL DEFAULT 0,
    swap_percent REAL NOT NULL DEFAULT 0,
    net_in_mbps REAL NOT NULL DEFAULT 0,
    net_out_mbps REAL NOT NULL DEFAULT 0,
    net_err_rate REAL NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    jitter_ms REAL NOT NULL DEFAULT 0,
    packet_loss_percent REAL NOT NULL DEFAULT 0,
    uptime_seconds INTEGER NOT NULL DEFAULT 0,
    inventory_updated_at TEXT,
    last_seen_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_devices_fingerprint ON devices(fingerprint);
CREATE INDEX IF NOT EXISTS idx_devices_last_seen ON devices(last_seen_at);

CREATE TABLE IF NOT EXISTS device_metrics (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    cpu_percent REAL NOT NULL DEFAULT 0,
    ram_percent REAL NOT NULL DEFAULT 0,
    disk_percent REAL NOT NULL DEFAULT 0,
    swap_percent REAL NOT NULL DEFAULT 0,
    net_in_mbps REAL NOT NULL DEFAULT 0,
    net_out_mbps REAL NOT NULL DEFAULT 0,
    net_err_rate REAL NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    jitter_ms REAL NOT NULL DEFAULT 0,
    packet_loss_percent REAL NOT NULL DEFAULT 0,
    uptime_seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, ts)
);
CREATE INDEX IF NOT EXISTS idx_device_metrics_ts ON device_metrics(device_id, ts DESC);

CREATE TABLE IF NOT EXISTS device_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    result_json TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    sent_at TEXT,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_device_commands_dev_status ON device_commands(device_id, status);

CREATE TABLE IF NOT EXISTS device_alerts (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    alert_type TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    last_sent_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, alert_type, target)
);

CREATE TABLE IF NOT EXISTS agent_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class AgentError(ValueError):
    """Raised on agent receiver validation, auth, or state errors."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def resolve_agent_db_path(configured: str = "") -> Path:
    """Resolve writable SQLite path for endpoint agent storage."""
    raw = (
        (configured or "").strip()
        or os.environ.get("SIDAI_AGENT_DB_PATH", "").strip()
        or os.environ.get("MJKN_AGENT_DB_PATH", "").strip()
    )
    if raw:
        return Path(raw)
    if Path("/app/data").is_dir():
        return Path("/app/data/agents.db")
    return Path(__file__).resolve().parents[3] / "data" / "agents.db"


def _minute_bucket_iso(dt: datetime) -> str:
    return _iso_utc(dt.replace(second=0, microsecond=0))


def _json_dumps(value: Any, fallback: str = "{}") -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return fallback


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def compute_fingerprint(device_uuid: str, hardware: dict[str, Any] | None) -> str:
    """Derive stable hardware fingerprint from serial_number + motherboard (fallback uuid)."""
    hw = hardware if isinstance(hardware, dict) else {}
    serial = str(hw.get("serial_number") or "").strip().lower()
    mb = str(hw.get("motherboard") or "").strip().lower()
    base = f"{serial}|{mb}" if (serial or mb) else f"uuid:{(device_uuid or '').strip().lower()}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def compute_inventory_hash(
    *,
    hardware: dict[str, Any],
    critical_software: list[Any],
    usb: dict[str, Any],
    sensors: dict[str, Any],
    suspicious_processes: list[Any],
) -> str:
    """Hash inventory payload so heartbeat skips rewriting unchanged JSON columns."""
    blob = _json_dumps(
        {
            "hardware": hardware,
            "critical_software": critical_software,
            "usb": usb,
            "sensors": sensors,
            "suspicious_processes": suspicious_processes,
        }
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _is_online(last_seen_at: str | None, now_dt: datetime | None = None) -> bool:
    seen = _parse_iso(last_seen_at)
    if seen is None:
        return False
    ref = now_dt or _utc_now()
    return (ref - seen).total_seconds() <= ONLINE_THRESHOLD_SECONDS


class AgentStore:
    """Thread-safe SQLite WAL store for registered Windows endpoint agents."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        metrics_retention_days: int = 7,
        disk_alert_percent: int = 90,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else resolve_agent_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.metrics_retention_days = max(1, int(metrics_retention_days))
        self.disk_alert_percent = max(50, min(99, int(disk_alert_percent)))

        self._lock = threading.RLock()
        self._register_buckets: dict[str, deque[float]] = {}
        self._last_prune_mono = 0.0

        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = _dict_factory
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA_SQL)
        self._ensure_extended_columns_locked()
        self._conn.commit()

    def _ensure_extended_columns_locked(self) -> None:
        ext_cols = (
            ("swap_percent", "REAL NOT NULL DEFAULT 0"),
            ("net_in_mbps", "REAL NOT NULL DEFAULT 0"),
            ("net_out_mbps", "REAL NOT NULL DEFAULT 0"),
            ("net_err_rate", "REAL NOT NULL DEFAULT 0"),
            ("latency_ms", "REAL NOT NULL DEFAULT 0"),
            ("jitter_ms", "REAL NOT NULL DEFAULT 0"),
            ("packet_loss_percent", "REAL NOT NULL DEFAULT 0"),
        )
        for tbl in ("devices", "device_metrics"):
            existing = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            for col_name, col_def in ext_cols:
                if col_name not in existing:
                    self._conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _check_register_rate_locked(self, client_ip: str) -> None:
        now_mono = time.monotonic()
        cutoff = now_mono - _REGISTER_RATE_WINDOW
        if len(self._register_buckets) >= _MAX_RATE_BUCKETS:
            stale = [k for k, dq in self._register_buckets.items() if not dq or dq[-1] <= cutoff]
            for k in stale:
                self._register_buckets.pop(k, None)
        bucket = self._register_buckets.setdefault(client_ip or "unknown", deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= _REGISTER_RATE_LIMIT:
            raise AgentError("rate_limited", "Terlalu banyak percobaan register. Coba lagi nanti.", status_code=429)
        bucket.append(now_mono)

    def _row_to_summary(self, row: dict[str, Any], now_dt: datetime | None = None) -> dict[str, Any]:
        d = dict(row)
        online = _is_online(d["last_seen_at"], now_dt) and not d["revoked_at"]
        return {
            "id": int(d["id"]),
            "uuid": str(d["uuid"]),
            "fingerprint": str(d["fingerprint"]),
            "identity_conflict": bool(d["identity_conflict"]),
            "hostname": str(d["hostname"]),
            "computer_name": str(d["computer_name"]),
            "display_label": str(d["display_label"] or d["computer_name"] or d["hostname"]),
            "room": str(d["room"]),
            "ip_address": str(d["ip_address"]),
            "mac_address": str(d["mac_address"]),
            "agent_version": str(d["agent_version"]),
            "is_critical": bool(d["is_critical"]),
            "operating_hours": _json_loads(d["operating_hours_json"], None),
            "cpu_percent": round(float(d["cpu_percent"] or 0.0), 1),
            "ram_percent": round(float(d["ram_percent"] or 0.0), 1),
            "disk_percent": round(float(d["disk_percent"] or 0.0), 1),
            "swap_percent": round(float(d.get("swap_percent") or 0.0), 1),
            "net_in_mbps": round(float(d.get("net_in_mbps") or 0.0), 2),
            "net_out_mbps": round(float(d.get("net_out_mbps") or 0.0), 2),
            "net_err_rate": round(float(d.get("net_err_rate") or 0.0), 2),
            "latency_ms": round(float(d.get("latency_ms") or 0.0), 2),
            "jitter_ms": round(float(d.get("jitter_ms") or 0.0), 2),
            "packet_loss_percent": round(float(d.get("packet_loss_percent") or 0.0), 1),
            "uptime_seconds": int(d["uptime_seconds"] or 0),
            "online": online,
            "disk_warn": float(d["disk_percent"] or 0.0) >= self.disk_alert_percent,
            "revoked_at": d["revoked_at"],
            "inventory_updated_at": d["inventory_updated_at"],
            "last_seen_at": d["last_seen_at"],
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }

    def _row_to_detail(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        item = self._row_to_summary(row)
        item["hardware"] = _json_loads(d["hardware_json"], {})
        item["critical_software"] = _json_loads(d["critical_software_json"], [])
        item["usb"] = _json_loads(d["usb_json"], {})
        item["sensors"] = _json_loads(d["sensors_json"], {})
        item["suspicious_processes"] = _json_loads(d["suspicious_processes_json"], [])
        return item

    def _row_to_command(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        return {
            "id": int(d["id"]),
            "device_id": int(d["device_id"]),
            "type": str(d["type"]),
            "payload": _json_loads(d["payload_json"], {}),
            "status": str(d["status"]),
            "result": _json_loads(d["result_json"], None) if d["result_json"] else None,
            "error_message": str(d["error_message"] or ""),
            "created_at": d["created_at"],
            "sent_at": d["sent_at"],
            "completed_at": d["completed_at"],
        }

    def register_device(
        self,
        payload: dict[str, Any],
        *,
        existing_api_key: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        """Register a new agent or re-register an existing device safely (anti-takeover)."""
        device_uuid = str(payload.get("uuid") or "").strip()
        if not device_uuid or len(device_uuid) > 128:
            raise AgentError("invalid_uuid", "Field 'uuid' wajib diisi (maks 128 karakter).", status_code=400)

        hardware = payload.get("hardware") if isinstance(payload.get("hardware"), dict) else {}
        critical_software = (
            payload.get("critical_software") if isinstance(payload.get("critical_software"), list) else []
        )
        usb = payload.get("usb") if isinstance(payload.get("usb"), dict) else {}
        sensors = payload.get("sensors") if isinstance(payload.get("sensors"), dict) else {}
        suspicious = (
            payload.get("suspicious_processes") if isinstance(payload.get("suspicious_processes"), list) else []
        )

        fp = compute_fingerprint(device_uuid, hardware)
        inv_hash = compute_inventory_hash(
            hardware=hardware,
            critical_software=critical_software,
            usb=usb,
            sensors=sensors,
            suspicious_processes=suspicious,
        )
        now = _iso_utc(_utc_now())

        with self._lock:
            self._check_register_rate_locked(client_ip)
            existing = self._conn.execute(
                "SELECT * FROM devices WHERE uuid = ?",
                (device_uuid,),
            ).fetchone()

            if existing is not None:
                if existing["revoked_at"]:
                    raise AgentError(
                        "device_revoked",
                        "Perangkat telah dicabut aksesnya oleh Admin IT.",
                        status_code=403,
                    )
                if not existing_api_key or not hmac.compare_digest(
                    _hash_key(existing_api_key), str(existing["api_key_hash"])
                ):
                    raise AgentError(
                        "re_register_requires_key",
                        "Perangkat sudah terdaftar. Kirim Bearer api_key lama atau minta persetujuan Admin IT.",
                        status_code=409,
                    )
                new_api_key = secrets.token_urlsafe(32)
                self._conn.execute(
                    """
                    UPDATE devices SET
                        fingerprint = ?, api_key_hash = ?, hostname = ?, computer_name = ?,
                        ip_address = ?, mac_address = ?, agent_version = ?,
                        hardware_json = ?, critical_software_json = ?, usb_json = ?,
                        sensors_json = ?, suspicious_processes_json = ?, inventory_hash = ?,
                        inventory_updated_at = ?, last_seen_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        fp,
                        _hash_key(new_api_key),
                        str(payload.get("hostname") or "")[:120],
                        str(payload.get("computer_name") or "")[:120],
                        str(payload.get("ip_address") or "")[:64],
                        str(payload.get("mac_address") or "")[:64],
                        str(payload.get("agent_version") or "")[:64],
                        _json_dumps(hardware, "{}"),
                        _json_dumps(critical_software, "[]"),
                        _json_dumps(usb, "{}"),
                        _json_dumps(sensors, "{}"),
                        _json_dumps(suspicious, "[]"),
                        inv_hash,
                        now,
                        now,
                        now,
                        int(existing["id"]),
                    ),
                )
                self._conn.commit()
                return {
                    "device_id": int(existing["id"]),
                    "uuid": device_uuid,
                    "api_key": new_api_key,
                }

            # Detect duplicate hardware fingerprint (e.g., cloned OS images).
            conflict_row = self._conn.execute(
                "SELECT id FROM devices WHERE fingerprint = ? AND uuid != ? AND revoked_at IS NULL LIMIT 1",
                (fp, device_uuid),
            ).fetchone()
            identity_conflict = 1 if conflict_row else 0

            new_api_key = secrets.token_urlsafe(32)
            cur = self._conn.execute(
                """
                INSERT INTO devices (
                    uuid, fingerprint, identity_conflict, api_key_hash,
                    hostname, computer_name, ip_address, mac_address, agent_version,
                    hardware_json, critical_software_json, usb_json, sensors_json,
                    suspicious_processes_json, inventory_hash,
                    inventory_updated_at, last_seen_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_uuid,
                    fp,
                    identity_conflict,
                    _hash_key(new_api_key),
                    str(payload.get("hostname") or "")[:120],
                    str(payload.get("computer_name") or "")[:120],
                    str(payload.get("ip_address") or "")[:64],
                    str(payload.get("mac_address") or "")[:64],
                    str(payload.get("agent_version") or "")[:64],
                    _json_dumps(hardware, "{}"),
                    _json_dumps(critical_software, "[]"),
                    _json_dumps(usb, "{}"),
                    _json_dumps(sensors, "{}"),
                    _json_dumps(suspicious, "[]"),
                    inv_hash,
                    now,
                    now,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return {
                "device_id": int(cur.lastrowid),
                "uuid": device_uuid,
                "api_key": new_api_key,
            }

    def authenticate_device_id(self, raw_api_key: str) -> int:
        with self._lock:
            dev = self._authenticate_device_locked(raw_api_key)
            return int(dev["id"])

    def _authenticate_device_locked(self, raw_api_key: str) -> dict[str, Any]:
        if not raw_api_key:
            raise AgentError("unauthorized", "Header Authorization: Bearer <api_key> wajib diisi.", status_code=401)
        key_hash = _hash_key(raw_api_key)
        row = self._conn.execute(
            "SELECT * FROM devices WHERE api_key_hash = ?",
            (key_hash,),
        ).fetchone()
        if not row or not hmac.compare_digest(key_hash, str(row["api_key_hash"])):
            raise AgentError("unauthorized", "API key agent tidak valid.", status_code=401)
        if row["revoked_at"]:
            raise AgentError("device_revoked", "Perangkat telah dicabut aksesnya.", status_code=403)
        return row

    def _expire_stale_commands_locked(self, now_dt: datetime) -> None:
        cutoff = _iso_utc(now_dt - timedelta(seconds=COMMAND_TTL_SECONDS))
        self._conn.execute(
            """
            UPDATE device_commands
            SET status = 'expired', error_message = 'Command kedaluwarsa (>5 menit).', completed_at = ?
            WHERE (status = 'pending' AND created_at <= ?)
               OR (status = 'sent' AND sent_at <= ?)
            """,
            (_iso_utc(now_dt), cutoff, cutoff),
        )

    def record_heartbeat(self, raw_api_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Store 1-min aggregated metrics, update inventory only on change, and pop pending commands."""
        now_dt = _utc_now()
        now = _iso_utc(now_dt)
        bucket_ts = _minute_bucket_iso(now_dt)

        cpu_pct = float(payload.get("cpu_percent") or 0.0)
        ram_pct = float(payload.get("ram_percent") or 0.0)
        disk_pct = float(payload.get("disk_percent") or 0.0)
        swap_pct = float(payload.get("swap_percent") or 0.0)
        net_in = max(0.0, float(payload.get("net_in_mbps") or 0.0))
        net_out = max(0.0, float(payload.get("net_out_mbps") or 0.0))
        net_err = max(0.0, float(payload.get("net_err_rate") or 0.0))
        lat_ms = max(0.0, float(payload.get("latency_ms") or 0.0))
        jit_ms = max(0.0, float(payload.get("jitter_ms") or 0.0))
        loss_pct = max(0.0, min(100.0, float(payload.get("packet_loss_percent") or 0.0)))
        uptime_s = max(0, int(payload.get("uptime_seconds") or 0))

        with self._lock:
            dev = self._authenticate_device_locked(raw_api_key)
            dev_id = int(dev["id"])

            # Merge subset hardware sent by Heartbeat over existing hardware JSON so full fields stay intact.
            prev_hw = _json_loads(dev["hardware_json"], {})
            hb_hw = payload.get("hardware") if isinstance(payload.get("hardware"), dict) else {}
            merged_hw = {**prev_hw, **{k: v for k, v in hb_hw.items() if v not in (None, "")}}
            critical_software = (
                payload.get("critical_software")
                if isinstance(payload.get("critical_software"), list)
                else _json_loads(dev["critical_software_json"], [])
            )
            usb = (
                payload.get("usb")
                if isinstance(payload.get("usb"), dict)
                else _json_loads(dev["usb_json"], {})
            )
            sensors = (
                payload.get("sensors")
                if isinstance(payload.get("sensors"), dict)
                else _json_loads(dev["sensors_json"], {})
            )
            suspicious = (
                payload.get("suspicious_processes")
                if isinstance(payload.get("suspicious_processes"), list)
                else _json_loads(dev["suspicious_processes_json"], [])
            )
            inv_hash = compute_inventory_hash(
                hardware=merged_hw,
                critical_software=critical_software,
                usb=usb,
                sensors=sensors,
                suspicious_processes=suspicious,
            )

            if inv_hash != str(dev["inventory_hash"]):
                self._conn.execute(
                    """
                    UPDATE devices SET
                        hostname = ?, computer_name = ?, ip_address = ?, mac_address = ?, agent_version = ?,
                        hardware_json = ?, critical_software_json = ?, usb_json = ?,
                        sensors_json = ?, suspicious_processes_json = ?, inventory_hash = ?,
                        inventory_updated_at = ?,
                        cpu_percent = ?, ram_percent = ?, disk_percent = ?,
                        swap_percent = ?, net_in_mbps = ?, net_out_mbps = ?, net_err_rate = ?,
                        latency_ms = ?, jitter_ms = ?, packet_loss_percent = ?,
                        uptime_seconds = ?,
                        last_seen_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(payload.get("hostname") or dev["hostname"])[:120],
                        str(payload.get("computer_name") or dev["computer_name"])[:120],
                        str(payload.get("ip_address") or dev["ip_address"])[:64],
                        str(payload.get("mac_address") or dev["mac_address"])[:64],
                        str(payload.get("agent_version") or dev["agent_version"])[:64],
                        _json_dumps(merged_hw, "{}"),
                        _json_dumps(critical_software, "[]"),
                        _json_dumps(usb, "{}"),
                        _json_dumps(sensors, "{}"),
                        _json_dumps(suspicious, "[]"),
                        inv_hash,
                        now,
                        cpu_pct,
                        ram_pct,
                        disk_pct,
                        swap_pct,
                        net_in,
                        net_out,
                        net_err,
                        lat_ms,
                        jit_ms,
                        loss_pct,
                        uptime_s,
                        now,
                        now,
                        dev_id,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE devices SET
                        hostname = ?, computer_name = ?, ip_address = ?, mac_address = ?, agent_version = ?,
                        cpu_percent = ?, ram_percent = ?, disk_percent = ?,
                        swap_percent = ?, net_in_mbps = ?, net_out_mbps = ?, net_err_rate = ?,
                        latency_ms = ?, jitter_ms = ?, packet_loss_percent = ?,
                        uptime_seconds = ?,
                        last_seen_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(payload.get("hostname") or dev["hostname"])[:120],
                        str(payload.get("computer_name") or dev["computer_name"])[:120],
                        str(payload.get("ip_address") or dev["ip_address"])[:64],
                        str(payload.get("mac_address") or dev["mac_address"])[:64],
                        str(payload.get("agent_version") or dev["agent_version"])[:64],
                        cpu_pct,
                        ram_pct,
                        disk_pct,
                        swap_pct,
                        net_in,
                        net_out,
                        net_err,
                        lat_ms,
                        jit_ms,
                        loss_pct,
                        uptime_s,
                        now,
                        now,
                        dev_id,
                    ),
                )

            # 1-minute aggregated upsert keeps 100 PCs x 7 days at ~1M rows.
            self._conn.execute(
                """
                INSERT INTO device_metrics (
                    device_id, ts, cpu_percent, ram_percent, disk_percent,
                    swap_percent, net_in_mbps, net_out_mbps, net_err_rate,
                    latency_ms, jitter_ms, packet_loss_percent, uptime_seconds
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, ts) DO UPDATE SET
                    cpu_percent = excluded.cpu_percent,
                    ram_percent = excluded.ram_percent,
                    disk_percent = excluded.disk_percent,
                    swap_percent = excluded.swap_percent,
                    net_in_mbps = excluded.net_in_mbps,
                    net_out_mbps = excluded.net_out_mbps,
                    net_err_rate = excluded.net_err_rate,
                    latency_ms = excluded.latency_ms,
                    jitter_ms = excluded.jitter_ms,
                    packet_loss_percent = excluded.packet_loss_percent,
                    uptime_seconds = excluded.uptime_seconds
                """,
                (
                    dev_id, bucket_ts, cpu_pct, ram_pct, disk_pct,
                    swap_pct, net_in, net_out, net_err,
                    lat_ms, jit_ms, loss_pct, uptime_s,
                ),
            )

            self._expire_stale_commands_locked(now_dt)
            cmd_rows = self._conn.execute(
                """
                SELECT id, type, payload_json FROM device_commands
                WHERE device_id = ? AND status = 'pending'
                ORDER BY id ASC LIMIT 10
                """,
                (dev_id,),
            ).fetchall()
            pending_commands: list[dict[str, Any]] = []
            for crow in cmd_rows:
                self._conn.execute(
                    "UPDATE device_commands SET status = 'sent', sent_at = ? WHERE id = ?",
                    (now, int(crow["id"])),
                )
                pending_commands.append(
                    {
                        "id": int(crow["id"]),
                        "type": str(crow["type"]),
                        "payload": _json_loads(crow["payload_json"], {}),
                    }
                )

            self._maybe_prune_locked(now_dt)
            self._conn.commit()
            return {
                "status": "ok",
                "last_seen_at": now,
                "pending_commands": pending_commands,
            }

    def report_command_result(
        self,
        raw_api_key: str,
        *,
        command_id: int,
        status: str,
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist command result idempotently, rejecting cross-device submissions."""
        clean_status = (status or "").strip().lower()
        if clean_status in {"ok", "succeeded", "completed"}:
            clean_status = "completed"
        else:
            clean_status = "failed"
        res_obj = result if isinstance(result, dict) else {}
        err_msg = str(res_obj.get("error") or "")[:500] if clean_status == "failed" else ""
        res_json = _json_dumps(res_obj, "{}")
        now = _iso_utc(_utc_now())

        with self._lock:
            dev = self._authenticate_device_locked(raw_api_key)
            dev_id = int(dev["id"])
            crow = self._conn.execute(
                "SELECT device_id, status FROM device_commands WHERE id = ?",
                (int(command_id),),
            ).fetchone()
            if not crow:
                raise AgentError("command_not_found", "Command tidak ditemukan.", status_code=404)
            if int(crow["device_id"]) != dev_id:
                raise AgentError("forbidden", "Command bukan milik perangkat ini.", status_code=403)
            # Idempotent: ignore duplicate results for already-finalized commands.
            if str(crow["status"]) in {"completed", "failed"}:
                return {"command_id": int(command_id), "status": str(crow["status"])}

            self._conn.execute(
                """
                UPDATE device_commands
                SET status = ?, result_json = ?, error_message = ?, completed_at = ?
                WHERE id = ?
                """,
                (clean_status, res_json, err_msg, now, int(command_id)),
            )
            self._conn.commit()
            return {"command_id": int(command_id), "status": clean_status}

    def get_overview(self) -> dict[str, Any]:
        now_dt = _utc_now()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM devices").fetchall()
        total = 0
        online = 0
        critical_offline = 0
        disk_warn = 0
        revoked = 0
        for row in rows:
            d = dict(row)
            if d["revoked_at"]:
                revoked += 1
                continue
            total += 1
            is_up = _is_online(d["last_seen_at"], now_dt)
            if is_up:
                online += 1
            elif int(d["is_critical"]) == 1:
                critical_offline += 1
            if float(d["disk_percent"] or 0.0) >= self.disk_alert_percent:
                disk_warn += 1
        return {
            "total": total,
            "online": online,
            "offline": total - online,
            "critical_offline": critical_offline,
            "disk_warn": disk_warn,
            "revoked": revoked,
        }

    def list_devices(
        self,
        *,
        q: str = "",
        status: str = "all",
        critical: str = "all",
    ) -> list[dict[str, Any]]:
        now_dt = _utc_now()
        where_sql = "WHERE revoked_at IS NOT NULL" if status == "revoked" else "WHERE revoked_at IS NULL"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM devices {where_sql} ORDER BY is_critical DESC, hostname ASC"
            ).fetchall()
        needle = (q or "").strip().lower()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = self._row_to_summary(row, now_dt)
            if needle:
                hay = f"{item['display_label']} {item['hostname']} {item['ip_address']} {item['mac_address']} {item['room']}".lower()
                if needle not in hay:
                    continue
            if critical == "1" and not item["is_critical"]:
                continue
            if status == "online" and not item["online"]:
                continue
            if status == "offline" and item["online"]:
                continue
            if status == "warn" and not item["disk_warn"]:
                continue
            out.append(item)
        return out

    def get_device(self, device_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM devices WHERE id = ?", (int(device_id),)).fetchone()
            return self._row_to_detail(row) if row else None

    def update_device(
        self,
        device_id: int,
        *,
        display_label: str | None = None,
        room: str | None = None,
        is_critical: bool | None = None,
        operating_hours: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM devices WHERE id = ?", (int(device_id),)).fetchone()
            if not row:
                return None
            now = _iso_utc(_utc_now())
            self._conn.execute(
                """
                UPDATE devices SET
                    display_label = ?, room = ?, is_critical = ?, operating_hours_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    str(row["display_label"] if display_label is None else display_label.strip())[:120],
                    str(row["room"] if room is None else room.strip())[:80],
                    int(row["is_critical"] if is_critical is None else (1 if is_critical else 0)),
                    str(row["operating_hours_json"]) if operating_hours is None else _json_dumps(operating_hours, ""),
                    now,
                    int(device_id),
                ),
            )
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM devices WHERE id = ?", (int(device_id),)).fetchone()
            return self._row_to_detail(updated) if updated else None

    def _recompute_conflict_locked(self, fp: str, now: str) -> None:
        if not fp:
            return
        active_same = self._conn.execute(
            "SELECT id FROM devices WHERE fingerprint = ? AND revoked_at IS NULL",
            (fp,),
        ).fetchall()
        flag = 1 if len(active_same) > 1 else 0
        for row in active_same:
            self._conn.execute(
                "UPDATE devices SET identity_conflict = ?, updated_at = ? WHERE id = ?",
                (flag, now, int(dict(row)["id"])),
            )

    def revoke_device(self, device_id: int) -> bool:
        now = _iso_utc(_utc_now())
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint FROM devices WHERE id = ? AND revoked_at IS NULL",
                (int(device_id),),
            ).fetchone()
            if row is None:
                return False
            fp = str(dict(row)["fingerprint"] or "")
            self._conn.execute(
                "UPDATE devices SET revoked_at = ?, identity_conflict = 0, updated_at = ? WHERE id = ?",
                (now, now, int(device_id)),
            )
            self._recompute_conflict_locked(fp, now)
            self._conn.commit()
            return True

    def restore_device(self, device_id: int) -> bool:
        now = _iso_utc(_utc_now())
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint FROM devices WHERE id = ? AND revoked_at IS NOT NULL",
                (int(device_id),),
            ).fetchone()
            if row is None:
                return False
            fp = str(dict(row)["fingerprint"] or "")
            self._conn.execute(
                "UPDATE devices SET revoked_at = NULL, updated_at = ? WHERE id = ?",
                (now, int(device_id)),
            )
            self._recompute_conflict_locked(fp, now)
            self._conn.commit()
            return True

    def delete_device_permanent(self, device_id: int) -> bool:
        now = _iso_utc(_utc_now())
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint FROM devices WHERE id = ?",
                (int(device_id),),
            ).fetchone()
            if row is None:
                return False
            fp = str(dict(row)["fingerprint"] or "")
            self._conn.execute("DELETE FROM devices WHERE id = ?", (int(device_id),))
            self._recompute_conflict_locked(fp, now)
            self._conn.commit()
            return True

    def get_metrics(self, device_id: int, *, hours: int = 24, max_points: int = 500) -> list[dict[str, Any]]:
        clamped_hours = 168 if int(hours) > 24 else 24
        cutoff = _iso_utc(_utc_now() - timedelta(hours=clamped_hours))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT ts, cpu_percent, ram_percent, disk_percent,
                       swap_percent, net_in_mbps, net_out_mbps, net_err_rate,
                       latency_ms, jitter_ms, packet_loss_percent, uptime_seconds
                FROM device_metrics
                WHERE device_id = ? AND ts >= ?
                ORDER BY ts ASC
                """,
                (int(device_id), cutoff),
            ).fetchall()
        items = [
            {
                "ts": str(r["ts"]),
                "cpu_percent": round(float(r["cpu_percent"]), 1),
                "ram_percent": round(float(r["ram_percent"]), 1),
                "disk_percent": round(float(r["disk_percent"]), 1),
                "swap_percent": round(float(r.get("swap_percent") or 0.0), 1),
                "net_in_mbps": round(float(r.get("net_in_mbps") or 0.0), 2),
                "net_out_mbps": round(float(r.get("net_out_mbps") or 0.0), 2),
                "net_err_rate": round(float(r.get("net_err_rate") or 0.0), 2),
                "latency_ms": round(float(r.get("latency_ms") or 0.0), 2),
                "jitter_ms": round(float(r.get("jitter_ms") or 0.0), 2),
                "packet_loss_percent": round(float(r.get("packet_loss_percent") or 0.0), 1),
                "uptime_seconds": int(r["uptime_seconds"]),
            }
            for r in rows
        ]
        if len(items) <= max_points:
            return items
        step = max(1, len(items) // max_points)
        return items[::step][:max_points]

    def queue_command(
        self,
        device_id: int,
        *,
        command_type: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctype = (command_type or "").strip()
        if ctype not in ALLOWED_COMMAND_TYPES:
            raise AgentError(
                "command_not_allowed",
                f"Command '{ctype}' ditolak di v1 (allowlist: {', '.join(sorted(ALLOWED_COMMAND_TYPES))}).",
                status_code=403,
            )
        now = _iso_utc(_utc_now())
        with self._lock:
            dev = self._conn.execute(
                "SELECT id, revoked_at FROM devices WHERE id = ?",
                (int(device_id),),
            ).fetchone()
            if not dev:
                raise AgentError("device_not_found", "Perangkat tidak ditemukan.", status_code=404)
            if dev["revoked_at"]:
                raise AgentError("device_revoked", "Perangkat telah dicabut aksesnya.", status_code=403)
            cur = self._conn.execute(
                """
                INSERT INTO device_commands (device_id, type, payload_json, status, created_at)
                VALUES (?, ?, ?, 'pending', ?)
                """,
                (int(device_id), ctype, _json_dumps(payload or {}, "{}"), now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (cur.lastrowid,)).fetchone()
            if row is None:
                raise AgentError("command_not_found", "Gagal membaca command yang baru dibuat.", status_code=500)
            return self._row_to_command(row)

    def get_command(self, device_id: int, command_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM device_commands WHERE device_id = ? AND id = ?",
                (int(device_id), int(command_id)),
            ).fetchone()
            return self._row_to_command(row) if row is not None else None

    def list_commands(self, device_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM device_commands WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                (int(device_id), lim),
            ).fetchall()
        items = [self._row_to_command(r) for r in rows]
        for item in items:
            if item["type"] == "capture_desktop" and isinstance(item["result"], dict):
                item["result"].pop("image_base64", None)
        return items

    def get_enrollment_key(self, env_key: str = "") -> tuple[str, str]:
        """Return (key, source) preferring env var, else auto-generated key stored in SQLite."""
        cleaned_env = (env_key or "").strip()
        if cleaned_env:
            return cleaned_env, "env"
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM agent_settings WHERE key = 'enrollment_key'"
            ).fetchone()
            if row and str(row["value"]).strip():
                return str(row["value"]).strip(), "auto"
            new_key = secrets.token_urlsafe(32)
            self._conn.execute(
                "INSERT INTO agent_settings (key, value, updated_at) VALUES ('enrollment_key', ?, ?)",
                (new_key, _iso_utc(_utc_now())),
            )
            self._conn.commit()
            return new_key, "auto"

    def rotate_enrollment_key(self) -> str:
        """Rotate auto-generated enrollment key in SQLite."""
        new_key = secrets.token_urlsafe(32)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO agent_settings (key, value, updated_at)
                VALUES ('enrollment_key', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (new_key, _iso_utc(_utc_now())),
            )
            self._conn.commit()
        return new_key

    def _maybe_prune_locked(self, now_dt: datetime) -> None:
        now_mono = time.monotonic()
        if now_mono - self._last_prune_mono < _PRUNE_INTERVAL_SECONDS:
            return
        self._last_prune_mono = now_mono
        cutoff_metrics = _iso_utc(now_dt - timedelta(days=self.metrics_retention_days))
        self._conn.execute("DELETE FROM device_metrics WHERE ts < ?", (cutoff_metrics,))
        cutoff_cmds = _iso_utc(now_dt - timedelta(days=7))
        self._conn.execute(
            "UPDATE device_commands SET result_json = '' WHERE completed_at IS NOT NULL AND completed_at < ? AND result_json != ''",
            (cutoff_cmds,),
        )
        # Keep on-demand desktop screenshots ephemeral (1 hour) for privacy & disk savings.
        cutoff_shots = _iso_utc(now_dt - timedelta(hours=1))
        self._conn.execute(
            "UPDATE device_commands SET result_json = '' WHERE type = 'capture_desktop' AND completed_at IS NOT NULL AND completed_at < ? AND result_json != ''",
            (cutoff_shots,),
        )
