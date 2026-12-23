"""Lightweight non-blocking log analytics, template mining, and streaming anomaly detection."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import logging
from pathlib import Path
import pickle
import queue
import re
import sqlite3
import statistics
import threading
import time
from typing import Any

from mobilejkn.config import AnalyticsConfig

logger = logging.getLogger("mobilejkn.analytics")

# Optional ML libraries (declared in pyproject.toml). Fallback cleanly in minimal dev environments.
try:
    from drain3 import TemplateMiner
    from drain3.template_miner_config import TemplateMinerConfig
    HAS_DRAIN3 = True
except Exception:  # pragma: no cover - depends on installed extras
    TemplateMiner = None  # type: ignore[assignment]
    TemplateMinerConfig = None  # type: ignore[assignment]
    HAS_DRAIN3 = False

try:
    from river.anomaly import HalfSpaceTrees
    HAS_RIVER = True
except Exception:  # pragma: no cover - depends on installed extras
    HalfSpaceTrees = None  # type: ignore[assignment]
    HAS_RIVER = False

_STATUS_CODE_RE = re.compile(r"\b(20[0-9]|40[0-9]|429|50[0-9])\b")
_NO_RAWAT_RE = re.compile(r"\b\d{4}/\d{2}/\d{2}/\d{6}\b")
_BOOKING_RE = re.compile(r"\b\d{14}\b")
_NUMBER_RE = re.compile(r"\b\d+\b")
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)

_RECOMMENDATION_RULES: tuple[tuple[str, str], ...] = (
    ("tidak dapat membatalkan antrian", "Antrean kemungkinan sudah diproses/batal di BPJS. Tandai lokal agar tidak di-retry berulang."),
    ("taskid=4 belum ada", "Urutan Task ID loncat: pastikan waktu mulai pelayanan poli (Task 4) terkirim sebelum Task 5."),
    ("belum selesai dilayani pada poli", "Farmasi memproses resep lebih cepat dari penyelesaian poli. Pastikan Task 5 terkirim sebelum add antrean farmasi."),
    ("getlisttask gagal (204)", "Kodebooking belum terdaftar di BPJS. Periksa apakah Add Antrean berhasil terkirim atau gunakan fitur Kirim Manual."),
    ("http 429", "Kuota API/rate limit penuh. Kurangi max_workers atau perpanjang interval sinkronisasi sementara."),
    ("command denied", "Privilege MySQL kurang (INSERT/UPDATE). Berikan izin pada user DB untuk tabel yang disebut."),
    ("too many open files", "Batas file descriptor habis. Cek jumlah FD aktif container (/proc/1/fd) dan pastikan koneksi HTTP/SQLite ditutup."),
    ("unable to open database file", "Gagal membuka SQLite (biasanya karena FD habis atau izin folder /app/data). Periksa ulimit & ownership volume."),
    ("duplicate", "Data sudah ada di server tujuan. Pastikan respons ID tersimpan di DB lokal agar tidak dikirim ulang."),
    ("timeout", "Server tujuan lambat merespons. Cek konektivitas jaringan atau naikkan timeout secukupnya."),
)


def resolve_analytics_db_path(config: AnalyticsConfig) -> Path:
    """Resolve persistent SQLite path for log analytics without touching Khanza MySQL."""
    configured = (config.state_db_path or "").strip()
    if configured:
        return Path(configured)
    if Path("/app/data").is_dir():
        return Path("/app/data/log_analytics.db")
    return Path("data/log_analytics.db")


def _extract_code(message: str) -> str:
    match = _STATUS_CODE_RE.search(message)
    return match.group(1) if match else ""


def _fallback_template(message: str) -> str:
    text = _NO_RAWAT_RE.sub("<NO_RAWAT>", message)
    text = _UUID_RE.sub("<UUID>", text)
    text = _BOOKING_RE.sub("<BOOKING>", text)
    text = re.sub(r"\bTask\s+\d+\b", "Task <ID>", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\b", "<TS>", text)
    return _NUMBER_RE.sub("<NUM>", text).strip()


def _stable_template_id(service: str, pattern: str) -> str:
    digest = hashlib.sha256(f"{service}|{pattern}".encode("utf-8", errors="ignore")).hexdigest()
    return f"tpl_{digest[:12]}"


def _suggest_recommendation(pattern: str, sample: str) -> str:
    haystack = f"{pattern} {sample}".lower()
    for needle, rec in _RECOMMENDATION_RULES:
        if needle in haystack:
            return rec
    return "Pantau frekuensi kejadian; tandai 'Selesai' atau 'Abaikan' setelah diverifikasi tim IT."


def _parse_range_hours(range_key: str) -> int:
    return {
        "24h": 24,
        "7d": 24 * 7,
        "30d": 24 * 30,
        "90d": 24 * 90,
    }.get((range_key or "24h").strip().lower(), 24)


def _robust_z_score(value: float, history: list[float]) -> tuple[float, float]:
    """Return ``(z_score, median)`` using MAD for outlier-resistant baseline scoring."""
    if not history:
        return 0.0, value
    med = float(statistics.median(history))
    deviations = [abs(x - med) for x in history]
    mad = float(statistics.median(deviations))
    if mad > 0:
        return (value - med) / (1.4826 * mad), med
    std = float(statistics.pstdev(history)) if len(history) >= 2 else 0.0
    if std > 0:
        return (value - med) / std, med
    return (0.0 if value <= med else 4.0), med


class _TemplateMinerAdapter:
    """Thin wrapper over ``drain3.TemplateMiner`` with a pure-Python fallback."""

    def __init__(self) -> None:
        self._miner: Any | None = None
        if HAS_DRAIN3 and TemplateMiner is not None and TemplateMinerConfig is not None:
            cfg = TemplateMinerConfig()
            cfg.drain_depth = 4
            cfg.drain_sim_th = 0.5
            cfg.drain_max_children = 100
            self._miner = TemplateMiner(config=cfg)

    @property
    def engine_name(self) -> str:
        return "drain3" if self._miner is not None else "regex_fallback"

    def mine(self, service: str, message: str) -> tuple[str, str]:
        cleaned = (message or "").strip()
        if self._miner is not None:
            res = self._miner.add_log_message(f"[{service}] {cleaned}")
            pattern = str(res.get("template_mined") or cleaned).strip()
            # Strip leading "[service] " so templates stay readable in UI.
            prefix = f"[{service}] "
            if pattern.startswith(prefix):
                pattern = pattern[len(prefix):]
            cluster_id = res.get("cluster_id")
            if cluster_id is not None:
                return f"d3_{service}_{cluster_id}", pattern
            return _stable_template_id(service, pattern), pattern
        pattern = _fallback_template(cleaned)
        return _stable_template_id(service, pattern), pattern

    def dump_state(self) -> bytes | None:
        if self._miner is None:
            return None
        try:
            return pickle.dumps(self._miner.drain)
        except Exception:
            return None

    def load_state(self, blob: bytes | None) -> None:
        if self._miner is None or not blob:
            return
        try:
            self._miner.drain = pickle.loads(blob)
        except Exception:
            logger.warning("Failed to restore drain3 state; starting fresh.")


class LogAnalyticsService:
    """Non-blocking collector, SQLite WAL store, template miner, and anomaly detector."""

    def __init__(self, config: AnalyticsConfig | None = None) -> None:
        self._config = config or AnalyticsConfig()
        self._db_path = resolve_analytics_db_path(self._config)
        self._lock = threading.RLock()
        self._queue: queue.Queue[tuple[str, str, str, str, str, str]] = queue.Queue(maxsize=5000)
        self._dropped_count = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_analyze_mono = 0.0
        self._last_prune_day = ""

        if str(self._db_path) != ":memory:":
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if str(self._db_path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

        self._miner = _TemplateMinerAdapter()
        self._load_miner_state()
        self._models: dict[str, Any] = {}
        self._load_anomaly_models()

    @property
    def dropped_count(self) -> int:
        return self._dropped_count

    @property
    def active_anomaly_mode(self) -> str:
        return "half_space_trees" if HAS_RIVER else "baseline"

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS log_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    hour_bucket TEXT NOT NULL,
                    day_bucket TEXT NOT NULL,
                    service TEXT NOT NULL,
                    level TEXT NOT NULL,
                    code TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL DEFAULT '',
                    entity_id TEXT NOT NULL DEFAULT '',
                    template_id TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_la_events_ts ON log_events(ts);
                CREATE INDEX IF NOT EXISTS idx_la_events_svc_hour ON log_events(service, hour_bucket);
                CREATE INDEX IF NOT EXISTS idx_la_events_entity ON log_events(entity_id, ts);
                CREATE INDEX IF NOT EXISTS idx_la_events_tpl ON log_events(template_id, ts);

                CREATE TABLE IF NOT EXISTS log_templates (
                    template_id TEXT PRIMARY KEY,
                    service TEXT NOT NULL,
                    pattern TEXT NOT NULL,
                    sample_message TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    total_count INTEGER NOT NULL DEFAULT 0,
                    recommendation TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hourly_rollups (
                    hour_bucket TEXT NOT NULL,
                    service TEXT NOT NULL,
                    level TEXT NOT NULL,
                    template_id TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (hour_bucket, service, level, template_id)
                );

                CREATE TABLE IF NOT EXISTS daily_rollups (
                    day_bucket TEXT NOT NULL,
                    service TEXT NOT NULL,
                    level TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (day_bucket, service, level)
                );

                CREATE TABLE IF NOT EXISTS anomaly_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bucket TEXT NOT NULL,
                    service TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    score REAL NOT NULL,
                    expected_errors REAL NOT NULL,
                    actual_errors INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (bucket, service)
                );

                CREATE TABLE IF NOT EXISTS drain3_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    state_blob BLOB,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS model_state (
                    key TEXT PRIMARY KEY,
                    state_blob BLOB NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def _load_miner_state(self) -> None:
        with self._lock:
            row = self._conn.execute("SELECT state_blob FROM drain3_state WHERE id = 1").fetchone()
        if row and row["state_blob"]:
            self._miner.load_state(row["state_blob"])

    def _save_miner_state(self) -> None:
        blob = self._miner.dump_state()
        if not blob:
            return
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO drain3_state (id, state_blob, updated_at) VALUES (1, ?, ?)",
                (blob, now_iso),
            )
            self._conn.commit()

    def _load_anomaly_models(self) -> None:
        if not HAS_RIVER:
            return
        with self._lock:
            rows = self._conn.execute("SELECT key, state_blob FROM model_state").fetchall()
        for row in rows:
            try:
                self._models[str(row["key"])] = pickle.loads(row["state_blob"])
            except Exception:
                continue

    def _save_anomaly_model(self, service: str, model: Any) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        try:
            blob = pickle.dumps(model)
        except Exception:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO model_state (key, state_blob, updated_at) VALUES (?, ?, ?)",
                (service, blob, now_iso),
            )
            self._conn.commit()

    def enqueue(
        self,
        *,
        timestamp: datetime,
        service: str,
        level: str,
        message: str,
        task_id: str | None = None,
        entity_id: str | None = None,
    ) -> None:
        """Push one event into the non-blocking in-memory buffer (O(1))."""
        if not self._config.enabled:
            return
        item = (
            timestamp.isoformat(timespec="seconds"),
            (service or "worker").strip().lower() or "worker",
            (level or "info").strip().lower() or "info",
            (message or "").strip(),
            str(task_id or "").strip(),
            str(entity_id or "").strip(),
        )
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._dropped_count += 1

    def start(self) -> None:
        if not self._config.enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="log-analytics-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 3.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=max(0.0, timeout_seconds))
        self.flush_batch(max_items=5000)
        self._save_miner_state()
        self._thread = None

    def close(self) -> None:
        self.stop(timeout_seconds=1.5)
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _run_loop(self) -> None:
        flush_sec = max(1.0, float(self._config.flush_interval_seconds))
        analyze_sec = max(60.0, float(self._config.analyze_interval_minutes) * 60.0)
        while not self._stop_event.is_set():
            self._stop_event.wait(timeout=flush_sec)
            try:
                flushed = self.flush_batch(max_items=200)
                if flushed > 0:
                    self._save_miner_state()
                now_mono = time.monotonic()
                if now_mono - self._last_analyze_mono >= analyze_sec:
                    self._last_analyze_mono = now_mono
                    self.run_anomaly_detection()
                today = datetime.now().strftime("%Y-%m-%d")
                if self._last_prune_day != today:
                    self._last_prune_day = today
                    self.prune_old_data()
            except Exception as exc:
                logger.warning("Log analytics worker tick failed: %s", exc)

    def flush_batch(self, *, max_items: int = 100) -> int:
        """Drain queued events, mine templates, insert raw rows, and update rollups."""
        batch: list[tuple[str, str, str, str, str, str]] = []
        while len(batch) < max_items:
            try:
                batch.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if not batch:
            return 0

        event_rows: list[tuple[Any, ...]] = []
        tpl_agg: dict[str, dict[str, Any]] = {}
        hourly_agg: dict[tuple[str, str, str, str], int] = defaultdict(int)
        daily_agg: dict[tuple[str, str, str], int] = defaultdict(int)

        for ts, service, level, message, task_id, entity_id in batch:
            hour_bucket = ts[:13] + ":00:00"
            day_bucket = ts[:10]
            code = _extract_code(message)
            template_id, pattern = self._miner.mine(service, message)
            event_rows.append(
                (ts, hour_bucket, day_bucket, service, level, code, task_id, entity_id, template_id, message)
            )
            agg = tpl_agg.get(template_id)
            if agg is None:
                tpl_agg[template_id] = {
                    "service": service,
                    "pattern": pattern,
                    "sample": message,
                    "first_seen": ts,
                    "last_seen": ts,
                    "count": 1,
                    "rec": _suggest_recommendation(pattern, message),
                }
            else:
                agg["count"] += 1
                if ts < agg["first_seen"]:
                    agg["first_seen"] = ts
                if ts >= agg["last_seen"]:
                    agg["last_seen"] = ts
                    agg["sample"] = message
            hourly_agg[(hour_bucket, service, level, template_id)] += 1
            daily_agg[(day_bucket, service, level)] += 1

        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO log_events
                    (ts, hour_bucket, day_bucket, service, level, code, task_id, entity_id, template_id, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                event_rows,
            )
            for tpl_id, agg in tpl_agg.items():
                self._conn.execute(
                    """
                    INSERT INTO log_templates
                        (template_id, service, pattern, sample_message, first_seen_at, last_seen_at,
                         total_count, recommendation, status, note, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', '', ?)
                    ON CONFLICT(template_id) DO UPDATE SET
                        pattern = excluded.pattern,
                        sample_message = excluded.sample_message,
                        last_seen_at = MAX(log_templates.last_seen_at, excluded.last_seen_at),
                        total_count = log_templates.total_count + excluded.total_count,
                        updated_at = excluded.updated_at
                    """,
                    (
                        tpl_id,
                        agg["service"],
                        agg["pattern"],
                        agg["sample"],
                        agg["first_seen"],
                        agg["last_seen"],
                        agg["count"],
                        agg["rec"],
                        now_iso,
                    ),
                )
            for (hb, svc, lvl, tpl_id), cnt in hourly_agg.items():
                self._conn.execute(
                    """
                    INSERT INTO hourly_rollups (hour_bucket, service, level, template_id, count)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(hour_bucket, service, level, template_id) DO UPDATE SET
                        count = hourly_rollups.count + excluded.count
                    """,
                    (hb, svc, lvl, tpl_id, cnt),
                )
            for (db, svc, lvl), cnt in daily_agg.items():
                self._conn.execute(
                    """
                    INSERT INTO daily_rollups (day_bucket, service, level, count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(day_bucket, service, level) DO UPDATE SET
                        count = daily_rollups.count + excluded.count
                    """,
                    (db, svc, lvl, cnt),
                )
            self._conn.commit()
        return len(batch)

    def run_anomaly_detection(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """Score latest hourly buckets using ``river.HalfSpaceTrees`` + Robust Z-score guardrail."""
        ref_now = now or datetime.now()
        current_hour = ref_now.replace(minute=0, second=0, microsecond=0)
        cutoff = (current_hour - timedelta(days=30)).isoformat(timespec="seconds")
        target_bucket = current_hour.isoformat(timespec="seconds")

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT hour_bucket, service, level, template_id, count
                FROM hourly_rollups
                WHERE hour_bucket >= ?
                """,
                (cutoff,),
            ).fetchall()

        if not rows:
            return []

        buckets: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            key = (str(r["hour_bucket"]), str(r["service"]))
            b = buckets.setdefault(
                key,
                {"error": 0, "warn": 0, "total": 0, "templates": set()},
            )
            cnt = int(r["count"])
            lvl = str(r["level"]).lower()
            b["total"] += cnt
            if lvl == "error":
                b["error"] += cnt
            elif lvl in {"warn", "warning"}:
                b["warn"] += cnt
            b["templates"].add(str(r["template_id"]))

        services = sorted({svc for _hb, svc in buckets})
        detected: list[dict[str, Any]] = []
        now_iso = ref_now.isoformat(timespec="seconds")

        for svc in services:
            cur = buckets.get((target_bucket, svc))
            if not cur:
                continue
            bad_now = float(cur["error"] + cur["warn"])
            if bad_now < 3:
                continue

            # Compare against prior buckets for the same service (prefer same hour-of-day when available).
            prior_all = [
                float(val["error"] + val["warn"])
                for (hb, s), val in buckets.items()
                if s == svc and hb < target_bucket
            ]
            target_hh = target_bucket[11:13]
            prior_same_hour = [
                float(val["error"] + val["warn"])
                for (hb, s), val in buckets.items()
                if s == svc and hb < target_bucket and hb[11:13] == target_hh
            ]
            history = prior_same_hour if len(prior_same_hour) >= 3 else prior_all
            if len(history) < 2:
                continue

            z_score, median_bad = _robust_z_score(bad_now, history)
            features = {
                "error_count": float(cur["error"]),
                "warn_count": float(cur["warn"]),
                "total_count": float(cur["total"]),
                "error_rate": float(bad_now / cur["total"]) if cur["total"] > 0 else 0.0,
                "unique_templates": float(len(cur["templates"])),
            }

            hst_score = 0.0
            mode = "baseline"
            if HAS_RIVER and HalfSpaceTrees is not None and len(prior_all) >= 48:
                model = self._models.get(svc)
                if model is None:
                    model = HalfSpaceTrees(n_trees=15, height=8, window_size=100, seed=42)
                    self._models[svc] = model
                hst_score = float(model.score_one(features))
                mode = "half_space_trees"
                # Anti concept-drift: only learn from non-extreme buckets.
                if z_score < 3.5 and hst_score < 0.78:
                    model.learn_one(features)
                    self._save_anomaly_model(svc, model)

            is_anomaly = (z_score >= 3.0 and bad_now >= 5) or (
                mode == "half_space_trees" and hst_score >= 0.78 and bad_now >= 5
            )
            if not is_anomaly:
                continue

            ratio = (bad_now / median_bad) if median_bad > 0 else bad_now
            score = round(hst_score if mode == "half_space_trees" else min(0.99, max(0.0, z_score / 6.0)), 3)
            summary = (
                f"Lonjakan warn/error {svc.upper()} pada {target_hh}:00 "
                f"({int(bad_now)} event, ~{ratio:.1f}x median {median_bad:.1f})."
            )
            with self._lock:
                cur_exec = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO anomaly_events
                        (bucket, service, mode, score, expected_errors, actual_errors,
                         summary, status, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'open', '', ?, ?)
                    """,
                    (target_bucket, svc, mode, score, round(median_bad, 2), int(bad_now), summary, now_iso, now_iso),
                )
                self._conn.commit()
                if cur_exec.rowcount:
                    detected.append(
                        {
                            "bucket": target_bucket,
                            "service": svc,
                            "mode": mode,
                            "score": score,
                            "expected_errors": round(median_bad, 2),
                            "actual_errors": int(bad_now),
                            "summary": summary,
                        }
                    )
        return detected

    def prune_old_data(self, *, now: datetime | None = None) -> dict[str, int]:
        """Delete raw events older than ``raw_retention_days`` and rollups older than ``rollup_retention_days``."""
        ref_now = now or datetime.now()
        raw_cutoff = (ref_now - timedelta(days=max(1, int(self._config.raw_retention_days)))).isoformat(
            timespec="seconds"
        )
        rollup_day_cutoff = (ref_now - timedelta(days=max(30, int(self._config.rollup_retention_days)))).strftime(
            "%Y-%m-%d"
        )
        rollup_hour_cutoff = f"{rollup_day_cutoff}T00:00:00"
        with self._lock:
            d_raw = self._conn.execute("DELETE FROM log_events WHERE ts < ?", (raw_cutoff,)).rowcount
            d_hr = self._conn.execute(
                "DELETE FROM hourly_rollups WHERE hour_bucket < ?", (rollup_hour_cutoff,)
            ).rowcount
            d_day = self._conn.execute(
                "DELETE FROM daily_rollups WHERE day_bucket < ?", (rollup_day_cutoff,)
            ).rowcount
            self._conn.execute("PRAGMA optimize")
            self._conn.commit()
        return {"raw_deleted": d_raw, "hourly_deleted": d_hr, "daily_deleted": d_day}

    def get_overview(self, *, range_key: str = "24h") -> dict[str, Any]:
        hours = _parse_range_hours(range_key)
        now = datetime.now()
        cutoff = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
        new_cutoff = (now - timedelta(hours=24)).isoformat(timespec="seconds")
        min_retries = max(2, int(self._config.stuck_retry_threshold))

        with self._lock:
            totals = self._conn.execute(
                """
                SELECT
                    COALESCE(SUM(count), 0) AS total,
                    COALESCE(SUM(CASE WHEN level = 'error' THEN count ELSE 0 END), 0) AS errors,
                    COALESCE(SUM(CASE WHEN level IN ('warn', 'warning') THEN count ELSE 0 END), 0) AS warns
                FROM hourly_rollups
                WHERE hour_bucket >= ?
                """,
                (cutoff,),
            ).fetchone()
            new_tpl = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM log_templates
                WHERE first_seen_at >= ? AND status = 'open'
                """,
                (new_cutoff,),
            ).fetchone()
            open_anom = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM anomaly_events WHERE created_at >= ? AND status = 'open'",
                (cutoff,),
            ).fetchone()
            stuck = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM (
                    SELECT entity_id FROM log_events
                    WHERE ts >= ? AND entity_id != '' AND level IN ('error', 'warn', 'warning')
                    GROUP BY entity_id
                    HAVING COUNT(*) >= ?
                )
                """,
                (cutoff, min_retries),
            ).fetchone()

        total = int(totals["total"]) if totals else 0
        errors = int(totals["errors"]) if totals else 0
        warns = int(totals["warns"]) if totals else 0
        err_rate = round(((errors + warns) / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "range": range_key,
            "total_events": total,
            "error_count": errors,
            "warn_count": warns,
            "error_rate_pct": err_rate,
            "new_templates": int(new_tpl["cnt"]) if new_tpl else 0,
            "active_anomalies": int(open_anom["cnt"]) if open_anom else 0,
            "stuck_entities": int(stuck["cnt"]) if stuck else 0,
            "dropped_count": self._dropped_count,
            "miner_engine": self._miner.engine_name,
            "anomaly_mode": self.active_anomaly_mode,
        }

    def get_trends(self, *, range_key: str = "24h", service: str = "all") -> dict[str, Any]:
        hours = _parse_range_hours(range_key)
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        svc = (service or "all").strip().lower()
        params: list[Any] = [cutoff]
        where_svc = ""
        if svc != "all":
            where_svc = " AND service = ?"
            params.append(svc)

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT hour_bucket, service, level, SUM(count) AS cnt
                FROM hourly_rollups
                WHERE hour_bucket >= ?{where_svc}
                GROUP BY hour_bucket, service, level
                ORDER BY hour_bucket ASC
                """,
                params,
            ).fetchall()

        series_map: dict[str, dict[str, Any]] = {}
        hour_heat: list[int] = [0] * 24
        weekday_issues: list[int] = [0] * 7
        weekday_total: list[int] = [0] * 7
        svc_map: dict[str, dict[str, Any]] = {}
        grand_total = 0
        grand_ok = 0
        grand_bad = 0

        for r in rows:
            hb = str(r["hour_bucket"])
            row_svc = str(r["service"])
            lvl = str(r["level"]).lower()
            cnt = int(r["cnt"])
            grand_total += cnt
            point = series_map.setdefault(hb, {"bucket": hb, "ok": 0, "warn": 0, "error": 0})
            s_row = svc_map.setdefault(
                row_svc, {"service": row_svc, "total": 0, "ok": 0, "warn": 0, "error": 0}
            )
            s_row["total"] += cnt

            try:
                wd = datetime.fromisoformat(hb).weekday()
            except ValueError:
                wd = 0
            weekday_total[wd] += cnt

            if lvl == "error":
                point["error"] += cnt
                s_row["error"] += cnt
                hour_heat[int(hb[11:13])] += cnt
                weekday_issues[wd] += cnt
                grand_bad += cnt
            elif lvl in {"warn", "warning"}:
                point["warn"] += cnt
                s_row["warn"] += cnt
                hour_heat[int(hb[11:13])] += cnt
                weekday_issues[wd] += cnt
                grand_bad += cnt
            else:
                point["ok"] += cnt
                s_row["ok"] += cnt
                grand_ok += cnt

        day_labels = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
        service_breakdown = []
        for row in sorted(svc_map.values(), key=lambda x: (x["error"] + x["warn"], x["total"]), reverse=True):
            tot = row["total"]
            row["success_rate_pct"] = round((row["ok"] / tot) * 100.0, 1) if tot > 0 else 0.0
            service_breakdown.append(row)

        insights: list[dict[str, str]] = []
        if grand_total > 0:
            ok_pct = round((grand_ok / grand_total) * 100.0, 1)
            insights.append({
                "tone": "ok" if ok_pct >= 90 else ("warn" if ok_pct >= 70 else "err"),
                "title": f"Stabilitas {ok_pct}%",
                "detail": f"{grand_ok} event normal vs {grand_bad} warn/error dari total {grand_total} event.",
            })
        peak_hr_val = max(hour_heat)
        if peak_hr_val > 0:
            peak_hr = hour_heat.index(peak_hr_val)
            share = round((peak_hr_val / max(1, grand_bad)) * 100.0)
            insights.append({
                "tone": "warn",
                "title": f"Jam Rawan {peak_hr:02d}:00",
                "detail": f"{peak_hr_val} warn/error ({share}% dari gangguan) terjadi di jam ini.",
            })
        if service_breakdown and (service_breakdown[0]["error"] + service_breakdown[0]["warn"]) > 0:
            top_s = service_breakdown[0]
            s_bad = top_s["error"] + top_s["warn"]
            insights.append({
                "tone": "err" if top_s["error"] > 0 else "warn",
                "title": f"Fokus: {top_s['service'].upper()}",
                "detail": f"{s_bad} gangguan tercatat (tingkat sukses {top_s['success_rate_pct']}%).",
            })
        peak_wd_val = max(weekday_issues)
        if peak_wd_val > 0:
            peak_wd = weekday_issues.index(peak_wd_val)
            insights.append({
                "tone": "info",
                "title": f"Hari Puncak: {day_labels[peak_wd]}",
                "detail": f"{peak_wd_val} warn/error dari {weekday_total[peak_wd]} event pada hari {day_labels[peak_wd]}.",
            })

        return {
            "range": range_key,
            "service": svc,
            "series": list(series_map.values()),
            "hour_heatmap": [{"hour": f"{h:02d}", "issues": hour_heat[h]} for h in range(24)],
            "weekday_pattern": [
                {"day": day_labels[d], "issues": weekday_issues[d], "total": weekday_total[d]}
                for d in range(7)
            ],
            "service_breakdown": service_breakdown,
            "insights": insights,
        }

    def list_templates(
        self,
        *,
        range_key: str = "7d",
        service: str = "all",
        status: str = "all",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        hours = _parse_range_hours(range_key)
        now = datetime.now()
        cutoff = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
        new_cutoff = (now - timedelta(hours=24)).isoformat(timespec="seconds")

        clauses = ["h.hour_bucket >= ?", "h.level IN ('error', 'warn', 'warning')"]
        params: list[Any] = [cutoff]
        svc = (service or "all").strip().lower()
        if svc != "all":
            clauses.append("t.service = ?")
            params.append(svc)
        st = (status or "all").strip().lower()
        if st in {"open", "resolved", "ignored"}:
            clauses.append("t.status = ?")
            params.append(st)
        params.append(max(1, min(200, int(limit))))

        sql = f"""
            SELECT
                t.template_id, t.service, t.pattern, t.sample_message,
                t.first_seen_at, t.last_seen_at, t.recommendation,
                t.status, t.note, t.updated_at,
                SUM(h.count) AS range_count
            FROM hourly_rollups h
            JOIN log_templates t ON t.template_id = h.template_id
            WHERE {' AND '.join(clauses)}
            GROUP BY t.template_id
            ORDER BY range_count DESC, t.last_seen_at DESC
            LIMIT ?
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "template_id": str(r["template_id"]),
                "service": str(r["service"]),
                "pattern": str(r["pattern"]),
                "sample_message": str(r["sample_message"]),
                "first_seen_at": str(r["first_seen_at"]),
                "last_seen_at": str(r["last_seen_at"]),
                "count": int(r["range_count"]),
                "is_new": str(r["first_seen_at"]) >= new_cutoff,
                "recommendation": str(r["recommendation"]),
                "status": str(r["status"]),
                "note": str(r["note"]),
            }
            for r in rows
        ]

    def list_stuck_entities(
        self,
        *,
        range_key: str = "24h",
        min_retries: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        hours = _parse_range_hours(range_key)
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        threshold = max(2, int(min_retries if min_retries is not None else self._config.stuck_retry_threshold))

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    entity_id,
                    service,
                    COUNT(*) AS retries,
                    MIN(ts) AS first_ts,
                    MAX(ts) AS last_ts,
                    (
                        SELECT message FROM log_events e2
                        WHERE e2.entity_id = e.entity_id AND e2.ts >= ?
                        ORDER BY e2.ts DESC LIMIT 1
                    ) AS last_message
                FROM log_events e
                WHERE ts >= ? AND entity_id != '' AND level IN ('error', 'warn', 'warning')
                GROUP BY entity_id, service
                HAVING COUNT(*) >= ?
                ORDER BY retries DESC, last_ts DESC
                LIMIT ?
                """,
                (cutoff, cutoff, threshold, max(1, min(200, int(limit)))),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            first_ts = str(r["first_ts"])
            last_ts = str(r["last_ts"])
            try:
                dur_min = max(
                    0,
                    int(round((datetime.fromisoformat(last_ts) - datetime.fromisoformat(first_ts)).total_seconds() / 60)),
                )
            except ValueError:
                dur_min = 0
            out.append(
                {
                    "entity_id": str(r["entity_id"]),
                    "service": str(r["service"]),
                    "retries": int(r["retries"]),
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "duration_minutes": dur_min,
                    "last_message": str(r["last_message"] or ""),
                }
            )
        return out

    def list_anomalies(self, *, range_key: str = "7d", limit: int = 50) -> list[dict[str, Any]]:
        hours = _parse_range_hours(range_key)
        cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, bucket, service, mode, score, expected_errors, actual_errors,
                       summary, status, note, created_at, updated_at
                FROM anomaly_events
                WHERE created_at >= ?
                ORDER BY bucket DESC, id DESC
                LIMIT ?
                """,
                (cutoff, max(1, min(200, int(limit)))),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_template_status(self, template_id: str, status: str, note: str = "") -> bool:
        if status not in {"open", "resolved", "ignored"}:
            raise ValueError("Status tidak valid.")
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE log_templates SET status = ?, note = ?, updated_at = ? WHERE template_id = ?",
                (status, note.strip()[:300], now_iso, template_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def update_anomaly_status(self, anomaly_id: int, status: str, note: str = "") -> bool:
        if status not in {"open", "resolved", "ignored"}:
            raise ValueError("Status tidak valid.")
        now_iso = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE anomaly_events SET status = ?, note = ?, updated_at = ? WHERE id = ?",
                (status, note.strip()[:300], now_iso, int(anomaly_id)),
            )
            self._conn.commit()
            return cur.rowcount > 0
