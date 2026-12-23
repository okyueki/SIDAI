"""SQLite state, configuration, schedule lock, and telemetry store for WA daily reports."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Iterator

DEFAULT_GREETINGS: list[str] = [
    "Assalamu'alaikum Wr. Wb. Selamat malam Bapak/Ibu pimpinan dan jajaran manajemen.",
    "Selamat malam Bapak/Ibu pimpinan serta rekan manajemen RS.",
    "Salam sejahtera dan selamat malam Bapak/Ibu sekalian.",
    "Selamat malam, izin menyampaikan rekapitulasi laporan harian pasien rumah sakit.",
    "Assalamu'alaikum Wr. Wb. Izin melaporkan ringkasan kunjungan pasien hari ini.",
    "Selamat malam Bapak/Ibu, berikut update harian layanan pasien rumah sakit.",
    "Mohon izin menyampaikan laporan jumlah pasien harian rumah sakit malam ini.",
]

DEFAULT_CLOSINGS: list[str] = [
    "Demikian laporan harian ini kami sampaikan. Terima kasih.",
    "Atas perhatian dan arahannya, kami ucapkan terima kasih.",
    "Terima kasih atas perhatiannya, selamat beristirahat.",
    "Sekian rekap malam ini, mohon arahan apabila ada tindak lanjut.",
    "Demikian informasi kunjungan pasien hari ini. Terima kasih.",
    "Laporan ini dirangkum otomatis dari SIMRS. Terima kasih.",
    "Terima kasih, semoga layanan besok berjalan semakin lancar.",
]

DEFAULT_COMBINED_TEMPLATE = """{salam}

*LAPORAN HARIAN PASIEN RS*
Tanggal: {tanggal} ({jam})

*1. Rawat Jalan*
Total Pasien: {ralan_total}
Penjamin: {ralan_penjamin}
Per Poli: {ralan_poli}

*2. Rawat Inap*
{ranap_ringkasan}
Penjamin: {ranap_penjamin}
Per Unit: {ranap_ners}

*3. IGD*
Total: {igd_total} (Ralan: {igd_ralan} | Ranap: {igd_ranap})
Zona Triase: {igd_zones}
Penjamin: {igd_penjamin}

{penutup}"""

DEFAULT_RALAN_TEMPLATE = """{salam}

📊 *LAPORAN HARIAN RAWAT JALAN*
📅 Tanggal: {tanggal} ({jam})
👥 Total Pasien: *{ralan_total}*

📌 *Rekap Penjamin:*
{ralan_penjamin_bullets}

🏥 *Detail Per Poliklinik:*
{ralan_detail}

{penutup}"""

DEFAULT_RANAP_TEMPLATE = """{salam}

🏥 *LAPORAN HARIAN RAWAT INAP*
📅 Tanggal: {tanggal} ({jam})

*Hitungan Global*
• Tempat Tidur: {ranap_tt}
• Dirawat: {ranap_dirawat}
• Kosong: {ranap_kosong}
• BOR: *{ranap_bor}%*

*Rincian Per Penjamin*
{ranap_penjamin_bullets}

*Berdasarkan Ners Station*
{ranap_ners_bullets}

*Rincian Masuk/Pulang*
• Pasien masuk hari ini: {ranap_masuk}
{ranap_masuk_dokter}
• Pasien pulang: {ranap_pulang}
• Pasien lama: {ranap_lama}

{penutup}"""

DEFAULT_IGD_TEMPLATE = """{salam}

📊 *REKAP TRIASE IGD*
🗓️ Tanggal: {tanggal} ({jam})
👥 Total: *{igd_total}* | 🏥 Ralan: {igd_ralan} | 🛏️ Ranap: {igd_ranap}

{igd_zones_detail}

❗️ Triase Tidak Terisi: {igd_triase_kosong}

*Rekap Penjamin*
{igd_penjamin_bullets}

