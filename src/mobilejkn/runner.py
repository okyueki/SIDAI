"""Headless background sync runner for Docker and FastAPI deployment."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import date, datetime
import logging
from pathlib import Path
import threading
from typing import Any

import aiohttp

from mobilejkn.bpjs.aplicares_client import AplicaresClient
from mobilejkn.bpjs.client import MobileJknClient
from mobilejkn.config import AppConfig, SyncConfig
from mobilejkn.db.connection import DatabaseManager
from mobilejkn.db.repositories import MobileJknRepository
from mobilejkn.satusehat.client import SatuSehatClient
from mobilejkn.satusehat.orthanc_client import OrthancClient
from mobilejkn.satusehat.repository import SatuSehatRepository
from mobilejkn.services.aplicares_sync import AplicaresSyncEngine, AplicaresSyncSummary
from mobilejkn.services.mwl_sync import MwlSyncEngine, MwlSyncSummary
from mobilejkn.services.satusehat_sync import SatuSehatSyncEngine, SatuSehatSyncSummary
from mobilejkn.services.wa_report_engine import WaReportEngine
from mobilejkn.services.wa_state import WaStateStore, resolve_wa_state_db_path
from mobilejkn.services.scheduler import (
    parse_reset_time,
    seconds_until_next_sync,
    should_trigger_daily_reset_catchup,
    should_trigger_sync,
)
from mobilejkn.services.sync_engine import MobileJknSyncEngine, SyncEvent, SyncSummary
from mobilejkn.services.uptime_prober import run_probe_cycle
from mobilejkn.services.uptime_state import UptimeStateStore, resolve_uptime_db_path
from mobilejkn.services.log_analytics import LogAnalyticsService
from mobilejkn.whatsapp import EvolutionClient, TelegramAlertClient
from mobilejkn.whatsapp.telegram_bot import run_telegram_bot_loop

logger = logging.getLogger("mobilejkn.runner")


def _serialize_event(seq: int, event: SyncEvent) -> dict[str, Any]:
    return {
        "seq": seq,
        "level": event.level.lower(),
        "message": event.message,
        "timestamp": event.timestamp.isoformat(timespec="seconds"),
        "category": event.category,
        "no_rawat": event.no_rawat,
        "kodebooking": event.kodebooking,
        "task_id": event.task_id,
    }


class SyncRunner:
    """Headless background thread orchestrating scheduled and manual Mobile JKN sync."""

    def __init__(
        self,
        config: AppConfig,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
        *,
        now_provider: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._now_provider = now_provider
        today = self._now_provider().date()
        self._config = config
        self._tanggal1 = tanggal1 or today
        self._tanggal2 = tanggal2 or today

        self._lock = threading.RLock()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._ss_lock = threading.RLock()
        self._ss_wake_event = threading.Event()
        self._ss_thread: threading.Thread | None = None
        self._dicom_lock = threading.RLock()
        self._dicom_wake_event = threading.Event()
        self._dicom_thread: threading.Thread | None = None
        self._wa_wake_event = threading.Event()
        self._wa_thread: threading.Thread | None = None
        self._uptime_thread: threading.Thread | None = None
        self._uptime_loop: asyncio.AbstractEventLoop | None = None
        self._uptime_stop_async: asyncio.Event | None = None

        self._is_syncing = False
        self._is_aplicares_syncing = False
        self._is_mwl_syncing = False
        self._is_satusehat_syncing = False
        self._is_dicom_syncing = False
        self._paused = False
        self._stop_requested = False
        self._manual_requested = False
        self._last_scheduled_tick: datetime | None = None
        self._last_aplicares_tick: datetime | None = None
        self._last_mwl_tick: datetime | None = None
        self._last_ss_fast_tick: datetime | None = None
        self._last_ss_batch_tick: datetime | None = None
        self._last_dicom_tick: datetime | None = None
        self._ss_manual_request: tuple[bool, date | None, date | None] | None = None
        self._ss_manual_pending = False
        self._ss_countdown_seconds = 0
        self._last_daily_reset_date: date | None = None

        self._status = "Nonaktif"
        self._countdown_seconds = 0
        self._db_connected: bool | None = None
        self._db_message = "Belum dicek"
        self._last_summary: SyncSummary | None = None
        self._last_cycle_at: datetime | None = None
        self._last_aplicares_summary: AplicaresSyncSummary | None = None
        self._last_aplicares_at: datetime | None = None
        self._last_mwl_summary: MwlSyncSummary | None = None
        self._last_mwl_at: datetime | None = None
        self._last_satusehat_summary: SatuSehatSyncSummary | None = None
        self._last_satusehat_at: datetime | None = None
        self._summary_cache: dict[str, tuple[Any, dict[str, Any] | None]] = {}
        self._sync_notes: dict[str, str] = {}
        self._logs: deque[dict[str, Any]] = deque(
            maxlen=max(1, int(config.ui.max_log_lines))
        )
        self._ss_logs: deque[dict[str, Any]] = deque(
            maxlen=max(1, int(config.ui.max_log_lines))
        )
        self._log_seq = 0
        self._state_seq = 0

        self._db = DatabaseManager(config.database)
        self._repo = MobileJknRepository(self._db)
        self._client = MobileJknClient(config.bpjs)
        self._engine = MobileJknSyncEngine(self._repo, self._client)
        self._aplicares_client: AplicaresClient | None = AplicaresClient(config.aplicares)
        self._aplicares_engine: AplicaresSyncEngine | None = AplicaresSyncEngine(
            self._repo,
            self._aplicares_client,
            kode_ppk=config.aplicares.kode_ppk,
            update_local_table=config.aplicares.update_local_table,
            availability_mode=config.aplicares.availability_mode,
        )
        self._mwl_engine: MwlSyncEngine | None = MwlSyncEngine(self._db, config.mwl)
        # Isolated DB manager + HTTP client so Satu Sehat never blocks MJKN ticks or locks.
        self._ss_db: DatabaseManager | None = DatabaseManager(config.database)
        self._ss_repo: SatuSehatRepository | None = SatuSehatRepository(self._ss_db)
        self._ss_client: SatuSehatClient | None = SatuSehatClient(config.satusehat)
        self._orthanc_client: OrthancClient | None = OrthancClient(config.orthanc)
        state_db_path = self._resolve_state_db_path(config)
        self._ss_engine: SatuSehatSyncEngine | None = SatuSehatSyncEngine(
            self._ss_repo,
            self._ss_client,
            organization_id=config.satusehat.organization_id,
            max_workers=config.satusehat.max_workers,
            sync_medication_master=config.satusehat.sync_medication_master,
            require_paid_for_encounter=config.satusehat.require_paid_for_encounter,
            state_db_path=state_db_path or None,
            allergy_mapping_path=config.satusehat.allergy_mapping_path.strip() or None,
            orthanc_client=self._orthanc_client,
        )
        # Isolated DB manager + Orthanc client so slow PACS forwarding never blocks Satu Sehat FHIR sync.
        self._dicom_db: DatabaseManager | None = DatabaseManager(config.database)
        self._dicom_repo: SatuSehatRepository | None = SatuSehatRepository(self._dicom_db)
        self._dicom_orthanc_client: OrthancClient | None = OrthancClient(config.orthanc)
        self._dicom_engine: SatuSehatSyncEngine | None = SatuSehatSyncEngine(
            self._dicom_repo,
            self._ss_client,
            organization_id=config.satusehat.organization_id,
            max_workers=1,
            state_db_path=state_db_path or None,
            orthanc_client=self._dicom_orthanc_client,
        )
        # Isolated DB manager, SQLite state, and Evolution/Telegram clients for WA daily report.
        self._wa_db: DatabaseManager | None = DatabaseManager(config.database)
        self._wa_state: WaStateStore = WaStateStore(
            resolve_wa_state_db_path(config.evolution.state_db_path)
        )
        self._wa_evolution: EvolutionClient = EvolutionClient(config.evolution)
        self._wa_alert: TelegramAlertClient = TelegramAlertClient(config.telegram)
        self._wa_engine: WaReportEngine | None = WaReportEngine(
            self._wa_db,
            self._wa_state,
            self._wa_evolution,
            self._wa_alert,
        )
        self._uptime_store: UptimeStateStore = UptimeStateStore(resolve_uptime_db_path(config))
        self._uptime_store.sync_system_targets(config)
        self._analytics: LogAnalyticsService = LogAnalyticsService(config.analytics)

    @staticmethod
    def _resolve_state_db_path(config: AppConfig) -> str:
        return config.satusehat.state_db_path.strip() or (
            "/app/data/satusehat_state.db" if Path("/app/data").is_dir() else ""
        )

    def _ensure_thread(
        self,
        attr: str,
        target: Callable[[], None],
        name: str,
        wake_event: threading.Event | None = None,
    ) -> None:
        current: threading.Thread | None = getattr(self, attr)
        if current is None or not current.is_alive():
            if wake_event is not None:
                wake_event.clear()
            thread = threading.Thread(target=target, name=name, daemon=True)
            setattr(self, attr, thread)
            thread.start()

    def _has_satusehat_credentials(self) -> bool:
        ss = self._config.satusehat
        return bool(ss.organization_id.strip() and ss.client_id.strip() and ss.client_secret.strip())

    def _has_orthanc_enabled(self) -> bool:
        oc = self._config.orthanc
        return bool(oc.enabled and oc.url.strip())

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    def apply_runtime_config(self, new_config: AppConfig) -> None:
        """Apply updated non-secret runtime configuration and start newly enabled workers."""
        old_to_close: list[Any] = []
        old_uptime_thread: threading.Thread | None = None
        should_start_uptime = False
        # Acquire only _lock so saving config returns immediately even while a long
        # Satu Sehat or DICOM cycle holds _ss_lock / _dicom_lock. Engine swaps are
        # already gated by _is_satusehat_syncing / _is_dicom_syncing under _lock.
        with self._lock:
            prev_bot_enabled = self._config.telegram.bot_enabled
            self._config = new_config
            new_maxlen = max(1, int(new_config.ui.max_log_lines))
            if self._logs.maxlen != new_maxlen:
                self._logs = deque(self._logs, maxlen=new_maxlen)
            if self._ss_logs.maxlen != new_maxlen:
                self._ss_logs = deque(self._ss_logs, maxlen=new_maxlen)

            in_main_cycle = self._is_syncing or self._is_aplicares_syncing or self._is_mwl_syncing
            if not in_main_cycle and self._db is not None and self._repo is not None:
                old_to_close.extend([self._client, self._aplicares_client])
                self._client = MobileJknClient(new_config.bpjs)
                self._engine = MobileJknSyncEngine(self._repo, self._client)
                self._aplicares_client = AplicaresClient(new_config.aplicares)
                self._aplicares_engine = AplicaresSyncEngine(
                    self._repo,
                    self._aplicares_client,
                    kode_ppk=new_config.aplicares.kode_ppk,
                    update_local_table=new_config.aplicares.update_local_table,
                    availability_mode=new_config.aplicares.availability_mode,
                )
                self._mwl_engine = MwlSyncEngine(self._db, new_config.mwl)

            if not self._is_satusehat_syncing and self._ss_repo is not None:
                old_to_close.extend([self._ss_client, self._orthanc_client, self._ss_engine])
                self._ss_client = SatuSehatClient(new_config.satusehat)
                self._orthanc_client = OrthancClient(new_config.orthanc)
                state_db_path = self._resolve_state_db_path(new_config)
                self._ss_engine = SatuSehatSyncEngine(
                    self._ss_repo,
                    self._ss_client,
                    organization_id=new_config.satusehat.organization_id,
                    max_workers=new_config.satusehat.max_workers,
                    sync_medication_master=new_config.satusehat.sync_medication_master,
                    require_paid_for_encounter=new_config.satusehat.require_paid_for_encounter,
                    state_db_path=state_db_path or None,
                    allergy_mapping_path=new_config.satusehat.allergy_mapping_path.strip() or None,
                    orthanc_client=self._orthanc_client,
                )

            if not self._is_dicom_syncing and self._dicom_repo is not None:
                old_to_close.extend([self._dicom_orthanc_client, self._dicom_engine])
                self._dicom_orthanc_client = OrthancClient(new_config.orthanc)
                state_db_path = self._resolve_state_db_path(new_config)
                self._dicom_engine = SatuSehatSyncEngine(
                    self._dicom_repo,
                    self._ss_client,
                    organization_id=new_config.satusehat.organization_id,
                    max_workers=1,
                    state_db_path=state_db_path or None,
                    orthanc_client=self._dicom_orthanc_client,
                )

            old_to_close.extend([self._wa_evolution, self._wa_alert])
            self._wa_evolution = EvolutionClient(new_config.evolution)
            self._wa_alert = TelegramAlertClient(new_config.telegram)
            if self._wa_db is not None:
                self._wa_engine = WaReportEngine(
                    self._wa_db,
                    self._wa_state,
                    self._wa_evolution,
                    self._wa_alert,
                )

            main_alive = self._thread is not None and self._thread.is_alive()
            if main_alive and new_config.satusehat.enabled and self._has_satusehat_credentials():
                self._ensure_thread("_ss_thread", self._run_satusehat_loop, "satusehat-sync-runner", self._ss_wake_event)

            if main_alive and self._has_orthanc_enabled():
                self._ensure_thread("_dicom_thread", self._run_dicom_loop, "dicom-router-runner", self._dicom_wake_event)

            if main_alive and new_config.evolution.enabled:
                self._ensure_thread("_wa_thread", self._run_wa_loop, "wa-report-runner", self._wa_wake_event)

            self._uptime_store.sync_system_targets(new_config)
            uptime_alive = self._uptime_thread is not None and self._uptime_thread.is_alive()
            if uptime_alive and (
                prev_bot_enabled != new_config.telegram.bot_enabled
                or not self._should_run_uptime_bot(new_config)
            ):
                if self._uptime_loop is not None and self._uptime_stop_async is not None:
                    with suppress(Exception):
                        self._uptime_loop.call_soon_threadsafe(self._uptime_stop_async.set)
                old_uptime_thread = self._uptime_thread
                self._uptime_thread = None

            if main_alive and self._should_run_uptime_bot(new_config):
                if self._uptime_thread is None or not self._uptime_thread.is_alive():
                    should_start_uptime = True

            self._bump_state_locked()

        if old_uptime_thread is not None:
            old_uptime_thread.join(timeout=2.0)

        if should_start_uptime:
            with self._lock:
                if self._uptime_thread is None or not self._uptime_thread.is_alive():
                    self._uptime_thread = threading.Thread(
                        target=self._run_uptime_bot_loop,
                        name="uptime-bot-runner",
                        daemon=True,
                    )
                    self._uptime_thread.start()

        for old_obj in old_to_close:
            if old_obj is not None:
                with suppress(Exception):
                    old_obj.close()

        self._wake_event.set()
        self._ss_wake_event.set()
        self._wa_wake_event.set()

    @property
    def state_seq(self) -> int:
        with self._lock:
            return self._state_seq

    def _bump_state_locked(self) -> None:
        self._state_seq += 1

    def record_sync_event(self, event: SyncEvent) -> None:
        """Append a SyncEvent to the in-memory log buffer, stdout logger, and sync notes."""
        lvl = event.level.strip().lower()
        log_fn = {
            "error": logger.error,
            "warning": logger.warning,
            "warn": logger.warning,
        }.get(lvl, logger.info)
        log_fn("[%s] %s", event.category, event.message)

        cat = (event.category or "").strip().lower()
        keys = [k.strip() for k in (event.no_rawat, event.kodebooking) if k and k.strip()]
        with self._lock:
            self._log_seq += 1
            entry = _serialize_event(self._log_seq, event)
            if cat == "satusehat":
                self._ss_logs.append(entry)
            else:
                self._logs.append(entry)

            if keys and cat not in {"satusehat", "mwl", "aplicares", "orthanc"}:
                if lvl == "success":
                    for key in keys:
                        self._sync_notes.pop(key, None)
                elif lvl in {"warning", "warn", "error"}:
                    note = f"[{event.timestamp:%H:%M:%S}] {event.message}"
                    for key in keys:
                        self._sync_notes[key] = note

            self._bump_state_locked()
        self._analytics.enqueue(
            timestamp=event.timestamp,
            service=cat or "worker",
            level=lvl,
            message=event.message,
            task_id=event.task_id,
            entity_id=(event.kodebooking or event.no_rawat),
        )

    def clear_logs(self) -> None:
        """Clear stored in-memory log lines."""
        with self._lock:
            self._logs.clear()
            self._ss_logs.clear()
            self._bump_state_locked()

    def check_db_connection(self) -> tuple[bool, str]:
        """Verify database connectivity using the active DatabaseManager."""
        with self._lock:
            db = self._db
        if db is None:
            result = (False, "DatabaseManager belum diinisialisasi")
        else:
            try:
                result = db.test_connection()
            except Exception as exc:
                result = (False, str(exc))

        with self._lock:
            self._db_connected = result[0]
            self._db_message = result[1]
            self._bump_state_locked()
        return result

    def run_single_cycle(self) -> SyncSummary | None:
        """Execute one sync cycle if not already running; skip duplicate triggers."""
        skip_event: SyncEvent | None = None
        with self._lock:
            if self._is_syncing:
                skip_event = SyncEvent(
                    level="warning",
                    message="Sinkronisasi masih berjalan, trigger dilewati.",
                    timestamp=self._now_provider(),
                    category="worker",
                )
            else:
                self._is_syncing = True
                self._status = "Sedang Sinkron"
                engine = self._engine
                tanggal1 = self._tanggal1
                tanggal2 = self._tanggal2
                db_cfg = self._config.database
                cycle_now = self._now_provider()
                self._bump_state_locked()

        if skip_event is not None:
            self.record_sync_event(skip_event)
            return None

        try:
            if engine is None:
                raise RuntimeError("Sync engine belum siap")
            summary = engine.run_cycle(
                tanggal1,
                tanggal2,
                now=cycle_now,
                on_event=self.record_sync_event,
            )
            notes = engine.get_last_notes()
            with self._lock:
                self._last_summary = summary
                self._last_cycle_at = self._now_provider()
                self._sync_notes = {
                    str(k).strip(): str(v) for k, v in notes.items() if str(k).strip()
                }
                self._db_connected = True
                self._db_message = f"Terhubung ke {db_cfg.host}:{db_cfg.port}/{db_cfg.database}"
                self._bump_state_locked()
            return summary
        except Exception as exc:
            with self._lock:
                self._db_connected = False
                self._db_message = str(exc)
                self._bump_state_locked()
            self.record_sync_event(
                SyncEvent(
                    level="error",
                    message=f"Gagal menjalankan siklus sync: {exc}",
                    timestamp=self._now_provider(),
                    category="worker",
                )
            )
            return None
        finally:
            with self._lock:
                self._is_syncing = False
                self._status = "Dijeda" if self._paused else "Aktif"
                self._bump_state_locked()

    def run_aplicares_cycle(self) -> AplicaresSyncSummary | None:
        """Execute one Aplicares bed availability sync cycle if not already running."""
        with self._lock:
            if self._is_aplicares_syncing:
                skip_event = SyncEvent(
                    level="warning",
                    message="Sinkronisasi Aplicares masih berjalan, trigger dilewati.",
                    timestamp=self._now_provider(),
                    category="aplicares",
                )
            else:
                self._is_aplicares_syncing = True
                engine = self._aplicares_engine
                self._bump_state_locked()
                skip_event = None

        if skip_event is not None:
            self.record_sync_event(skip_event)
            return None

        try:
            if engine is None:
                raise RuntimeError("Aplicares engine belum siap")
            summary = engine.run_sync(on_event=self.record_sync_event)
            with self._lock:
                self._last_aplicares_summary = summary
                self._last_aplicares_at = self._now_provider()
                self._bump_state_locked()
            return summary
        except Exception as exc:
            self.record_sync_event(
                SyncEvent(
                    level="error",
                    message=f"Gagal menjalankan siklus Aplicares: {exc}",
                    timestamp=self._now_provider(),
                    category="aplicares",
                )
            )
            return None
        finally:
            with self._lock:
                self._is_aplicares_syncing = False
                self._bump_state_locked()

    def run_mwl_cycle(self, *, force: bool = False) -> MwlSyncSummary | None:
        """Execute one Modality Worklist (.wl) generation cycle if not already running."""
        with self._lock:
            if self._is_mwl_syncing:
                return None
            self._is_mwl_syncing = True
            engine = self._mwl_engine
        try:
            if engine is None:
                raise RuntimeError("MWL engine belum siap")
            summary = engine.run_cycle(force=force, on_event=self.record_sync_event)
            with self._lock:
                self._last_mwl_summary = summary
                self._last_mwl_at = self._now_provider()
                self._bump_state_locked()
            return summary
        except Exception as exc:
            self.record_sync_event(
                SyncEvent(
                    level="error",
                    message=f"Gagal menjalankan siklus MWL: {exc}",
                    timestamp=self._now_provider(),
                    category="mwl",
                )
            )
            return None
        finally:
            with self._lock:
                self._is_mwl_syncing = False

    def inspect_mwl_status(self) -> MwlSyncSummary:
        """Inspect current radiology orders vs .wl files without writing to disk."""
        with self._lock:
            engine = self._mwl_engine
        if engine is None:
            raise RuntimeError("MWL engine belum siap")
        return engine.inspect_status()

    def inspect_orthanc_crosscheck(
        self,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
    ) -> dict[str, Any]:
        """Compare Khanza radiology orders vs Orthanc studies for crosscheck UI."""
        with self._lock:
            engine = self._ss_engine
            t1 = tanggal1 or self._tanggal1
            t2 = tanggal2 or self._tanggal2
        if engine is None:
            raise RuntimeError("Orthanc / Satu Sehat engine belum siap")
        return engine.inspect_orthanc_crosscheck(t1, t2)

    def run_orthanc_crosscheck_sync(
        self,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
        *,
        auto_update_acsn: bool = False,
    ) -> dict[str, Any]:
        """Run safe 1-to-1 ACSN updates (if requested) and forward studies to DICOM Router."""
        with self._lock:
            engine = self._ss_engine
            t1 = tanggal1 or self._tanggal1
            t2 = tanggal2 or self._tanggal2
        if engine is None:
            raise RuntimeError("Orthanc / Satu Sehat engine belum siap")
        return engine.run_orthanc_crosscheck_sync(
            t1,
            t2,
            auto_update_acsn=auto_update_acsn,
            on_event=self.record_sync_event,
        )

    def run_orthanc_study_action(
        self,
        *,
        study_id: str,
        target_acsn: str,
        study_uid: str = "",
        no_rawat: str = "",
        update_acsn: bool = True,
        send_dicom: bool = True,
    ) -> dict[str, Any]:
        """Perform a single-study manual Update ACSN and/or DICOM Router forward."""
        with self._lock:
            engine = self._ss_engine
        if engine is None:
            raise RuntimeError("Orthanc / Satu Sehat engine belum siap")
        return engine.run_orthanc_study_action(
            study_id=study_id,
            target_acsn=target_acsn,
            study_uid=study_uid,
            no_rawat=no_rawat,
            update_acsn=update_acsn,
            send_dicom=send_dicom,
            on_event=self.record_sync_event,
        )

    def run_satusehat_cycle(
        self,
        *,
        fast_only: bool = False,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
        no_rawat: str | None = None,
    ) -> SatuSehatSyncSummary | None:
        """Execute one isolated Satu Sehat FHIR sync cycle if not already running."""
        with self._ss_lock:
            with self._lock:
                if self._is_satusehat_syncing:
                    skip_event = SyncEvent(
                        level="warning",
                        message="Sinkronisasi Satu Sehat masih berjalan, trigger dilewati.",
                        timestamp=self._now_provider(),
                        category="satusehat",
                    )
                    engine = None
                else:
                    self._is_satusehat_syncing = True
                    engine = self._ss_engine
                    t1 = tanggal1 or self._tanggal1
                    t2 = tanggal2 or self._tanggal2
                    self._bump_state_locked()
                    skip_event = None

            if skip_event is not None:
                self.record_sync_event(skip_event)
                return None

            try:
                if engine is None:
                    raise RuntimeError("Satu Sehat engine belum siap")
                summary = engine.run_cycle(
                    t1,
                    t2,
                    fast_only=fast_only,
                    no_rawat=no_rawat,
                    include_dicom_router=bool(no_rawat),
                    on_event=self.record_sync_event,
                )
                with self._lock:
                    self._last_satusehat_summary = summary
                    self._last_satusehat_at = self._now_provider()
                    self._bump_state_locked()
                return summary
            except Exception as exc:
                self.record_sync_event(
                    SyncEvent(
                        level="error",
                        message=f"Gagal menjalankan siklus Satu Sehat: {exc}",
                        timestamp=self._now_provider(),
                        category="satusehat",
                    )
                )
                return None
            finally:
                with self._lock:
                    self._is_satusehat_syncing = False
                    self._ss_manual_pending = False
                    self._bump_state_locked()

    def trigger_manual_satusehat_sync(
        self,
        *,
        fast_only: bool = False,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
    ) -> bool:
        """Queue an asynchronous Satu Sehat sync without blocking the HTTP request thread."""
        with self._lock:
            if (
                self._is_satusehat_syncing
                or self._ss_manual_pending
                or self._ss_manual_request is not None
            ):
                skip_event = SyncEvent(
                    level="warning",
                    message="Sinkronisasi Satu Sehat masih berjalan, trigger dilewati.",
                    timestamp=self._now_provider(),
                    category="satusehat",
                )
            else:
                ss_alive = self._ss_thread is not None and self._ss_thread.is_alive()
                if ss_alive:
                    self._ss_manual_request = (fast_only, tanggal1, tanggal2)
                    self._ss_wake_event.set()
                    return True
                self._ss_manual_pending = True
                skip_event = None

        if skip_event is not None:
            self.record_sync_event(skip_event)
            return False

        t = threading.Thread(
            target=self.run_satusehat_cycle,
            kwargs={"fast_only": fast_only, "tanggal1": tanggal1, "tanggal2": tanggal2},
            name="satusehat-manual-once",
            daemon=True,
        )
        t.start()
        return True

    def trigger_manual_sync(self) -> bool:
        """Request an immediate sync cycle unless already syncing. Returns True if queued."""
        with self._lock:
            if self._is_syncing:
                skip_event = SyncEvent(
                    level="warning",
                    message="Sinkronisasi masih berjalan, trigger dilewati.",
                    timestamp=self._now_provider(),
                    category="worker",
                )
            else:
                self._manual_requested = True
                self._wake_event.set()
                return True
        self.record_sync_event(skip_event)
        return False

    def set_paused(self, paused: bool) -> None:
        """Pause or resume automatic scheduled sync triggers."""
        with self._lock:
            self._paused = bool(paused)
            if not self._is_syncing:
                self._status = "Dijeda" if self._paused else "Aktif"
            self._bump_state_locked()

    def update_date_range(self, tanggal1: date, tanggal2: date) -> None:
        """Update the active sync date range safely."""
        with self._lock:
            self._tanggal1 = tanggal1
            self._tanggal2 = tanggal2
            self._bump_state_locked()

    def current_date_range(self) -> tuple[date, date]:
        with self._lock:
            return (self._tanggal1, self._tanggal2)

    def get_satusehat_traces(
        self,
        *,
        errors_only: bool = False,
        no_rawat: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return recent or failed Satu Sehat FHIR Request/Response JSON traces."""
        with self._lock:
            engine = self._ss_engine
        if engine is None:
            return []
        return engine.get_traces(
            errors_only=errors_only, no_rawat=no_rawat, limit=limit
        )

    def get_satusehat_finished_encounters(self) -> set[str]:
        """Return encounter visit keys confirmed finished via PUT."""
        with self._lock:
            engine = self._ss_engine
        if engine is None:
            return set()
        fn = getattr(engine, "get_finished_encounters", None)
        return fn() if callable(fn) else set()

    def get_sync_notes(self) -> dict[str, str]:
        with self._lock:
            return dict(self._sync_notes)

    def start(self) -> None:
        """Start background scheduler threads (MJKN/Aplicares + isolated Satu Sehat if enabled)."""
        with self._lock:
            self._stop_requested = False
            self._ensure_thread("_thread", self._run_loop, "mobilejkn-sync-runner", self._wake_event)

            if self._config.satusehat.enabled and self._has_satusehat_credentials():
                self._ensure_thread("_ss_thread", self._run_satusehat_loop, "satusehat-sync-runner", self._ss_wake_event)

            if self._has_orthanc_enabled():
                self._ensure_thread("_dicom_thread", self._run_dicom_loop, "dicom-router-runner", self._dicom_wake_event)

            if self._config.evolution.enabled:
                self._ensure_thread("_wa_thread", self._run_wa_loop, "wa-report-runner", self._wa_wake_event)

            if self._should_run_uptime_bot(self._config):
                self._ensure_thread("_uptime_thread", self._run_uptime_bot_loop, "uptime-bot-runner")
            self._analytics.start()

    def stop(self, timeout_seconds: float = 10.0) -> bool:
        """Request graceful stop and wait up to ``timeout_seconds`` for threads to exit."""
        with self._lock:
            self._stop_requested = True
            thread = self._thread
            ss_thread = self._ss_thread
            dicom_thread = self._dicom_thread
            wa_thread = self._wa_thread
            uptime_thread = self._uptime_thread
            uptime_loop = self._uptime_loop
            uptime_stop_async = self._uptime_stop_async
            self._bump_state_locked()
        self._wake_event.set()
        self._ss_wake_event.set()
        self._dicom_wake_event.set()
        self._wa_wake_event.set()
        if uptime_loop is not None and uptime_stop_async is not None:
            with suppress(Exception):
                uptime_loop.call_soon_threadsafe(uptime_stop_async.set)

        alive = False
        for th in (thread, ss_thread, dicom_thread, wa_thread, uptime_thread):
            if th is not None and th.is_alive():
                th.join(timeout=max(0.0, timeout_seconds))
                if th.is_alive():
                    alive = True

        if not alive:
            self.close_resources()
            with self._lock:
                self._status = "Nonaktif"
                self._thread = None
                self._ss_thread = None
                self._dicom_thread = None
                self._wa_thread = None
                self._uptime_thread = None
                self._bump_state_locked()
        return not alive

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def is_stop_requested(self) -> bool:
        with self._lock:
            return self._stop_requested

    def close_resources(self) -> None:
        """Close active DB/HTTP resources held by this runner."""
        with self._lock:
            db = self._db
            client = self._client
            aplicares_client = self._aplicares_client
            ss_db = self._ss_db
            ss_client = self._ss_client
            orthanc_client = self._orthanc_client
            ss_engine = self._ss_engine
            dicom_db = self._dicom_db
            dicom_orthanc_client = self._dicom_orthanc_client
            dicom_engine = self._dicom_engine
            wa_db = self._wa_db
            wa_evolution = self._wa_evolution
            wa_alert = self._wa_alert
            self._db = None
            self._client = None
            self._aplicares_client = None
            self._repo = None
            self._engine = None
            self._aplicares_engine = None
            self._mwl_engine = None
            self._ss_db = None
            self._ss_repo = None
            self._ss_client = None
            self._orthanc_client = None
            self._ss_engine = None
            self._dicom_db = None
            self._dicom_repo = None
            self._dicom_orthanc_client = None
            self._dicom_engine = None
            self._wa_db = None
            self._wa_engine = None
        for obj in (
            db,
            client,
            aplicares_client,
            ss_db,
            ss_client,
            orthanc_client,
            ss_engine,
            dicom_db,
            dicom_orthanc_client,
            dicom_engine,
            wa_db,
            wa_evolution,
            wa_alert,
            self._wa_state,
            self._uptime_store,
            self._analytics,
        ):
            if obj is not None:
                with suppress(Exception):
                    obj.close()

    def _cached_summary_dict(
        self,
        key: str,
        summary: Any,
        *,
        exclude: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | None:
        if summary is None:
            self._summary_cache.pop(key, None)
            return None
        cached = self._summary_cache.get(key)
        if cached is not None and cached[0] is summary:
            return cached[1]
        if exclude:
            serialized = {
                k: v for k, v in summary.__dict__.items() if k not in exclude
            }
            serialized = {
                k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                for k, v in serialized.items()
            }
        else:
            serialized = asdict(summary)
        self._summary_cache[key] = (summary, serialized)
        return serialized

    def get_snapshot(self) -> dict[str, Any]:
        """Return a thread-safe status snapshot for REST and SSE responses."""
        with self._lock:
            summary_dict = self._cached_summary_dict("main", self._last_summary)
            aplicares_dict = self._cached_summary_dict("aplicares", self._last_aplicares_summary)
            satusehat_dict = self._cached_summary_dict(
                "satusehat", self._last_satusehat_summary, exclude=frozenset({"traces"})
            )
            return {
                "status": self._status,
                "paused": self._paused,
                "is_syncing": self._is_syncing,
                "is_aplicares_syncing": self._is_aplicares_syncing,
                "is_mwl_syncing": self._is_mwl_syncing,
                "is_satusehat_syncing": self._is_satusehat_syncing,
                "aplicares_enabled": self._config.aplicares.enabled,
                "mwl_enabled": self._config.mwl.enabled,
                "satusehat_enabled": self._config.satusehat.enabled,
                "satusehat_active": (
                    self._config.satusehat.enabled and self._has_satusehat_credentials()
                ),
                "satusehat_countdown_seconds": self._ss_countdown_seconds,
                "countdown_seconds": self._countdown_seconds,
                "tanggal1": self._tanggal1.isoformat(),
                "tanggal2": self._tanggal2.isoformat(),
                "db_connected": self._db_connected,
                "db_message": self._db_message,
                "environment": "DEV" if "dev" in self._config.bpjs.base_url.lower() else "PROD",
                "last_cycle_at": (
                    self._last_cycle_at.isoformat(timespec="seconds")
                    if self._last_cycle_at is not None
                    else None
                ),
                "last_summary": summary_dict,
                "last_aplicares_at": (
                    self._last_aplicares_at.isoformat(timespec="seconds")
                    if self._last_aplicares_at is not None
                    else None
                ),
                "last_aplicares_summary": aplicares_dict,
                "last_satusehat_at": (
                    self._last_satusehat_at.isoformat(timespec="seconds")
                    if self._last_satusehat_at is not None
                    else None
                ),
                "last_satusehat_summary": satusehat_dict,
                "state_seq": self._state_seq,
                "log_seq": self._log_seq,
                "log_count": len(self._logs) + len(self._ss_logs),
                "version": "0.2.0",
                "worker_running": bool(self._thread is not None and self._thread.is_alive()),
                "aplicares_running": bool(
                    self._thread is not None
                    and self._thread.is_alive()
                    and self._config.aplicares.enabled
                ),
                "satusehat_running": bool(
                    self._ss_thread is not None and self._ss_thread.is_alive()
                ),
                "orthanc_running": self._config.orthanc.enabled,
                "mwl_running": self._config.mwl.enabled,
                "wa_running": bool(self._wa_thread is not None and self._wa_thread.is_alive()),
                "uptime_running": bool(
                    self._uptime_thread is not None and self._uptime_thread.is_alive()
                ),
                "uptime_enabled": self._config.uptime.enabled,
                "telegram_bot_enabled": self._config.telegram.bot_enabled,
            }

    def get_logs(self, *, after_seq: int = 0) -> list[dict[str, Any]]:
        """Return buffered log entries with ``seq > after_seq``."""
        with self._lock:
            if after_seq <= 0:
                return sorted((*self._logs, *self._ss_logs), key=lambda item: item["seq"])
            tail: list[dict[str, Any]] = []
            for buf in (self._logs, self._ss_logs):
                for item in reversed(buf):
                    if item["seq"] <= after_seq:
                        break
                    tail.append(item)
            if len(tail) > 1:
                tail.sort(key=lambda item: item["seq"])
            return tail

    def _wait_next_tick(self, wake_event: threading.Event, now: datetime) -> bool:
        """Sleep until next whole second or wakeup; return True when stop is requested."""
        wait_seconds = max(0.05, 1.0 - (now.microsecond / 1_000_000.0))
        wake_event.wait(timeout=wait_seconds)
        with self._lock:
            wake_event.clear()
            return self._stop_requested

    def _run_loop(self) -> None:
        with self._lock:
            self._stop_requested = False
            paused = self._paused
            start_sync_cfg = self._config.sync
            self._status = "Dijeda" if paused else "Aktif"
            self._bump_state_locked()

        start_now = self._now_provider()
        start_target = parse_reset_time(start_sync_cfg.daily_reset_time)
        if (
            self._last_daily_reset_date is None
            and start_target is not None
            and (start_now.hour, start_now.minute, start_now.second)
            > (start_target.hour, start_target.minute, start_target.second)
        ):
            self._last_daily_reset_date = start_now.date()

        self.check_db_connection()

        try:
            while True:
                with self._lock:
                    if self._stop_requested:
                        break
                    manual = self._manual_requested
                    self._manual_requested = False
                    paused = self._paused
                    sync_cfg = self._config.sync
                    aplicares_cfg = self._config.aplicares
                    mwl_cfg = self._config.mwl

                now = self._now_provider()
                next_sec = seconds_until_next_sync(now, sync_cfg)
                with self._lock:
                    if self._countdown_seconds != next_sec:
                        self._countdown_seconds = next_sec
                        self._bump_state_locked()

                if should_trigger_daily_reset_catchup(
                    now, sync_cfg, self._last_daily_reset_date
                ):
                    today = now.date()
                    self._last_daily_reset_date = today
                    with self._lock:
                        self._tanggal1 = today
                        self._tanggal2 = today
                        self._bump_state_locked()
                    self.record_sync_event(
                        SyncEvent(
                            level="info",
                            message=f"Reset harian tanggal sync ke {today.isoformat()}",
                            timestamp=now,
                            category="worker",
                        )
                    )

                if manual:
                    self.run_single_cycle()
                elif not paused and should_trigger_sync(now, sync_cfg):
                    tick_sec = now.replace(microsecond=0)
                    if self._last_scheduled_tick != tick_sec:
                        self._last_scheduled_tick = tick_sec
                        self.run_single_cycle()

                if aplicares_cfg.enabled and not paused:
                    ap_sync_cfg = SyncConfig(
                        interval_minutes=aplicares_cfg.sync_interval_minutes,
                        trigger_second=sync_cfg.trigger_second,
                        daily_reset_time=sync_cfg.daily_reset_time,
                    )
                    if should_trigger_sync(now, ap_sync_cfg):
                        ap_tick = now.replace(microsecond=0)
                        if self._last_aplicares_tick != ap_tick:
                            self._last_aplicares_tick = ap_tick
                            self.run_aplicares_cycle()

                if mwl_cfg.enabled and not paused:
                    mwl_sync_cfg = SyncConfig(
                        interval_minutes=mwl_cfg.interval_minutes,
                        trigger_second=sync_cfg.trigger_second,
                        daily_reset_time=sync_cfg.daily_reset_time,
                    )
                    if should_trigger_sync(now, mwl_sync_cfg):
                        mwl_tick = now.replace(microsecond=0)
                        if self._last_mwl_tick != mwl_tick:
                            self._last_mwl_tick = mwl_tick
                            self.run_mwl_cycle()

                if self._wait_next_tick(self._wake_event, now):
                    break
        finally:
            self.close_resources()
            with self._lock:
                self._status = "Nonaktif"
                self._bump_state_locked()

    def _run_satusehat_loop(self) -> None:
        startup_pending = bool(
            self._config.satusehat.enabled
            and self._config.satusehat.run_on_startup
            and self._has_satusehat_credentials()
        )
        while True:
            with self._lock:
                if self._stop_requested:
                    break
                paused = self._paused
                sync_cfg = self._config.sync
                ss_cfg = self._config.satusehat
                manual_req = self._ss_manual_request
                self._ss_manual_request = None

            now = self._now_provider()
            batch_cfg = SyncConfig(
                interval_minutes=ss_cfg.batch_interval_minutes,
                trigger_second=sync_cfg.trigger_second,
                daily_reset_time=sync_cfg.daily_reset_time,
            )
            fast_cfg = SyncConfig(
                interval_minutes=ss_cfg.fast_interval_minutes,
                trigger_second=sync_cfg.trigger_second,
                daily_reset_time=sync_cfg.daily_reset_time,
            )
            next_ss_sec = seconds_until_next_sync(now, batch_cfg)
            with self._lock:
                if self._ss_countdown_seconds != next_ss_sec:
                    self._ss_countdown_seconds = next_ss_sec
                    self._bump_state_locked()

            tick_sec = now.replace(microsecond=0)
            if manual_req is not None:
                m_fast, m_t1, m_t2 = manual_req
                self.run_satusehat_cycle(fast_only=m_fast, tanggal1=m_t1, tanggal2=m_t2)
            elif startup_pending and not paused:
                startup_pending = False
                self._last_ss_batch_tick = tick_sec
                self.run_satusehat_cycle(fast_only=False)
            elif ss_cfg.enabled and not paused and self._has_satusehat_credentials():
                if should_trigger_sync(now, batch_cfg) and self._last_ss_batch_tick != tick_sec:
                    self._last_ss_batch_tick = tick_sec
                    self.run_satusehat_cycle(fast_only=False)
                elif should_trigger_sync(now, fast_cfg) and self._last_ss_fast_tick != tick_sec:
                    self._last_ss_fast_tick = tick_sec
                    self.run_satusehat_cycle(fast_only=True)

            if self._wait_next_tick(self._ss_wake_event, now):
                break

    def run_dicom_router_cycle(
        self,
        *,
        tanggal1: date | None = None,
        tanggal2: date | None = None,
    ) -> SatuSehatSyncSummary | None:
        """Execute one isolated Orthanc -> DICOM Router cycle if not already running."""
        with self._dicom_lock:
            with self._lock:
                if self._is_dicom_syncing:
                    return None
                self._is_dicom_syncing = True
                engine = self._dicom_engine
                t1 = tanggal1 or self._tanggal1
                t2 = tanggal2 or self._tanggal2
            try:
                if engine is None:
                    return None
                return engine.run_dicom_router_cycle(
                    t1,
                    t2,
                    on_event=self.record_sync_event,
                )
            except Exception as exc:
                self.record_sync_event(
                    SyncEvent(
                        level="error",
                        message=f"Gagal menjalankan siklus DICOM Router: {exc}",
                        timestamp=self._now_provider(),
                        category="orthanc",
                    )
                )
                return None
            finally:
                with self._lock:
                    self._is_dicom_syncing = False

    def _run_dicom_loop(self) -> None:
        while True:
            with self._lock:
                if self._stop_requested or not self._has_orthanc_enabled():
                    break
                paused = self._paused
                sync_cfg = self._config.sync
                ss_cfg = self._config.satusehat

            now = self._now_provider()
            dicom_cfg = SyncConfig(
                interval_minutes=max(1, int(ss_cfg.fast_interval_minutes)),
                trigger_second=sync_cfg.trigger_second,
                daily_reset_time=sync_cfg.daily_reset_time,
            )
            tick_sec = now.replace(microsecond=0)
            if not paused and should_trigger_sync(now, dicom_cfg) and self._last_dicom_tick != tick_sec:
                self._last_dicom_tick = tick_sec
                self.run_dicom_router_cycle()

            if self._wait_next_tick(self._dicom_wake_event, now):
                break

    @property
    def wa_state(self) -> WaStateStore:
        with self._lock:
            return self._wa_state

    @property
    def wa_evolution(self) -> EvolutionClient:
        with self._lock:
            return self._wa_evolution

    @property
    def wa_alert(self) -> TelegramAlertClient:
        with self._lock:
            return self._wa_alert

    @property
    def wa_engine(self) -> WaReportEngine | None:
        with self._lock:
            return self._wa_engine

    def wake_wa_worker(self) -> None:
        self._wa_wake_event.set()

    def _run_wa_loop(self) -> None:
        while True:
            with self._lock:
                if self._stop_requested or not self._config.evolution.enabled:
                    break
                paused = self._paused
                engine = self._wa_engine

            now = self._now_provider()
            if not paused and engine is not None:
                try:
                    res = engine.run_scheduled_tick(now)
                    action = res.get("action")
                    if action == "sent":
                        self.record_sync_event(
                            SyncEvent(
                                level="success",
                                message=f"Laporan WA harian {res.get('report_date')} terkirim ke grup.",
                                timestamp=now,
                                category="wareport",
                            )
                        )
                    elif action in {"failed", "missed", "blocked_preflight", "blocked_data"}:
                        self.record_sync_event(
                            SyncEvent(
                                level="warning",
                                message=f"Laporan WA ({action}): {res.get('reason', '-')}",
                                timestamp=now,
                                category="wareport",
                            )
                        )
                except Exception as exc:
                    self.record_sync_event(
                        SyncEvent(
                            level="error",
                            message=f"Worker Laporan WA error: {exc}",
                            timestamp=now,
                            category="wareport",
                        )
                    )

            self._wa_wake_event.wait(timeout=15.0)
            self._wa_wake_event.clear()

    @staticmethod
    def _should_run_uptime_bot(cfg: AppConfig) -> bool:
        return bool(cfg.uptime.enabled or (cfg.telegram.bot_enabled and cfg.telegram.bot_token.strip()))

    @property
    def uptime_store(self) -> UptimeStateStore:
        return self._uptime_store

    @property
    def analytics(self) -> LogAnalyticsService:
        return self._analytics

    @property
    def db(self) -> DatabaseManager | None:
        with self._lock:
            return self._wa_db or self._db

    def _record_uptime_event(self, level: str, message: str) -> None:
        self.record_sync_event(
            SyncEvent(
                level=level.lower(),
                message=message,
                timestamp=self._now_provider(),
                category="uptime",
            )
        )

    def _handle_uptime_transition(self, transition: dict[str, Any]) -> None:
        event = transition.get("event")
        name = transition.get("target_name", transition.get("target_id", "-"))
        if event == "DOWN":
            err = transition.get("error", "Unreachable")
            self._record_uptime_event("error", f"Uptime DOWN: {name} ({err})")
            if self.config.telegram.enabled and self.config.telegram.bot_token.strip() and self.config.telegram.chat_id.strip():
                with suppress(Exception):
                    self.wa_alert.send_alert(
                        f"🔴 SERVICE DOWN: {name}",
                        f"Target gagal dijangkau ({transition.get('failures', 1)}x).\nError: {err}",
                    )
        elif event == "RECOVERED":
            dur = transition.get("duration_seconds", 0)
            self._record_uptime_event("success", f"Uptime RECOVERED: {name} (downtime {dur}s)")
            if self.config.telegram.enabled and self.config.telegram.bot_token.strip() and self.config.telegram.chat_id.strip():
                with suppress(Exception):
                    self.wa_alert.send_alert(
                        f"🟢 SERVICE RECOVERED: {name}",
                        f"Layanan kembali normal setelah downtime {dur} detik.",
                    )

    async def run_uptime_check_now(self) -> dict[str, Any]:
        """Execute an immediate probe cycle across all enabled uptime targets."""
        transitions = await run_probe_cycle(
            self._uptime_store,
            on_transition=self._handle_uptime_transition,
        )
        return {
            "transitions": transitions,
            "snapshot": self._uptime_store.get_status_snapshot(),
        }

    def _run_uptime_bot_loop(self) -> None:
        async def _main() -> None:
            stop_async = asyncio.Event()
            with self._lock:
                self._uptime_loop = asyncio.get_running_loop()
                self._uptime_stop_async = stop_async

            async def _probe_loop() -> None:
                last_prune = 0.0
                connector = aiohttp.TCPConnector(limit=10)
                async with aiohttp.ClientSession(connector=connector) as session:
                    while not stop_async.is_set():
                        cfg = self.config
                        if cfg.uptime.enabled and not self._paused:
                            try:
                                await run_probe_cycle(
                                    self._uptime_store,
                                    session=session,
                                    on_transition=self._handle_uptime_transition,
                                    due_only=True,
                                )
                            except Exception as exc:
                                self._record_uptime_event("error", f"Uptime prober error: {exc}")
                            now_m = asyncio.get_running_loop().time()
                            if now_m - last_prune >= 3600.0:
                                last_prune = now_m
                                with suppress(Exception):
                                    self._uptime_store.prune_old_incidents(cfg.uptime.retention_days)
                        try:
                            await asyncio.wait_for(stop_async.wait(), timeout=10.0)
                            break
                        except asyncio.TimeoutError:
                            continue

            tasks: list[asyncio.Task[Any]] = [asyncio.create_task(_probe_loop())]
            cfg = self.config
            if cfg.telegram.bot_enabled and cfg.telegram.bot_token.strip():
                tasks.append(asyncio.create_task(run_telegram_bot_loop(self, stop_async)))

            try:
                await stop_async.wait()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                with self._lock:
                    self._uptime_loop = None
                    self._uptime_stop_async = None

        try:
            asyncio.run(_main())
        except Exception as exc:
            self._record_uptime_event("error", f"Uptime/Bot worker exited: {exc}")
