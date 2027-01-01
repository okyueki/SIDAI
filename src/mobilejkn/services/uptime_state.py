"""SQLite state store for async Uptime Monitor targets, live state, and incidents."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
from typing import Any
from urllib.parse import urlparse
import uuid

from mobilejkn.config import AppConfig


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def resolve_uptime_db_path(config: AppConfig) -> Path:
    """Resolve writable SQLite path for uptime state (defaults to ``/app/data/uptime.db`` in Docker)."""
    configured = config.uptime.state_db_path.strip()
    if Path("/app/data").is_dir():
        if not configured or configured == "data/uptime.db":
            return Path("/app/data/uptime.db")
        candidate = Path(configured)
        return candidate if candidate.is_absolute() else Path("/app/data") / candidate.name
    return Path(configured or "data/uptime.db")


def _orthanc_target_url(raw_url: str, port: int) -> str:
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.port is None and port:
        return f"{parsed.scheme}://{parsed.hostname}:{port}{parsed.path}".rstrip("/")
    return cleaned


class UptimeStateStore:
    """Thread-safe SQLite store for uptime targets, in-place status, heartbeats, and pruned incidents."""

    HEARTBEAT_RETENTION_PER_TARGET = 60
    DEFAULT_HEARTBEAT_LIMIT = 28

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS uptime_targets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    target TEXT NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    timeout_seconds INTEGER NOT NULL,
                    failure_threshold INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    is_system INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS uptime_state (
                    target_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    last_checked_at TEXT,
                    last_latency_ms REAL,
                    last_error TEXT,
                    last_status_change_at TEXT,
                    down_since TEXT
                );

                CREATE TABLE IF NOT EXISTS uptime_incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id TEXT NOT NULL,
                    target_name TEXT NOT NULL,
                    event TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    resolved_at TEXT,
                    duration_seconds INTEGER,
                    detail TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_uptime_incidents_started
                    ON uptime_incidents(started_at DESC);

                CREATE TABLE IF NOT EXISTS uptime_heartbeats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_id TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    latency_ms REAL,
                    error TEXT,
                    checked_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_uptime_heartbeats_target
                    ON uptime_heartbeats(target_id, id DESC);
                """
            )

    def sync_system_targets(self, config: AppConfig) -> None:
        """Auto-import or refresh system targets derived from ``AppConfig``."""
        now_iso = _iso(_utc_now())
        candidates: list[tuple[str, str, str, str]] = []
        if config.database.host.strip():
            candidates.append(
                (
                    "sys:mysql",
                    "MySQL Khanza",
                    "tcp",
                    f"{config.database.host.strip()}:{config.database.port}",
                )
            )
        if config.evolution.base_url.strip():
            candidates.append(
                (
                    "sys:evolution",
                    "Evolution WhatsApp API",
                    "http",
                    config.evolution.base_url.strip(),
                )
            )
        orthanc_url = _orthanc_target_url(config.orthanc.url, config.orthanc.port)
        if orthanc_url:
            candidates.append(("sys:orthanc", "Orthanc PACS", "http", orthanc_url))
        if config.bpjs.base_url.strip():
            candidates.append(
                ("sys:bpjs", "BPJS Web Service", "http", config.bpjs.base_url.strip())
            )
        ss_url = config.satusehat.auth_url.strip() or config.satusehat.fhir_url.strip()
        if ss_url:
            candidates.append(("sys:satusehat", "SatuSehat Kemenkes", "http", ss_url))

        active_ids = {item[0] for item in candidates}
        interval_s = max(10, int(config.uptime.default_interval_seconds))
        timeout_s = max(1, int(config.uptime.default_timeout_seconds))
        threshold = max(1, int(config.uptime.default_failure_threshold))

        with self._lock, self._connect() as conn:
            existing_sys = {
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM uptime_targets WHERE is_system = 1"
                ).fetchall()
            }
            for stale_id in existing_sys - active_ids:
                conn.execute("DELETE FROM uptime_targets WHERE id = ?", (stale_id,))
                conn.execute("DELETE FROM uptime_state WHERE target_id = ?", (stale_id,))
                conn.execute("DELETE FROM uptime_heartbeats WHERE target_id = ?", (stale_id,))

            for tid, name, kind, target in candidates:
                row = conn.execute(
                    "SELECT id FROM uptime_targets WHERE id = ?", (tid,)
                ).fetchone()
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO uptime_targets (
                            id, name, kind, target, interval_seconds, timeout_seconds,
                            failure_threshold, enabled, is_system, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?)
                        """,
                        (tid, name, kind, target, interval_s, timeout_s, threshold, now_iso, now_iso),
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO uptime_state (target_id, status, consecutive_failures)
                        VALUES (?, 'UNKNOWN', 0)
                        """,
                        (tid,),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE uptime_targets
                        SET name = ?, kind = ?, target = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (name, kind, target, now_iso, tid),
                    )

    _TARGET_SELECT = """
        SELECT
            t.id, t.name, t.kind, t.target, t.interval_seconds, t.timeout_seconds,
            t.failure_threshold, t.enabled, t.is_system, t.created_at, t.updated_at,
            COALESCE(s.status, 'UNKNOWN') AS status,
            COALESCE(s.consecutive_failures, 0) AS consecutive_failures,
            s.last_checked_at, s.last_latency_ms, s.last_error,
            s.last_status_change_at, s.down_since
        FROM uptime_targets t
        LEFT JOIN uptime_state s ON s.target_id = t.id
    """

    def _fetch_heartbeats_map(
        self,
        conn: sqlite3.Connection,
        target_ids: list[str],
        limit: int = DEFAULT_HEARTBEAT_LIMIT,
    ) -> dict[str, list[dict[str, Any]]]:
        if not target_ids:
            return {}
        safe_limit = max(1, min(self.HEARTBEAT_RETENTION_PER_TARGET, int(limit)))
        placeholders = ",".join("?" for _ in target_ids)
        rows = conn.execute(
            f"""
            SELECT target_id, ok, latency_ms, error, checked_at
            FROM (
                SELECT
                    id, target_id, ok, latency_ms, error, checked_at,
                    ROW_NUMBER() OVER (PARTITION BY target_id ORDER BY id DESC) AS rn
                FROM uptime_heartbeats
                WHERE target_id IN ({placeholders})
            )
            WHERE rn <= ?
            ORDER BY target_id ASC, id ASC
            """,
            (*target_ids, safe_limit),
        ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {tid: [] for tid in target_ids}
        for row in rows:
            grouped[row["target_id"]].append(
                {
                    "ok": bool(row["ok"]),
                    "latency_ms": row["latency_ms"],
                    "error": row["error"],
                    "checked_at": row["checked_at"],
                }
            )
        return grouped

    def list_targets(
        self,
        *,
        enabled_only: bool = False,
        include_heartbeats: bool = True,
        heartbeat_limit: int = DEFAULT_HEARTBEAT_LIMIT,
    ) -> list[dict[str, Any]]:
        where = " WHERE t.enabled = 1" if enabled_only else ""
        query = f"{self._TARGET_SELECT}{where} ORDER BY t.is_system DESC, t.name ASC"
        with self._lock, self._connect() as conn:
            rows = conn.execute(query).fetchall()
            hb_map = (
                self._fetch_heartbeats_map(
                    conn,
                    [str(row["id"]) for row in rows],
                    limit=heartbeat_limit,
                )
                if include_heartbeats
                else {}
            )
        return [
            self._row_to_target(row, heartbeats=hb_map.get(str(row["id"]), []) if include_heartbeats else None)
            for row in rows
        ]

    def get_target(self, target_id: str, *, heartbeat_limit: int = DEFAULT_HEARTBEAT_LIMIT) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(f"{self._TARGET_SELECT} WHERE t.id = ?", (target_id,)).fetchone()
            if row is None:
                return None
            hb_map = self._fetch_heartbeats_map(conn, [target_id], limit=heartbeat_limit)
        return self._row_to_target(row, heartbeats=hb_map.get(target_id, []))

    @staticmethod
    def _row_to_target(
        row: sqlite3.Row | dict[str, Any],
        *,
        heartbeats: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        data = dict(row)
        result = {
            "id": data["id"],
            "name": data["name"],
            "kind": data["kind"],
            "target": data["target"],
            "interval_seconds": int(data["interval_seconds"] if data["interval_seconds"] is not None else 60),
            "timeout_seconds": int(data["timeout_seconds"] if data["timeout_seconds"] is not None else 5),
            "failure_threshold": int(data["failure_threshold"] if data["failure_threshold"] is not None else 3),
            "enabled": bool(data["enabled"]),
            "is_system": bool(data["is_system"]),
            "created_at": data["created_at"],
            "updated_at": data["updated_at"],
            "status": data["status"],
            "consecutive_failures": int(data["consecutive_failures"]),
            "last_checked_at": data["last_checked_at"],
            "last_latency_ms": data["last_latency_ms"],
            "last_error": data["last_error"],
            "last_status_change_at": data["last_status_change_at"],
            "down_since": data["down_since"],
        }
        if heartbeats is not None:
            result["heartbeats"] = heartbeats
        return result

    def create_custom_target(
        self,
        *,
        name: str,
        kind: str,
        target: str,
        interval_seconds: int = 60,
        timeout_seconds: int = 5,
        failure_threshold: int = 3,
        enabled: bool = True,
    ) -> dict[str, Any]:
        cleaned_kind = kind.strip().lower()
        if cleaned_kind not in {"tcp", "http"}:
            raise ValueError("kind must be 'tcp' or 'http'")
        cleaned_name = name.strip()
        cleaned_target = target.strip()
        if not cleaned_name or not cleaned_target:
            raise ValueError("name and target must not be empty")
        now_iso = _iso(_utc_now())
        tid = f"custom:{uuid.uuid4().hex[:10]}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO uptime_targets (
                    id, name, kind, target, interval_seconds, timeout_seconds,
                    failure_threshold, enabled, is_system, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    tid,
                    cleaned_name,
                    cleaned_kind,
                    cleaned_target,
                    max(10, int(interval_seconds)),
                    max(1, min(30, int(timeout_seconds))),
                    max(1, min(20, int(failure_threshold))),
                    1 if enabled else 0,
                    now_iso,
                    now_iso,
                ),
            )
            conn.execute(
                """
                INSERT INTO uptime_state (target_id, status, consecutive_failures)
                VALUES (?, 'UNKNOWN', 0)
                """,
                (tid,),
            )
        created = self.get_target(tid)
        assert created is not None
        return created

    def update_target(
        self,
        target_id: str,
        *,
        name: str | None = None,
        kind: str | None = None,
        target: str | None = None,
        interval_seconds: int | None = None,
        timeout_seconds: int | None = None,
        failure_threshold: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_target(target_id)
        if existing is None:
            return None
        new_name = existing["name"] if name is None else name.strip()
        new_kind = existing["kind"] if kind is None else kind.strip().lower()
        new_target = existing["target"] if target is None else target.strip()
        if new_kind not in {"tcp", "http"}:
            raise ValueError("kind must be 'tcp' or 'http'")
        if not new_name or not new_target:
            raise ValueError("name and target must not be empty")
        if existing["is_system"]:
            # System target endpoint & kind stay synced from config.json.
            new_kind = existing["kind"]
            new_target = existing["target"]
        new_interval = (
            existing["interval_seconds"]
            if interval_seconds is None
            else max(10, int(interval_seconds))
        )
        new_timeout = (
            existing["timeout_seconds"]
            if timeout_seconds is None
            else max(1, min(30, int(timeout_seconds)))
        )
        new_threshold = (
            existing["failure_threshold"]
            if failure_threshold is None
            else max(1, min(20, int(failure_threshold)))
        )
        new_enabled = existing["enabled"] if enabled is None else bool(enabled)
        now_iso = _iso(_utc_now())

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE uptime_targets
                SET name = ?, kind = ?, target = ?, interval_seconds = ?,
                    timeout_seconds = ?, failure_threshold = ?, enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    new_kind,
                    new_target,
                    new_interval,
                    new_timeout,
                    new_threshold,
                    1 if new_enabled else 0,
                    now_iso,
                    target_id,
                ),
            )
        return self.get_target(target_id)

    def delete_target(self, target_id: str) -> bool:
        existing = self.get_target(target_id)
        if existing is None:
            return False
        if existing["is_system"]:
            raise ValueError("Target sistem bawaan tidak dapat dihapus; nonaktifkan saja jika tidak dipantau.")
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM uptime_targets WHERE id = ?", (target_id,))
            conn.execute("DELETE FROM uptime_state WHERE target_id = ?", (target_id,))
            conn.execute("DELETE FROM uptime_heartbeats WHERE target_id = ?", (target_id,))
        return True

    def record_probe_result(
        self,
        target_id: str,
        *,
        ok: bool,
        latency_ms: float | None,
        error: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Update target state in-place and return transition dict only when UP<->DOWN changes."""
        ts = now or _utc_now()
        now_iso = _iso(ts)
        rounded_ms = round(latency_ms, 2) if latency_ms is not None else None
        clean_error = (error or "")[:300] or None

        with self._lock, self._connect() as conn:
            target_row = conn.execute(
                "SELECT id, name, failure_threshold FROM uptime_targets WHERE id = ?",
                (target_id,),
            ).fetchone()
            if target_row is None:
                return None

            state_row = conn.execute(
                "SELECT * FROM uptime_state WHERE target_id = ?",
                (target_id,),
            ).fetchone()

            prev_status = state_row["status"] if state_row else "UNKNOWN"
            prev_failures = int(state_row["consecutive_failures"]) if state_row else 0
            prev_change_at = state_row["last_status_change_at"] if state_row else None
            prev_down_since = state_row["down_since"] if state_row else None
            threshold = max(1, int(target_row["failure_threshold"]))
            target_name = str(target_row["name"])

            transition: dict[str, Any] | None = None

            if ok:
                new_status = "UP"
                new_failures = 0
                new_down_since = None
                new_error = None
                if prev_status == "DOWN":
                    down_dt = _parse_iso(prev_down_since)
                    duration_s = max(0, int((ts - down_dt).total_seconds())) if down_dt else 0
                    new_change_at = now_iso
                    conn.execute(
                        """
                        INSERT INTO uptime_incidents (
                            target_id, target_name, event, started_at, resolved_at, duration_seconds, detail
                        ) VALUES (?, ?, 'RECOVERED', ?, ?, ?, ?)
                        """,
                        (
                            target_id,
                            target_name,
                            prev_down_since or now_iso,
                            now_iso,
                            duration_s,
                            f"Pulih setelah {duration_s} detik (latensi {rounded_ms} ms)",
                        ),
                    )
                    transition = {
                        "event": "RECOVERED",
                        "target_id": target_id,
                        "target_name": target_name,
                        "duration_seconds": duration_s,
                        "latency_ms": rounded_ms,
                    }
                else:
                    new_change_at = prev_change_at or now_iso
            else:
                new_failures = prev_failures + 1
                new_error = clean_error or "Connection failed"
                if new_failures >= threshold and prev_status != "DOWN":
                    new_status = "DOWN"
                    new_down_since = now_iso
                    new_change_at = now_iso
                    conn.execute(
                        """
                        INSERT INTO uptime_incidents (
                            target_id, target_name, event, started_at, resolved_at, duration_seconds, detail
                        ) VALUES (?, ?, 'DOWN', ?, NULL, NULL, ?)
                        """,
                        (target_id, target_name, now_iso, new_error),
                    )
                    transition = {
                        "event": "DOWN",
                        "target_id": target_id,
                        "target_name": target_name,
                        "failures": new_failures,
                        "error": new_error,
                    }
                else:
                    new_status = prev_status
                    new_down_since = prev_down_since
                    new_change_at = prev_change_at

            conn.execute(
                """
                INSERT INTO uptime_state (
                    target_id, status, consecutive_failures, last_checked_at,
                    last_latency_ms, last_error, last_status_change_at, down_since
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_id) DO UPDATE SET
                    status = excluded.status,
                    consecutive_failures = excluded.consecutive_failures,
                    last_checked_at = excluded.last_checked_at,
                    last_latency_ms = excluded.last_latency_ms,
                    last_error = excluded.last_error,
                    last_status_change_at = excluded.last_status_change_at,
                    down_since = excluded.down_since
                """,
                (
                    target_id,
                    new_status,
                    new_failures,
                    now_iso,
                    rounded_ms,
                    new_error,
                    new_change_at,
                    new_down_since,
                ),
            )
            conn.execute(
                """
                INSERT INTO uptime_heartbeats (target_id, ok, latency_ms, error, checked_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (target_id, 1 if ok else 0, rounded_ms, clean_error if not ok else None, now_iso),
            )
            conn.execute(
                """
                DELETE FROM uptime_heartbeats
                WHERE target_id = ?
                  AND id NOT IN (
                      SELECT id FROM uptime_heartbeats
                      WHERE target_id = ?
                      ORDER BY id DESC
                      LIMIT ?
                  )
                """,
                (target_id, target_id, self.HEARTBEAT_RETENTION_PER_TARGET),
            )
            return transition

    def prune_old_incidents(self, retention_days: int = 30, *, now: datetime | None = None) -> int:
        ts = now or _utc_now()
        cutoff = _iso(ts - timedelta(days=max(1, int(retention_days))))
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM uptime_incidents WHERE started_at < ?",
                (cutoff,),
            )
            return int(cur.rowcount or 0)

    def list_incidents(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, target_id, target_name, event, started_at, resolved_at, duration_seconds, detail
                FROM uptime_incidents
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "target_id": row["target_id"],
                "target_name": row["target_name"],
                "event": row["event"],
                "started_at": row["started_at"],
                "resolved_at": row["resolved_at"],
                "duration_seconds": row["duration_seconds"],
                "detail": row["detail"],
            }
            for row in rows
        ]

    def get_status_snapshot(self) -> dict[str, Any]:
        targets = self.list_targets()
        summary = {"total": len(targets), "up": 0, "down": 0, "unknown": 0, "disabled": 0}
        for item in targets:
            if not item["enabled"]:
                summary["disabled"] += 1
            elif item["status"] == "UP":
                summary["up"] += 1
            elif item["status"] == "DOWN":
                summary["down"] += 1
            else:
                summary["unknown"] += 1
        return {
            "summary": summary,
            "targets": targets,
        }