{penutup}"""


def default_khanza_filters() -> dict[str, Any]:
    """Return default Khanza query filters and label mappings."""
    return {
        "excluded_poli": [],
        "excluded_statuses": ["Batal"],
        "kamar_statusdata_aktif": "1",
        "ranap_tt_source": "aplicares",
        "pulang_status": ["Membaik", "Sehat"],
        "excluded_bangsal_bor": [],
        "ners_stations": [],
        "igd_poli": ["IGDK"],
        "igd_shifts": [
            {"label": "Pagi", "start": "07:00:00", "end": "13:59:59"},
            {"label": "Sore", "start": "14:00:00", "end": "20:59:59"},
            {"label": "Malam", "start": "21:00:00", "end": "23:59:59"},
        ],
        "penjamin_labels": {},
        "ranap_labels": {
            "tt": "Tempat Tidur",
            "dirawat": "Dirawat",
            "kosong": "Kosong",
            "bor": "BOR",
            "masuk": "Masuk",
            "pulang": "Pulang",
            "lama": "Lama",
        },
    }


def resolve_wa_state_db_path(configured_path: str = "") -> str:
    """Resolve persistent SQLite path for WA reporting without touching Khanza DB."""
    cleaned = configured_path.strip()
    if cleaned:
        return cleaned
    if Path("/app/data").is_dir():
        return "/app/data/wa_report.db"
    return str(Path.cwd() / "data" / "wa_report.db")


class WaStateStore:
    """Thread-safe SQLite repository for WA report settings, schedules, and telemetry."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            failed = False
            try:
                yield self._conn
            except Exception:
                failed = True
                self._conn.rollback()
                raise
            finally:
                if not failed:
                    self._conn.commit()

    def close(self) -> None:
        """Close the persistent SQLite connection."""
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS wa_report_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL DEFAULT 0,
                    target_group_jid TEXT NOT NULL DEFAULT '',
                    target_group_name TEXT NOT NULL DEFAULT '',
                    window_start TEXT NOT NULL DEFAULT '20:15',
                    window_end TEXT NOT NULL DEFAULT '21:45',
                    catchup_cutoff TEXT NOT NULL DEFAULT '23:30',
                    active_days_json TEXT NOT NULL,
                    delivery_mode TEXT NOT NULL DEFAULT 'split',
                    split_sections_json TEXT NOT NULL,
                    similarity_threshold REAL NOT NULL DEFAULT 0.85,
                    khanza_filters_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS wa_report_templates (
                    key TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    body_template TEXT NOT NULL,
                    greetings_json TEXT NOT NULL,
                    closings_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS wa_daily_schedule (
                    report_date TEXT PRIMARY KEY,
                    scheduled_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT,
                    last_error TEXT,
                    rendered_hash TEXT,
                    rendered_preview TEXT,
                    sent_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS wa_delivery_telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_date TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    delivery_mode TEXT NOT NULL,
                    section_key TEXT NOT NULL,
                    scheduled_at TEXT,
                    actual_sent_at TEXT NOT NULL,
                    typing_delay_ms INTEGER NOT NULL DEFAULT 0,
                    inter_message_delay_ms INTEGER NOT NULL DEFAULT 0,
                    similarity_score REAL NOT NULL DEFAULT 0.0,
                    connection_state TEXT NOT NULL DEFAULT 'unknown',
                    http_status INTEGER,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    fallback_alert_sent INTEGER NOT NULL DEFAULT 0,
                    metrics_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    rendered_text TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_wa_telemetry_date
                    ON wa_delivery_telemetry(report_date, actual_sent_at DESC);
                """
            )
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(wa_delivery_telemetry)").fetchall()
            }
            if "rendered_text" not in cols:
                conn.execute("ALTER TABLE wa_delivery_telemetry ADD COLUMN rendered_text TEXT")
            existing_settings = conn.execute(
                "SELECT id FROM wa_report_settings WHERE id = 1"
            ).fetchone()
            if existing_settings is None:
                conn.execute(
                    """
                    INSERT INTO wa_report_settings (
                        id, enabled, target_group_jid, target_group_name,
                        window_start, window_end, catchup_cutoff,
                        active_days_json, delivery_mode, split_sections_json,
                        similarity_threshold, khanza_filters_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        1,
                        0,
                        "",
                        "",
                        "20:15",
                        "21:45",
                        "23:30",
                        json.dumps([0, 1, 2, 3, 4, 5, 6]),
                        "split",
                        json.dumps(["ralan", "ranap", "igd"]),
                        0.85,
                        json.dumps(default_khanza_filters(), ensure_ascii=False),
                        now_iso,
                    ),
                )

            existing_tpl = conn.execute(
                "SELECT COUNT(*) AS cnt FROM wa_report_templates"
            ).fetchone()
            if existing_tpl is not None and int(existing_tpl["cnt"]) == 0:
                greetings_json = json.dumps(DEFAULT_GREETINGS, ensure_ascii=False)
                closings_json = json.dumps(DEFAULT_CLOSINGS, ensure_ascii=False)
                conn.executemany(
                    """
                    INSERT INTO wa_report_templates (
                        key, label, body_template, greetings_json, closings_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        ("combined", "Gabungan (Ralan + Ranap + IGD)", DEFAULT_COMBINED_TEMPLATE, greetings_json, closings_json, now_iso),
                        ("ralan", "Harian — Rawat Jalan", DEFAULT_RALAN_TEMPLATE, greetings_json, closings_json, now_iso),
                        ("ranap", "Harian — Rawat Inap", DEFAULT_RANAP_TEMPLATE, greetings_json, closings_json, now_iso),
                        ("igd", "Harian — IGD", DEFAULT_IGD_TEMPLATE, greetings_json, closings_json, now_iso),
                    ],
                )
            conn.commit()

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM wa_report_settings WHERE id = 1").fetchone()
        assert row is not None
        filters = default_khanza_filters()
        try:
            parsed_filters = json.loads(row["khanza_filters_json"])
            if isinstance(parsed_filters, dict):
                filters.update(parsed_filters)
        except json.JSONDecodeError:
            pass
        return {
            "enabled": bool(row["enabled"]),
            "target_group_jid": row["target_group_jid"],
            "target_group_name": row["target_group_name"],
            "window_start": row["window_start"],
            "window_end": row["window_end"],
            "catchup_cutoff": row["catchup_cutoff"],
            "active_days": json.loads(row["active_days_json"]),
            "delivery_mode": row["delivery_mode"],
            "split_sections": json.loads(row["split_sections_json"]),
            "similarity_threshold": float(row["similarity_threshold"]),
            "khanza_filters": filters,
            "updated_at": row["updated_at"],
        }

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        now_iso = datetime.now().isoformat(timespec="seconds")
        merged_filters = default_khanza_filters()
        raw_filters = payload.get("khanza_filters")
        if isinstance(raw_filters, dict):
            merged_filters.update(raw_filters)

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE wa_report_settings SET
                    enabled = ?,
                    target_group_jid = ?,
                    target_group_name = ?,
                    window_start = ?,
                    window_end = ?,
                    catchup_cutoff = ?,
                    active_days_json = ?,
                    delivery_mode = ?,
                    split_sections_json = ?,
                    similarity_threshold = ?,
                    khanza_filters_json = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (
                    1 if payload.get("enabled") else 0,
                    str(payload.get("target_group_jid", "")).strip(),
                    str(payload.get("target_group_name", "")).strip(),
                    str(payload.get("window_start", "20:15")).strip(),
                    str(payload.get("window_end", "21:45")).strip(),
                    str(payload.get("catchup_cutoff", "23:30")).strip(),
                    json.dumps(payload.get("active_days", [0, 1, 2, 3, 4, 5, 6])),
                    str(payload.get("delivery_mode", "split")).strip(),
                    json.dumps(payload.get("split_sections", ["ralan", "ranap", "igd"])),
                    float(payload.get("similarity_threshold", 0.85)),
                    json.dumps(merged_filters, ensure_ascii=False),
                    now_iso,
                ),
            )
            conn.commit()
        return self.get_settings()

    def get_templates(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, label, body_template, greetings_json, closings_json, updated_at "
                "FROM wa_report_templates ORDER BY CASE key "
                "WHEN 'combined' THEN 1 WHEN 'ralan' THEN 2 WHEN 'ranap' THEN 3 WHEN 'igd' THEN 4 ELSE 9 END"
            ).fetchall()
        return [
            {
                "key": row["key"],
                "label": row["label"],
                "body_template": row["body_template"],
                "greetings": json.loads(row["greetings_json"]),
                "closings": json.loads(row["closings_json"]),
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def get_template_map(self) -> dict[str, dict[str, Any]]:
        return {item["key"]: item for item in self.get_templates()}

    def save_templates(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            for item in items:
                key = str(item.get("key", "")).strip()
                if key not in {"combined", "ralan", "ranap", "igd"}:
                    continue
                greetings = [str(x).strip() for x in item.get("greetings", []) if str(x).strip()]
                closings = [str(x).strip() for x in item.get("closings", []) if str(x).strip()]
                conn.execute(
                    """
                    UPDATE wa_report_templates SET
                        body_template = ?,
                        greetings_json = ?,
                        closings_json = ?,
                        updated_at = ?
                    WHERE key = ?
                    """,
                    (
                        str(item.get("body_template", "")),
                        json.dumps(greetings or DEFAULT_GREETINGS, ensure_ascii=False),
                        json.dumps(closings or DEFAULT_CLOSINGS, ensure_ascii=False),
                        now_iso,
                        key,
                    ),
                )
            conn.commit()
        return self.get_templates()

    def get_schedule(self, report_date: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM wa_daily_schedule WHERE report_date = ?",
                (report_date,),
            ).fetchone()
        return dict(row) if row is not None else None

    def recover_stale_sending(self, report_date: str, stale_minutes: int = 10) -> None:
        """Recover a schedule stuck in 'sending' after a crash/restart."""
        cutoff = (datetime.now() - timedelta(minutes=max(1, stale_minutes))).isoformat(
            timespec="seconds"
        )
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, attempt_count, updated_at FROM wa_daily_schedule WHERE report_date = ?",
                (report_date,),
            ).fetchone()
            if row is not None and row["status"] == "sending" and str(row["updated_at"]) <= cutoff:
                new_status = "failed" if int(row["attempt_count"]) >= 3 else "pending"
                conn.execute(
                    """
                    UPDATE wa_daily_schedule
                    SET status = ?,
                        last_error = 'Recovered stale sending lock after restart.',
                        updated_at = ?
                    WHERE report_date = ? AND status = 'sending'
                    """,
                    (new_status, now_iso, report_date),
                )
            conn.commit()

    def upsert_pending_schedule(self, report_date: str, scheduled_at_iso: str) -> dict[str, Any]:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO wa_daily_schedule (
                    report_date, scheduled_at, status, attempt_count, created_at, updated_at
                ) VALUES (?, ?, 'pending', 0, ?, ?)
                ON CONFLICT(report_date) DO NOTHING
                """,
                (report_date, scheduled_at_iso, now_iso, now_iso),
            )
            conn.commit()
        schedule = self.get_schedule(report_date)
        assert schedule is not None
        return schedule

    def update_pending_scheduled_at(self, report_date: str, scheduled_at_iso: str) -> bool:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE wa_daily_schedule
                SET scheduled_at = ?, next_retry_at = NULL, updated_at = ?
                WHERE report_date = ? AND status = 'pending'
                """,
                (scheduled_at_iso, now_iso, report_date),
            )
            conn.commit()
            return cur.rowcount == 1

    def claim_pending_schedule(self, report_date: str) -> bool:
        """Atomically claim a pending daily schedule for execution (hard-lock anti-burst)."""
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """
                UPDATE wa_daily_schedule
                SET status = 'sending',
                    attempt_count = attempt_count + 1,
                    updated_at = ?
                WHERE report_date = ? AND status = 'pending'
                """,
                (now_iso, report_date),
            )
            conn.commit()
            return cur.rowcount == 1

    def mark_retry_pending(self, report_date: str, next_retry_iso: str, error_msg: str) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE wa_daily_schedule
                SET status = 'pending', next_retry_at = ?, last_error = ?, updated_at = ?
                WHERE report_date = ? AND status = 'sending'
                """,
                (next_retry_iso, error_msg, now_iso, report_date),
            )
            conn.commit()

    def mark_sent(
        self,
        report_date: str,
        *,
        rendered_hash: str,
        rendered_preview: str,
        sent_at_iso: str,
        scheduled_at_iso: str | None = None,
    ) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO wa_daily_schedule (
                    report_date, scheduled_at, status, attempt_count,
                    rendered_hash, rendered_preview, sent_at, created_at, updated_at
                ) VALUES (?, ?, 'sent', 1, ?, ?, ?, ?, ?)
                ON CONFLICT(report_date) DO UPDATE SET
                    status = 'sent',
                    rendered_hash = excluded.rendered_hash,
                    rendered_preview = excluded.rendered_preview,
                    sent_at = excluded.sent_at,
                    last_error = NULL,
                    next_retry_at = NULL,
                    updated_at = excluded.updated_at
                """,
                (
                    report_date,
                    scheduled_at_iso or sent_at_iso,
                    rendered_hash,
                    rendered_preview,
                    sent_at_iso,
                    now_iso,
                    now_iso,
                ),
            )
            conn.commit()

    def mark_terminal_status(self, report_date: str, status: str, error_msg: str = "") -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE wa_daily_schedule
                SET status = ?, last_error = ?, next_retry_at = NULL, updated_at = ?
                WHERE report_date = ?
                """,
                (status, error_msg or None, now_iso, report_date),
            )
            conn.commit()

    def get_recent_sent_previews(self, limit: int = 7) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT rendered_preview
                FROM wa_daily_schedule
                WHERE status = 'sent' AND rendered_preview IS NOT NULL AND rendered_preview != ''
                ORDER BY report_date DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [str(row["rendered_preview"]) for row in rows]

    def get_recent_sent_texts_for_section(self, section_key: str, limit: int = 7) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT rendered_text
                FROM wa_delivery_telemetry
                WHERE status = 'sent'
                  AND section_key = ?
                  AND rendered_text IS NOT NULL
                  AND rendered_text != ''
                ORDER BY id DESC
                LIMIT ?
                """,
                (section_key, max(1, limit)),
            ).fetchall()
        texts = [str(row["rendered_text"]) for row in rows]
        return texts if texts else self.get_recent_sent_previews(limit=limit)

    def has_recent_nonzero_metrics(self, days: int = 7) -> bool:
        cutoff = (datetime.now() - timedelta(days=max(1, days))).isoformat(timespec="seconds")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT metrics_snapshot_json
                FROM wa_delivery_telemetry
                WHERE status = 'sent' AND actual_sent_at >= ?
                ORDER BY id DESC
                LIMIT 14
                """,
                (cutoff,),
            ).fetchall()
        for row in rows:
            try:
                snap = json.loads(row["metrics_snapshot_json"])
                if (
                    int(snap.get("ralan_total", 0)) > 0
                    or int(snap.get("ranap_dirawat", 0)) > 0
                    or int(snap.get("igd_total", 0)) > 0
                ):
                    return True
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        return False

    def has_recent_auth_error(self, within_minutes: int = 15) -> bool:
        cutoff = (datetime.now() - timedelta(minutes=max(1, within_minutes))).isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM wa_delivery_telemetry
                WHERE actual_sent_at >= ? AND http_status IN (401, 403)
                """,
                (cutoff,),
            ).fetchone()
        return bool(row is not None and int(row["cnt"]) > 0)

    def record_telemetry(self, entry: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO wa_delivery_telemetry (
                    report_date, trigger_type, delivery_mode, section_key,
                    scheduled_at, actual_sent_at, typing_delay_ms, inter_message_delay_ms,
                    similarity_score, connection_state, http_status, status,
                    error_message, fallback_alert_sent, metrics_snapshot_json, rendered_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["report_date"],
                    entry["trigger_type"],
                    entry["delivery_mode"],
                    entry["section_key"],
                    entry.get("scheduled_at"),
                    entry["actual_sent_at"],
                    int(entry.get("typing_delay_ms", 0)),
                    int(entry.get("inter_message_delay_ms", 0)),
                    float(entry.get("similarity_score", 0.0)),
                    str(entry.get("connection_state", "unknown")),
                    entry.get("http_status"),
                    entry["status"],
                    entry.get("error_message"),
                    1 if entry.get("fallback_alert_sent") else 0,
                    json.dumps(entry.get("metrics_snapshot", {}), ensure_ascii=False),
                    entry.get("rendered_text"),
                ),
            )
            conn.commit()

    def list_history(self, limit: int = 30) -> dict[str, Any]:
        lim = max(1, min(200, int(limit)))
        with self._connect() as conn:
            schedules = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM wa_daily_schedule ORDER BY report_date DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            ]
            telemetry = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM wa_delivery_telemetry ORDER BY id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            ]
        return {"schedules": schedules, "telemetry": telemetry}
