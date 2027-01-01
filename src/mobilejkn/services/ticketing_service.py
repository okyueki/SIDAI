"""Read-only reporting service for Portal Sifast Ticketing (2nd MySQL connection)."""

from __future__ import annotations

import calendar
from dataclasses import replace
from datetime import date, datetime, timedelta
import logging
from pathlib import Path
import random
import re
import sqlite3
import threading
from typing import Any, Callable

from mobilejkn.auth.store import _dict_factory
from mobilejkn.config import EvolutionConfig, TicketingConfig
from mobilejkn.db.connection import DatabaseManager
from mobilejkn.whatsapp.evolution_client import EvolutionClient

logger = logging.getLogger(__name__)

_RECAP_HEADERS = (
    "*LAPORAN HARIAN TICKETING IT — {shift}*",
    "*REKAP AKHIR {shift} — TICKETING IT*",
    "*RINGKASAN TIKET {shift}*",
)
_RECAP_CLOSINGS = (
    "",
    "Terima kasih atas kerja samanya hari ini.",
    "Catatan: jika tidak ada tiket baru, mohon update komentar pada tiket terbuka.",
)
_DEFAULT_STATE_DB = Path("data/ticketing_state.db")

_CORE_TABLES = (
    "tickets",
    "ticket_statuses",
    "ticket_comments",
    "ticket_activities",
    "ticket_collaborators",
    "users",
)


