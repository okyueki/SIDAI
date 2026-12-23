"""FastAPI routes for WA Daily Patient Reporting (Evolution API + SQLite state)."""

from __future__ import annotations

from datetime import date, datetime, time
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mobilejkn.db.connection import DatabaseManager
from mobilejkn.runner import SyncRunner
from mobilejkn.services.wa_report_engine import WaReportEngine
from mobilejkn.services.wa_scheduler import generate_random_send_time, parse_hhmm
from mobilejkn.services.wa_template import SUPPORTED_PLACEHOLDERS
from mobilejkn.web.auth_routes import audit_event
from mobilejkn.whatsapp.evolution_client import EvolutionApiError

wa_router = APIRouter(prefix="/api/wa-report", tags=["wa-report"])

_HHMM_RE = re.compile(r"^\d{2}:\d{2}$")
_GROUP_OR_USER_JID_RE = re.compile(r"^[0-9A-Za-z._-]+@(g\.us|s\.whatsapp\.net)$")
_PHONE_CLEAN_RE = re.compile(r"[\s\-().+]")


def _normalize_wa_target(raw: str) -> str:
    """Normalize a WhatsApp target: keep @g.us / @s.whatsapp.net JIDs or normalize 08/62 phone numbers."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if _GROUP_OR_USER_JID_RE.match(cleaned):
        return cleaned
    digits = _PHONE_CLEAN_RE.sub("", cleaned)
    if digits.startswith("0") and len(digits) >= 9:
        digits = "62" + digits[1:]
    if digits.isdigit() and 9 <= len(digits) <= 15:
        return digits
    raise HTTPException(
        status_code=400,
        detail="Target WA harus berupa Group JID (@g.us), JID pribadi (@s.whatsapp.net), atau nomor HP (08xxx / 628xxx).",
    )


def _get_runner(request: Request) -> SyncRunner:
    return request.app.state.runner


RunnerDep = Annotated[SyncRunner, Depends(_get_runner)]


def _build_ad_hoc_engine(runner: SyncRunner) -> tuple[WaReportEngine, DatabaseManager | None]:
    if runner.wa_engine is not None:
        return runner.wa_engine, None
    db = DatabaseManager(runner.config.database)
    engine = WaReportEngine(db, runner.wa_state, runner.wa_evolution, runner.wa_alert)
    return engine, db


class WaSettingsIn(BaseModel):
    enabled: bool = False
    target_group_jid: str = ""
    target_group_name: str = ""
    window_start: str = "20:15"
    window_end: str = "21:45"
    catchup_cutoff: str = "23:30"
    active_days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    delivery_mode: Literal["combined", "split"] = "split"
    split_sections: list[Literal["ralan", "ranap", "igd"]] = Field(
        default_factory=lambda: ["ralan", "ranap", "igd"]
    )
    similarity_threshold: float = Field(default=0.85, ge=0.5, le=0.99)
    khanza_filters: dict[str, Any] = Field(default_factory=dict)


class WaTemplateItemIn(BaseModel):
    key: Literal["combined", "ralan", "ranap", "igd"]
    body_template: str = Field(min_length=1)
    greetings: list[str] = Field(default_factory=list)
    closings: list[str] = Field(default_factory=list)


class WaTemplatesIn(BaseModel):
    templates: list[WaTemplateItemIn] = Field(min_length=1)


class WaPreviewIn(BaseModel):
    tanggal: date | None = None


class WaManualSendIn(BaseModel):
    tanggal: date | None = None
    target_override: str | None = None
    mark_daily_done: bool = False


def _validate_hhmm(raw: str, field_name: str) -> time:
    cleaned = raw.strip()
    if not _HHMM_RE.match(cleaned):
        raise HTTPException(status_code=400, detail=f"{field_name} harus berformat HH:MM")
    try:
        return datetime.strptime(cleaned, "%H:%M").time()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} tidak valid: {cleaned}") from exc


@wa_router.get("/status")
def get_wa_status(
    runner: RunnerDep,
    check_connection: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    settings = runner.wa_state.get_settings()
    today_str = datetime.now().date().isoformat()
    today_schedule = runner.wa_state.get_schedule(today_str)

    connection_state = "disabled"
    connection_error: str | None = None
    if runner.wa_evolution.is_configured:
        if check_connection:
            try:
                connection_state = runner.wa_evolution.get_connection_state()
            except EvolutionApiError as exc:
                connection_state = "error"
                connection_error = str(exc)
        else:
            connection_state = "configured"

    return {
        "evolution_enabled": runner.config.evolution.enabled,
        "evolution_configured": runner.wa_evolution.is_configured,
        "instance_name": runner.config.evolution.instance_name,
        "telegram_alert_configured": runner.wa_alert.is_configured,
        "connection_state": connection_state,
        "connection_error": connection_error,
        "settings": settings,
        "today_schedule": today_schedule,
    }


@wa_router.get("/groups")
def get_wa_groups(runner: RunnerDep) -> dict[str, Any]:
    if not runner.wa_evolution.is_configured:
        raise HTTPException(status_code=400, detail="Evolution API belum diaktifkan/dikonfigurasi.")
    try:
        groups = runner.wa_evolution.fetch_all_groups()
    except EvolutionApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"groups": groups}


@wa_router.get("/settings")
def get_wa_settings(runner: RunnerDep) -> dict[str, Any]:
    return runner.wa_state.get_settings()


@wa_router.put("/settings")
def put_wa_settings(body: WaSettingsIn, request: Request, runner: RunnerDep) -> dict[str, Any]:
    t_start = _validate_hhmm(body.window_start, "window_start")
    t_end = _validate_hhmm(body.window_end, "window_end")
    t_cutoff = _validate_hhmm(body.catchup_cutoff, "catchup_cutoff")
    if not (t_start < t_end <= t_cutoff):
        raise HTTPException(
            status_code=400,
            detail="Harus memenuhi window_start < window_end <= catchup_cutoff.",
        )

    jid = _normalize_wa_target(body.target_group_jid)

    clean_days = sorted({d for d in body.active_days if 0 <= d <= 6})
    if not clean_days:
        raise HTTPException(status_code=400, detail="Pilih minimal satu hari aktif.")

    payload = body.model_dump()
    payload["target_group_jid"] = jid
    payload["active_days"] = clean_days
    saved = runner.wa_state.save_settings(payload)

    # Re-align today's pending schedule if its time falls outside the updated window
    now = datetime.now()
    today_str = now.date().isoformat()
    sched = runner.wa_state.get_schedule(today_str)
    if sched is not None and sched["status"] == "pending":
        sched_dt = datetime.fromisoformat(sched["scheduled_at"])
        win_s = datetime.combine(now.date(), parse_hhmm(saved["window_start"]))
        win_e = datetime.combine(now.date(), parse_hhmm(saved["window_end"]))
        if not (win_s <= sched_dt <= win_e):
            new_dt = generate_random_send_time(
                now.date(),
                saved["window_start"],
                saved["window_end"],
            )
            runner.wa_state.update_pending_scheduled_at(
                today_str, new_dt.isoformat(timespec="seconds")
            )
    elif saved.get("enabled") and sched is None:
        engine, temp_db = _build_ad_hoc_engine(runner)
        try:
            engine.ensure_today_schedule(now)
        finally:
            if temp_db is not None:
                temp_db.close()

    runner.wake_wa_worker()
    audit_event(
        request,
        "wareport.settings_update",
        target="wa_report",
        detail=f"enabled={saved.get('enabled')}, window={saved.get('window_start')}-{saved.get('window_end')}",
    )
    return saved


@wa_router.get("/templates")
def get_wa_templates(runner: RunnerDep) -> dict[str, Any]:
    return {
        "templates": runner.wa_state.get_templates(),
        "placeholders": list(SUPPORTED_PLACEHOLDERS),
    }


@wa_router.put("/templates")
def put_wa_templates(body: WaTemplatesIn, request: Request, runner: RunnerDep) -> dict[str, Any]:
    saved = runner.wa_state.save_templates([item.model_dump() for item in body.templates])
    audit_event(request, "wareport.settings_update", target="wa_templates", detail=f"count={len(saved)}")
    return {"templates": saved}


@wa_router.post("/preview")
def post_wa_preview(body: WaPreviewIn, runner: RunnerDep) -> dict[str, Any]:
    target_date = body.tanggal or datetime.now().date()
    engine, temp_db = _build_ad_hoc_engine(runner)
    try:
        return engine.preview_report(target_date)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membuat preview: {exc}") from exc
    finally:
        if temp_db is not None:
            temp_db.close()


@wa_router.post("/reroll-schedule")
def post_reroll_schedule(runner: RunnerDep) -> dict[str, Any]:
    engine, temp_db = _build_ad_hoc_engine(runner)
    try:
        schedule = engine.reroll_today_schedule(datetime.now())
        return {"schedule": schedule}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if temp_db is not None:
            temp_db.close()


@wa_router.post("/send-manual")
def post_wa_send_manual(body: WaManualSendIn, request: Request, runner: RunnerDep) -> dict[str, Any]:
    target_date = body.tanggal or datetime.now().date()
    target_override = _normalize_wa_target(body.target_override or "") or None
    engine, temp_db = _build_ad_hoc_engine(runner)
    try:
        res = engine.send_manual(
            target_date,
            target_override=target_override,
            mark_daily_done=body.mark_daily_done,
        )
        audit_event(
            request,
            "wareport.manual_send",
            target=target_override or "default_group",
            detail=f"tanggal={target_date.isoformat()}",
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EvolutionApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_db is not None:
            temp_db.close()


@wa_router.post("/test-alert")
def post_wa_test_alert(request: Request, runner: RunnerDep) -> dict[str, Any]:
    if not runner.wa_alert.is_configured:
        raise HTTPException(status_code=400, detail="Telegram fallback alert belum dikonfigurasi/diaktifkan.")
    res = runner.wa_alert.send_alert(
        "[Test Alert Laporan WA]",
        "Ini adalah uji coba notifikasi fallback IT dari Service SIMRS.",
    )
    if not res.get("ok"):
        raise HTTPException(status_code=502, detail=str(res.get("error") or "Gagal mengirim alert Telegram."))
    audit_event(request, "wareport.test_alert", target="telegram", detail="Test alert fallback IT.")
    return {"ok": True}


@wa_router.get("/history")
def get_wa_history(
    runner: RunnerDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> dict[str, Any]:
    return runner.wa_state.list_history(limit=limit)