def _iso_val(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.isoformat(sep=" ") if isinstance(val, datetime) else val.isoformat()
    return str(val)


def _serialize_rows(rows: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for k, v in row.items():
            if isinstance(v, (datetime, date)):
                item[k] = _iso_val(v)
            else:
                item[k] = v
        out.append(item)
    return out


_DEGREE_TOKENS = frozenset(
    {
        "skom", "skep", "ns", "ners", "str", "amd", "se", "sm", "sak", "spd",
        "spsi", "sikom", "skes", "sgz", "sfarm", "apt", "skm", "dr", "drg",
        "kom", "kep", "rad", "keb", "ak", "farm", "gz", "kl", "ro", "gi", "rmik",
        "sp", "mkes", "mm", "s", "m", "a", "md", "h", "hj",
    }
)


def _normalize_person_name(name: str) -> str:
    """Normalize employee/user names for cross-DB matching (ignores titles & punctuation)."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    tokens = [tok for tok in cleaned.split() if tok and tok not in _DEGREE_TOKENS]
    return " ".join(tokens)


def _match_activity(emp_name: str, activity_by_norm: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    norm = _normalize_person_name(emp_name)
    if not norm:
        return None
    if norm in activity_by_norm:
        return activity_by_norm[norm]
    emp_tokens = norm.split()
    for key, stats in activity_by_norm.items():
        key_tokens = key.split()
        if not key_tokens:
            continue
        if key == norm or norm.startswith(key) or key.startswith(norm):
            return stats
        # Match when at least the first two tokens (first+middle name) match.
        if len(emp_tokens) >= 2 and len(key_tokens) >= 2 and emp_tokens[:2] == key_tokens[:2]:
            return stats
    return None


def _normalize_wa_number(raw: str) -> str:
    """Normalize Indonesian phone number from Khanza petugas.no_telp to 628xxx format."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) < 9:
        return ""
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    elif digits.startswith("8"):
        digits = "62" + digits
    if not digits.startswith("62"):
        return ""
    return digits


def _shift_matches(shift_name: str, shift_group: str) -> bool:
    group = (shift_group or "all").strip().lower()
    if group in {"", "all"}:
        return True
    return group in (shift_name or "").lower()


def build_daily_wa_payload(
    report: dict[str, Any],
    *,
    shift_group: str = "all",
    mode: str = "recap",
    streaks: dict[str, int] | None = None,
) -> tuple[str, list[str]]:
    """Build WhatsApp message text and Evolution API `mentioned` JIDs (only 0% productivity).

    Uses slight wording variation for anti-ban safety and tiered wording when
    a scheduled staff member has consecutive 0% days (`streaks`).
    """
    tgl = str(report.get("date") or date.today().isoformat())
    s = report.get("summary") or {}
    group = (shift_group or "all").strip().lower()
    shift_label = {"pagi": "SHIFT PAGI", "siang": "SHIFT SIANG"}.get(group, "")
    streak_map = streaks or {}

    sched = report.get("it_schedule") or []
    scheduled_staff = [
        x for x in sched
        if x.get("status_kerja") in {"active", "idle"} and _shift_matches(str(x.get("shift") or ""), group)
    ]
    idle_staff = [x for x in scheduled_staff if x.get("status_kerja") == "idle"]
    off_active = [x for x in sched if x.get("status_kerja") == "off_active"]

    mentioned: list[str] = []
    seen_jids: set[str] = set()

    def _tag(row: dict[str, Any]) -> str:
        wa_num = _normalize_wa_number(str(row.get("no_telp") or ""))
        if not wa_num:
            return ""
        jid = f"{wa_num}@s.whatsapp.net"
        if jid not in seen_jids:
            seen_jids.add(jid)
            mentioned.append(jid)
        return f" (@{wa_num})"

    if mode == "reminder":
        if not idle_staff:
            return "", []
        header = f"*PENGINGAT {shift_label}*" if shift_label else "*PENGINGAT TICKETING IT*"
        lines = [header, f"Tanggal: {tgl}", ""]
        for x in idle_staff:
            nama = x.get("nama") or "-"
            lines.append(f"• {nama}{_tag(x)} ({x.get('shift') or '-'})")
        lines.append("")
        lines.append(
            "Hari ini belum tercatat aktivitas tiket. Jika tidak ada tiket baru, "
            "mohon berikan komentar update pada tiket yang masih terbuka sebelum shift selesai ya."
        )
        return "\n".join(lines), mentioned

    if shift_label:
        title = random.choice(_RECAP_HEADERS).format(shift=shift_label)
    else:
        title = "*LAPORAN HARIAN TICKETING IT*"
    lines = [
        title,
        f"Tanggal: {tgl}",
        "",
        f"Tiket dibuat: *{s.get('created_today', 0)}* | Aktif: *{s.get('touched_today', 0)}* | Terbuka: *{s.get('open_touched', 0)}* | Tertutup: *{s.get('closed_touched', 0)}*",
        "",
    ]

    if scheduled_staff:
        for x in scheduled_staff:
            nama = str(x.get("nama") or "-")
            if x.get("status_kerja") == "active":
                terbuka = int(x.get("tiket_terbuka") or 0)
                tertutup = int(x.get("tiket_tertutup") or 0)
                lines.append(f"{nama} : menangani {terbuka} tiket terbuka : {tertutup} tiket sudah di tutup")
            else:
                streak = int(streak_map.get(_normalize_person_name(nama), 1))
                if streak >= 2:
                    note = f"({streak} hari terjadwal berturut-turut tanpa aktivitas)."
                else:
                    note = "(produktivitas 0%)."
                lines.append(f"{nama}{_tag(x)} : Terjadwal, tetapi tidak ada yang dikerjakan {note}")

        if group in {"", "all"} and off_active:
            lines.append("")
            lines.append("*Libur tapi aktif:*")
            for x in off_active:
                terbuka = int(x.get("tiket_terbuka") or 0)
                tertutup = int(x.get("tiket_tertutup") or 0)
                lines.append(f"{x.get('nama') or '-'} : menangani {terbuka} tiket terbuka : {tertutup} tiket sudah di tutup")
    elif report.get("schedule_note"):
        lines.append(f"_Catatan jadwal: {report['schedule_note']}_")
    else:
        empty_lbl = shift_label.title() if shift_label else "IT"
        lines.append(f"— Tidak ada pegawai {empty_lbl} terjadwal hari ini —")

    closing = random.choice(_RECAP_CLOSINGS)
    if closing:
        lines.append("")
        lines.append(closing)

    return "\n".join(lines), mentioned


def format_daily_wa_report(report: dict[str, Any]) -> str:
    """Format daily Ticketing + IT schedule report for WhatsApp group delivery."""
    text, _mentioned = build_daily_wa_payload(report)
    return text


class TicketingService:
    """Strictly read-only query layer against the Portal Sifast ticketing MySQL database."""

    def __init__(
        self,
        config: TicketingConfig,
        db_manager: DatabaseManager | None = None,
        khanza_db: DatabaseManager | None = None,
        evolution_config: EvolutionConfig | None = None,
        wa_client: EvolutionClient | None = None,
        state_db_path: Path | str | None = None,
        on_escalation: Callable[[str, str], None] | None = None,
    ) -> None:
        self.config = config
        self._db = db_manager if db_manager is not None else DatabaseManager(config.to_db_config())
        self._khanza_db = khanza_db
        self._wa_client: EvolutionClient | None = wa_client
        self._on_escalation = on_escalation
        if self._wa_client is None and evolution_config is not None:
            inst = (config.wa_instance_name or evolution_config.instance_name).strip()
            tkt_evo = replace(evolution_config, instance_name=inst)
            self._wa_client = EvolutionClient(tkt_evo)
        self._state_lock = threading.Lock()
        db_path = Path(state_db_path) if state_db_path is not None else _DEFAULT_STATE_DB
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._state_conn.row_factory = _dict_factory
        self._state_conn.execute("PRAGMA journal_mode=WAL")
        self._state_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ticketing_daily_status (
                tgl TEXT NOT NULL,
                emp_key TEXT NOT NULL,
                emp_name TEXT NOT NULL,
                shift_group TEXT NOT NULL DEFAULT '',
                status_kerja TEXT NOT NULL,
                PRIMARY KEY (tgl, emp_key)
            )
            """
        )
        self._state_conn.commit()
        self._stop_event = threading.Event()
        self._sched_thread: threading.Thread | None = None
        self._sent_slots: set[tuple[str, str]] = set()
        self._daily_jitter: dict[tuple[str, str], int] = {}

    def record_and_compute_streaks(
        self,
        report: dict[str, Any],
        *,
        shift_group: str = "all",
    ) -> dict[str, int]:
        """Persist today's scheduled status and return consecutive idle days per emp_key."""
        tgl = str(report.get("date") or date.today().isoformat())
        group = (shift_group or "all").strip().lower()
        sched = [
            x for x in (report.get("it_schedule") or [])
            if x.get("status_kerja") in {"active", "idle"} and _shift_matches(str(x.get("shift") or ""), group)
        ]
        if not sched:
            return {}
        streaks: dict[str, int] = {}
        with self._state_lock:
            for x in sched:
                nama = str(x.get("nama") or "").strip()
                key = _normalize_person_name(nama)
                if not key:
                    continue
                sg = "pagi" if "pagi" in str(x.get("shift") or "").lower() else ("siang" if "siang" in str(x.get("shift") or "").lower() else "other")
                st = str(x.get("status_kerja") or "idle")
                self._state_conn.execute(
                    """
                    INSERT INTO ticketing_daily_status (tgl, emp_key, emp_name, shift_group, status_kerja)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tgl, emp_key) DO UPDATE SET
                        emp_name = excluded.emp_name,
                        shift_group = excluded.shift_group,
                        status_kerja = excluded.status_kerja
                    """,
                    (tgl, key, nama, sg, st),
                )
            self._state_conn.commit()
            for x in sched:
                key = _normalize_person_name(str(x.get("nama") or ""))
                if not key or x.get("status_kerja") != "idle":
                    continue
                rows = self._state_conn.execute(
                    """
                    SELECT status_kerja FROM ticketing_daily_status
                    WHERE emp_key = ? AND tgl <= ? AND status_kerja IN ('active', 'idle')
                    ORDER BY tgl DESC LIMIT 14
                    """,
                    (key, tgl),
                ).fetchall()
                cnt = 0
                for r in rows:
                    if r["status_kerja"] == "idle":
                        cnt += 1
                    else:
                        break
                streaks[key] = max(1, cnt)
        return streaks

    def get_monthly_it_productivity(self, year: int, month: int) -> list[dict[str, Any]]:
        """Compute objective monthly % productive scheduled days per IT staff from tracked recaps."""
        prefix = f"{year:04d}-{month:02d}-"
        with self._state_lock:
            rows = self._state_conn.execute(
                """
                SELECT
                    emp_key,
                    MAX(emp_name) AS nama,
                    COUNT(*) AS scheduled_days,
                    SUM(CASE WHEN status_kerja = 'active' THEN 1 ELSE 0 END) AS active_days,
                    SUM(CASE WHEN status_kerja = 'idle' THEN 1 ELSE 0 END) AS idle_days
                FROM ticketing_daily_status
                WHERE tgl LIKE ?
                GROUP BY emp_key
                ORDER BY active_days DESC, nama ASC
                """,
                (f"{prefix}%",),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            total = int(r["scheduled_days"] or 0)
            act = int(r["active_days"] or 0)
            pct = round((act / total) * 100, 1) if total > 0 else 0.0
            out.append(
                {
                    "nama": str(r["nama"]),
                    "scheduled_days": total,
                    "active_days": act,
                    "idle_days": int(r["idle_days"] or 0),
                    "productivity_pct": pct,
                }
            )
        return out

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    @property
    def wa_instance_name(self) -> str:
        return (self.config.wa_instance_name or "").strip()

    def list_wa_groups(self) -> list[dict[str, Any]]:
        if self._wa_client is None or not self._wa_client.is_configured:
            raise RuntimeError("Evolution WA untuk Ticketing belum terkonfigurasi atau nonaktif.")
        return self._wa_client.fetch_all_groups()

    def send_daily_wa_report(
        self,
        target_date: date | None = None,
        *,
        group_jid: str = "",
        shift_group: str = "all",
        mode: str = "recap",
    ) -> dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("Koneksi Ticketing dinonaktifkan.")
        if self._wa_client is None or not self._wa_client.is_configured:
            raise RuntimeError("Evolution WA untuk Ticketing belum terkonfigurasi.")
        dest = (group_jid or self.config.wa_group_jid or "").strip()
        if not dest:
            raise RuntimeError("wa_group_jid belum dipilih/diisi.")
        tdate = target_date or date.today()
        report = self.get_daily_report(tdate)
        streaks = self.record_and_compute_streaks(report, shift_group=shift_group) if mode == "recap" else {}
        text, mentioned = build_daily_wa_payload(report, shift_group=shift_group, mode=mode, streaks=streaks)
        if not text:
            return {
                "ok": True,
                "skipped": True,
                "date": tdate.isoformat(),
                "shift_group": shift_group,
                "mode": mode,
                "reason": "Semua pegawai terjadwal sudah memiliki aktivitas tiket.",
            }
        # Anti-ban: simulate brief human typing presence before sending to WA group.
        try:
            self._wa_client.send_presence(dest, random.randint(1500, 3000), "composing")
        except Exception as exc:
            logger.debug("Presence WA dilewati: %s", exc)
        self._wa_client.send_text(dest, text, mentioned=mentioned or None)

        # Tiered escalation: notify supervisor privately when any staff hits >= 3 consecutive 0% days.
        escalated = [
            (str(x.get("nama") or ""), streaks.get(_normalize_person_name(str(x.get("nama") or "")), 0))
            for x in (report.get("it_schedule") or [])
            if x.get("status_kerja") == "idle"
            and streaks.get(_normalize_person_name(str(x.get("nama") or "")), 0) >= 3
        ]
        if escalated and self._on_escalation is not None:
            esc_lines = [f"• {name}: {days} hari terjadwal berturut-turut 0%" for name, days in escalated]
            try:
                self._on_escalation(
                    f"Eskalasi Ticketing IT ({tdate.isoformat()})",
                    "Pegawai berikut tercatat 0% aktivitas tiket ≥ 3 hari terjadwal berturut-turut:\n"
                    + "\n".join(esc_lines),
                )
            except Exception as exc:
                logger.warning("Gagal kirim eskalasi atasan: %s", exc)

        return {
            "ok": True,
            "skipped": False,
            "date": tdate.isoformat(),
            "shift_group": shift_group,
            "mode": mode,
            "instance": self.wa_instance_name,
            "group_jid": dest,
            "mentioned": mentioned,
            "streaks": streaks,
            "escalated": [n for n, _d in escalated],
            "preview": text,
        }

    def start_wa_scheduler(self) -> None:
        if (
            not self.enabled
            or not self.config.wa_send_enabled
            or not (self.config.wa_group_jid or "").strip()
            or self._wa_client is None
            or not self._wa_client.is_configured
        ):
            return
        if self._sched_thread is not None and self._sched_thread.is_alive():
            return
        self._stop_event.clear()
        self._sched_thread = threading.Thread(
            target=self._wa_scheduler_loop,
            daemon=True,
            name="ticketing-wa-scheduler",
        )
        self._sched_thread.start()

    @staticmethod
    def _parse_hhmm(raw: str, fallback_min: int) -> int:
        parts = (raw or "").strip().split(":")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h * 60 + m
        return fallback_min

    def _wa_scheduler_loop(self) -> None:
        # 2 final recaps only (no reminders): Pagi & Siang from config,
        # each with a random 0..15 minute anti-ban jitter per day.
        pagi_min = self._parse_hhmm(self.config.wa_pagi_time, 14 * 60 + 5)
        siang_min = self._parse_hhmm(self.config.wa_siang_time, 22 * 60 + 5)
        schedule = (
            (pagi_min, "pagi"),
            (siang_min, "siang"),
        )
        while not self._stop_event.wait(30):
            now = datetime.now()
            today_str = now.date().isoformat()
            if len(self._sent_slots) > 16:
                self._sent_slots = {s for s in self._sent_slots if s[0] == today_str}
                self._daily_jitter = {k: v for k, v in self._daily_jitter.items() if k[0] == today_str}
            now_min = now.hour * 60 + now.minute
            for base_min, shift_group in schedule:
                slot_key = (today_str, shift_group)
                if slot_key in self._sent_slots:
                    continue
                jitter = self._daily_jitter.setdefault(slot_key, random.randint(0, 15))
                target_min = base_min + jitter
                if target_min <= now_min < target_min + 20:
                    try:
                        self.send_daily_wa_report(now.date(), shift_group=shift_group, mode="recap")
                        self._sent_slots.add(slot_key)
                        logger.info("WA Ticketing %s/recap terkirim (+%dm jitter).", shift_group, jitter)
                    except Exception as exc:
                        logger.warning("Gagal kirim WA Ticketing %s/recap: %s", shift_group, exc)

    def close(self) -> None:
        self._stop_event.set()
        if self._sched_thread is not None and self._sched_thread.is_alive():
            self._sched_thread.join(timeout=2)
        self._db.close()
        if self._khanza_db is not None:
            self._khanza_db.close()
        if self._wa_client is not None:
            self._wa_client.close()
        with self._state_lock:
            self._state_conn.close()

    def get_it_schedule_for_date(self, target_date: date) -> tuple[list[dict[str, Any]], str]:
        """Fetch active IT staff and their shift for target_date from Khanza DB #1 (read-only)."""
        if self._khanza_db is None:
            return [], "Koneksi DB Khanza belum disambungkan ke TicketingService."
        day_col = f"h{target_date.day}"
        if not (1 <= target_date.day <= 31):
            return [], "Tanggal tidak valid."
        tahun = f"{target_date.year:04d}"
        bulan = f"{target_date.month:02d}"
        try:
            with self._khanza_db.session_cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        p.id,
                        p.nik,
                        p.nama,
                        p.jbtn,
                        COALESCE(pt.no_telp, '') AS no_telp,
                        COALESCE(j.`{day_col}`, '') AS shift_hari_ini
                    FROM pegawai p
                    LEFT JOIN petugas pt
                        ON pt.nip = p.nik
                    LEFT JOIN jadwal_pegawai j
                        ON j.id = p.id AND j.tahun = %s AND j.bulan = %s
                    WHERE p.departemen = 'IT'
                      AND p.stts_aktif = 'AKTIF'
                    ORDER BY p.nama ASC
                    """,
                    (tahun, bulan),
                )
                return _serialize_rows(cur.fetchall()), ""
        except Exception as exc:
            return [], f"Jadwal Khanza tidak dapat dibaca: {exc}"

    def test_connection(self) -> dict[str, Any]:
        """Run SELECT 1 and verify read access to the 6 core ticketing tables."""
        if not self.enabled:
            return {
                "ok": False,
                "message": "Koneksi Ticketing dinonaktifkan. Set ticketing.enabled=true di config.json.",
                "tables": {},
                "total_tickets": 0,
            }
        ok, msg = self._db.test_connection()
        if not ok:
            return {"ok": False, "message": msg, "tables": {}, "total_tickets": 0}

        tables_status: dict[str, bool] = {}
        total_tickets = 0
        try:
            with self._db.session_cursor() as cur:
                for tbl in _CORE_TABLES:
                    try:
                        cur.execute(f"SELECT 1 FROM `{tbl}` LIMIT 1")
                        tables_status[tbl] = True
                    except Exception:
                        tables_status[tbl] = False
                if tables_status.get("tickets"):
                    cur.execute("SELECT COUNT(*) AS cnt FROM tickets WHERE is_draft = 0")
                    row = cur.fetchone() or {}
                    total_tickets = int(row.get("cnt") or 0)
        except Exception as exc:
            return {"ok": False, "message": str(exc), "tables": tables_status, "total_tickets": 0}

        missing = [t for t, present in tables_status.items() if not present]
        if missing:
            return {
                "ok": False,
                "message": f"Terhubung, tetapi tabel tidak ditemukan / akses ditolak: {', '.join(missing)}",
                "tables": tables_status,
                "total_tickets": total_tickets,
            }
        return {
            "ok": True,
            "message": msg,
            "tables": tables_status,
            "total_tickets": total_tickets,
        }

    def get_daily_report(self, target_date: date) -> dict[str, Any]:
        """Fetch read-only daily ticketing report (KPI, per-staff, per-ticket, comments, activities)."""
        start_dt = f"{target_date.isoformat()} 00:00:00"
        end_dt = f"{(target_date + timedelta(days=1)).isoformat()} 00:00:00"
        internal_clause = "" if self.config.include_internal_comments else "AND tc.is_internal = 0"

        with self._db.session_cursor() as cur:
            # 1. KPI summary for the day
            cur.execute(
                """
                SELECT
                    COUNT(DISTINCT t.id) AS created_today,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 0 THEN t.id END) AS open_created,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 1 THEN t.id END) AS closed_created
                FROM tickets t
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                WHERE t.is_draft = 0
                  AND t.created_at >= %s AND t.created_at < %s
                """,
                (start_dt, end_dt),
            )
            created_row = cur.fetchone() or {}

            # 2. Query C — staff daily performance summary
            cur.execute(
                f"""
                SELECT
                    u.id AS user_id,
                    u.name AS petugas,
                    u.role,
                    COUNT(tc.id) AS total_komentar,
                    COUNT(DISTINCT tc.ticket_id) AS total_tiket_disentuh,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 0 THEN tc.ticket_id END) AS tiket_masih_terbuka,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 1 THEN tc.ticket_id END) AS tiket_sudah_tertutup,
                    COUNT(CASE WHEN tc.is_resolution = 1 THEN 1 END) AS total_komentar_resolusi
                FROM ticket_comments tc
                JOIN tickets t ON t.id = tc.ticket_id
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                JOIN users u ON u.id = tc.user_id
                WHERE t.is_draft = 0
                  AND tc.created_at >= %s AND tc.created_at < %s
                  AND u.role IN ('admin', 'staff')
                  {internal_clause}
                GROUP BY u.id, u.name, u.role
                ORDER BY total_tiket_disentuh DESC, total_komentar DESC
                """,
                (start_dt, end_dt),
            )
            staff_summary = _serialize_rows(cur.fetchall())

            # 3. Query D — 1 row per active ticket today (+ collaborators + comment summary)
            cur.execute(
                f"""
                SELECT
                    t.id,
                    t.ticket_number,
                    t.title AS judul_tiket,
                    t.dep_id,
                    ts.name AS status_tiket,
                    ts.is_closed,
                    CASE WHEN ts.is_closed = 1 THEN 'Tertutup' ELSE 'Terbuka' END AS kondisi_status,
                    u_assignee.name AS petugas_utama,
                    (
                        SELECT GROUP_CONCAT(DISTINCT u_col.name ORDER BY u_col.name SEPARATOR ', ')
                        FROM ticket_collaborators tcol
                        JOIN users u_col ON u_col.id = tcol.user_id
                        WHERE tcol.ticket_id = t.id
                    ) AS kolaborator,
                    GROUP_CONCAT(
                        CONCAT('[', DATE_FORMAT(tc.created_at, '%%H:%%i'), '] ', u_com.name, ': ', tc.body)
                        ORDER BY tc.created_at ASC
                        SEPARATOR '\n'
                    ) AS ringkasan_komentar_hari_ini
                FROM ticket_comments tc
                JOIN tickets t ON t.id = tc.ticket_id
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                JOIN users u_com ON u_com.id = tc.user_id
                LEFT JOIN users u_assignee ON u_assignee.id = t.assignee_id
                WHERE t.is_draft = 0
                  AND tc.created_at >= %s AND tc.created_at < %s
                  {internal_clause}
                GROUP BY t.id, t.ticket_number, t.title, t.dep_id, ts.name, ts.is_closed, u_assignee.name
                ORDER BY ts.is_closed ASC, t.ticket_number ASC
                """,
                (start_dt, end_dt),
            )
            tickets_active = _serialize_rows(cur.fetchall())

            # 4. Query A — detailed staff comments
            cur.execute(
                f"""
                SELECT
                    tc.created_at AS waktu_komentar,
                    t.ticket_number,
                    t.title AS judul_tiket,
                    t.dep_id,
                    u_petugas.name AS petugas_komentar,
                    u_petugas.role AS role_petugas,
                    u_assignee.name AS petugas_utama,
                    ts.name AS status_tiket,
                    CASE WHEN ts.is_closed = 1 THEN 'Tertutup' ELSE 'Terbuka' END AS kondisi_status,
                    CASE WHEN tc.is_internal = 1 THEN 'Internal' ELSE 'Publik' END AS jenis_komentar,
                    tc.is_resolution AS komentar_resolusi,
                    tc.body AS isi_komentar,
                    t.resolved_at,
                    t.closed_at
                FROM ticket_comments tc
                JOIN tickets t ON t.id = tc.ticket_id
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                JOIN users u_petugas ON u_petugas.id = tc.user_id
                LEFT JOIN users u_assignee ON u_assignee.id = t.assignee_id
                WHERE t.is_draft = 0
                  AND tc.created_at >= %s AND tc.created_at < %s
                  AND u_petugas.role IN ('admin', 'staff')
                  {internal_clause}
                ORDER BY u_petugas.name ASC, tc.created_at ASC
                LIMIT 300
                """,
                (start_dt, end_dt),
            )
            comments = _serialize_rows(cur.fetchall())

            # 5. Query B — activity audit log
            cur.execute(
                """
                SELECT
                    ta.created_at AS waktu_aktivitas,
                    t.ticket_number,
                    t.title AS judul_tiket,
                    u.name AS pelaku,
                    u.role AS role_pelaku,
                    ta.action,
                    ta.old_value,
                    ta.new_value,
                    ta.description,
                    ts.name AS status_sekarang,
                    CASE WHEN ts.is_closed = 1 THEN 'Tertutup' ELSE 'Terbuka' END AS kondisi_status
                FROM ticket_activities ta
                JOIN tickets t ON t.id = ta.ticket_id
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                LEFT JOIN users u ON u.id = ta.user_id
                WHERE t.is_draft = 0
                  AND ta.created_at >= %s AND ta.created_at < %s
                ORDER BY ta.created_at DESC
                LIMIT 300
                """,
                (start_dt, end_dt),
            )
            activities = _serialize_rows(cur.fetchall())

        open_touched = sum(1 for row in tickets_active if int(row.get("is_closed") or 0) == 0)
        closed_touched = sum(1 for row in tickets_active if int(row.get("is_closed") or 0) == 1)
        res_comments = sum(int(row.get("total_komentar_resolusi") or 0) for row in staff_summary)

        # Cross-match IT schedule from Khanza DB #1 with ticket comments & activities from DB #2.
        activity_by_norm: dict[str, dict[str, Any]] = {}
        for s in staff_summary:
            key = _normalize_person_name(str(s.get("petugas") or ""))
            if not key:
                continue
            entry = activity_by_norm.setdefault(
                key,
                {
                    "tiket_disentuh": 0,
                    "tiket_terbuka": 0,
                    "tiket_tertutup": 0,
                    "komentar": 0,
                    "aktivitas": 0,
                    "resolusi": 0,
                    "tiket_set": set(),
                },
            )
            entry["tiket_disentuh"] = max(entry["tiket_disentuh"], int(s.get("total_tiket_disentuh") or 0))
            entry["tiket_terbuka"] = max(entry["tiket_terbuka"], int(s.get("tiket_masih_terbuka") or 0))
            entry["tiket_tertutup"] = max(entry["tiket_tertutup"], int(s.get("tiket_sudah_tertutup") or 0))
            entry["komentar"] += int(s.get("total_komentar") or 0)
            entry["resolusi"] += int(s.get("total_komentar_resolusi") or 0)
        for act in activities:
            pelaku = str(act.get("pelaku") or "")
            key = _normalize_person_name(pelaku)
            if not key:
                continue
            entry = activity_by_norm.setdefault(
                key,
                {
                    "tiket_disentuh": 0,
                    "tiket_terbuka": 0,
                    "tiket_tertutup": 0,
                    "komentar": 0,
                    "aktivitas": 0,
                    "resolusi": 0,
                    "tiket_set": set(),
                },
            )
            entry["aktivitas"] += 1
            tnum = str(act.get("ticket_number") or "")
            if tnum:
                entry["tiket_set"].add(tnum)

        sched_rows, schedule_note = self.get_it_schedule_for_date(target_date)
        it_schedule: list[dict[str, Any]] = []
        for emp in sched_rows:
            shift = str(emp.get("shift_hari_ini") or "").strip()
            scheduled = bool(shift)
            matched = _match_activity(str(emp.get("nama") or ""), activity_by_norm)
            komentar = int(matched["komentar"]) if matched else 0
            aktivitas = int(matched["aktivitas"]) if matched else 0
            tiket_cnt = max(
                int(matched["tiket_disentuh"]) if matched else 0,
                len(matched["tiket_set"]) if matched else 0,
            )
            has_work = komentar > 0 or aktivitas > 0
            if scheduled and has_work:
                status_kerja = "active"
            elif scheduled and not has_work:
                status_kerja = "idle"
            elif not scheduled and has_work:
                status_kerja = "off_active"
            else:
                status_kerja = "off"
            it_schedule.append(
                {
                    "id": emp.get("id"),
                    "nik": emp.get("nik"),
                    "nama": emp.get("nama"),
                    "jbtn": emp.get("jbtn"),
                    "no_telp": str(emp.get("no_telp") or "").strip(),
                    "shift": shift or "Libur / Kosong",
                    "scheduled": scheduled,
                    "status_kerja": status_kerja,
                    "tiket_disentuh": tiket_cnt,
                    "tiket_terbuka": int(matched["tiket_terbuka"]) if matched else 0,
                    "tiket_tertutup": int(matched["tiket_tertutup"]) if matched else 0,
                    "total_komentar": komentar,
                    "total_aktivitas": aktivitas,
                    "total_resolusi": int(matched["resolusi"]) if matched else 0,
                }
            )

        sched_active = sum(1 for x in it_schedule if x["status_kerja"] == "active")
        sched_idle = sum(1 for x in it_schedule if x["status_kerja"] == "idle")

        return {
            "date": target_date.isoformat(),
            "include_internal_comments": bool(self.config.include_internal_comments),
            "schedule_note": schedule_note,
            "summary": {
                "created_today": int(created_row.get("created_today") or 0),
                "open_created": int(created_row.get("open_created") or 0),
                "closed_created": int(created_row.get("closed_created") or 0),
                "touched_today": len(tickets_active),
                "open_touched": open_touched,
                "closed_touched": closed_touched,
                "resolution_comments": res_comments,
                "total_comments": len(comments),
                "total_activities": len(activities),
                "it_scheduled_active": sched_active,
                "it_scheduled_idle": sched_idle,
            },
            "it_schedule": it_schedule,
            "staff_summary": staff_summary,
            "tickets_active": tickets_active,
            "comments": comments,
            "activities": activities,
        }

    def get_monthly_report(self, year: int, month: int) -> dict[str, Any]:
        """Fetch read-only monthly ticketing report with per-day breakdown and per-staff summary."""
        days_in_month = calendar.monthrange(year, month)[1]
        start_date = date(year, month, 1)
        end_date = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        start_dt = f"{start_date.isoformat()} 00:00:00"
        end_dt = f"{end_date.isoformat()} 00:00:00"
        internal_clause = "" if self.config.include_internal_comments else "AND tc.is_internal = 0"

        with self._db.session_cursor() as cur:
            cur.execute(
                """
                SELECT
                    DATE(t.created_at) AS tgl,
                    COUNT(t.id) AS created,
                    COUNT(CASE WHEN ts.is_closed = 0 THEN 1 END) AS open_count,
                    COUNT(CASE WHEN ts.is_closed = 1 THEN 1 END) AS closed_count,
                    COUNT(CASE WHEN t.resolved_at IS NOT NULL THEN 1 END) AS resolved_count
                FROM tickets t
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                WHERE t.is_draft = 0
                  AND t.created_at >= %s AND t.created_at < %s
                GROUP BY DATE(t.created_at)
                ORDER BY tgl ASC
                """,
                (start_dt, end_dt),
            )
            daily_rows = cur.fetchall()

            cur.execute(
                f"""
                SELECT
                    u.id AS user_id,
                    u.name AS petugas,
                    u.role,
                    COUNT(tc.id) AS total_komentar,
                    COUNT(DISTINCT tc.ticket_id) AS total_tiket_disentuh,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 0 THEN tc.ticket_id END) AS tiket_masih_terbuka,
                    COUNT(DISTINCT CASE WHEN ts.is_closed = 1 THEN tc.ticket_id END) AS tiket_sudah_tertutup,
                    COUNT(CASE WHEN tc.is_resolution = 1 THEN 1 END) AS total_komentar_resolusi
                FROM ticket_comments tc
                JOIN tickets t ON t.id = tc.ticket_id
                JOIN ticket_statuses ts ON ts.id = t.ticket_status_id
                JOIN users u ON u.id = tc.user_id
                WHERE t.is_draft = 0
                  AND tc.created_at >= %s AND tc.created_at < %s
                  AND u.role IN ('admin', 'staff')
                  {internal_clause}
                GROUP BY u.id, u.name, u.role
                ORDER BY total_tiket_disentuh DESC, total_komentar DESC
                """,
                (start_dt, end_dt),
            )
            staff_summary = _serialize_rows(cur.fetchall())

        by_day: dict[str, dict[str, int]] = {}
        for r in daily_rows:
            tgl_key = _iso_val(r.get("tgl")) or ""
            by_day[tgl_key] = {
                "created": int(r.get("created") or 0),
                "open": int(r.get("open_count") or 0),
                "closed": int(r.get("closed_count") or 0),
                "resolved": int(r.get("resolved_count") or 0),
            }

        daily_breakdown: list[dict[str, Any]] = []
        total_created = total_open = total_closed = total_resolved = 0
        for day_num in range(1, days_in_month + 1):
            d_str = date(year, month, day_num).isoformat()
            stats = by_day.get(d_str, {"created": 0, "open": 0, "closed": 0, "resolved": 0})
            total_created += stats["created"]
            total_open += stats["open"]
            total_closed += stats["closed"]
            total_resolved += stats["resolved"]
            daily_breakdown.append(
                {
                    "date": d_str,
                    "day": day_num,
                    "created": stats["created"],
                    "open": stats["open"],
                    "closed": stats["closed"],
                    "resolved": stats["resolved"],
                }
            )

        return {
            "year": year,
            "month": month,
            "month_label": f"{year:04d}-{month:02d}",
            "include_internal_comments": bool(self.config.include_internal_comments),
            "summary": {
                "total_created": total_created,
                "open": total_open,
                "closed": total_closed,
                "resolved": total_resolved,
            },
            "daily_breakdown": daily_breakdown,
            "staff_summary": staff_summary,
            "it_productivity": self.get_monthly_it_productivity(year, month),
        }
