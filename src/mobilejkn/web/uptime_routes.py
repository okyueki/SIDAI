"""REST API endpoints for Uptime Monitor & Telegram Bot Dept IT."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from mobilejkn.web.auth_routes import audit_event

uptime_router = APIRouter(prefix="/api/uptime", tags=["uptime"])


class UptimeTargetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    kind: str = Field("http", pattern="^(tcp|http)$")
    target: str = Field(..., min_length=1, max_length=300)
    interval_seconds: int = Field(60, ge=10, le=3600)
    timeout_seconds: int = Field(5, ge=1, le=30)
    failure_threshold: int = Field(3, ge=1, le=20)
    enabled: bool = True


class UptimeTargetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    kind: str | None = Field(default=None, pattern="^(tcp|http)$")
    target: str | None = Field(default=None, min_length=1, max_length=300)
    interval_seconds: int | None = Field(default=None, ge=10, le=3600)
    timeout_seconds: int | None = Field(default=None, ge=1, le=30)
    failure_threshold: int | None = Field(default=None, ge=1, le=20)
    enabled: bool | None = None


def _get_runner(request: Request) -> Any:
    return request.app.state.runner


@uptime_router.get("/status")
def get_uptime_status(request: Request) -> dict[str, Any]:
    runner = _get_runner(request)
    snap = runner.uptime_store.get_status_snapshot()
    cfg = runner.config
    runner_snap = runner.get_snapshot()
    targets = list(snap["targets"])
    summary = dict(snap["summary"])

    # Mirror critical endpoint agents (heartbeat-based, 0 extra ping load) into Uptime Monitor.
    agent_store = getattr(request.app.state, "agent_store", None)
    if agent_store is not None:
        crit_devices = agent_store.list_devices(critical="1")
        for d in crit_devices:
            is_up = bool(d.get("online"))
            room = str(d.get("room") or "").strip()
            label = str(d.get("display_label") or d.get("hostname") or f"PC-{d['id']}")
            targets.append(
                {
                    "id": f"agent:{d['id']}",
                    "name": f"{label} ({room})" if room else label,
                    "kind": "agent",
                    "target": f"{d.get('ip_address') or '-'} • {d.get('mac_address') or '-'}",
                    "interval_seconds": 10,
                    "timeout_seconds": 45,
                    "failure_threshold": 1,
                    "enabled": True,
                    "is_system": True,
                    "status": "UP" if is_up else "DOWN",
                    "consecutive_failures": 0 if is_up else 1,
                    "last_checked_at": d.get("last_seen_at"),
                    "last_latency_ms": d.get("latency_ms", 0),
                    "last_error": "" if is_up else "Heartbeat terputus (>45 detik)",
                    "last_status_change_at": d.get("last_seen_at"),
                    "down_since": None if is_up else d.get("last_seen_at"),
                    "heartbeats": [],
                }
            )
            summary["total"] = int(summary.get("total", 0)) + 1
            if is_up:
                summary["up"] = int(summary.get("up", 0)) + 1
            else:
                summary["down"] = int(summary.get("down", 0)) + 1

    return {
        "uptime_enabled": cfg.uptime.enabled,
        "bot_enabled": cfg.telegram.bot_enabled,
        "has_bot_token": bool(cfg.telegram.bot_token.strip()),
        "uptime_running": runner_snap.get("uptime_running", False),
        "summary": summary,
        "targets": targets,
    }


@uptime_router.post("/targets")
def create_uptime_target(payload: UptimeTargetCreate, request: Request) -> dict[str, Any]:
    runner = _get_runner(request)
    try:
        created = runner.uptime_store.create_custom_target(
            name=payload.name,
            kind=payload.kind,
            target=payload.target,
            interval_seconds=payload.interval_seconds,
            timeout_seconds=payload.timeout_seconds,
            failure_threshold=payload.failure_threshold,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit_event(request, "uptime.create", target=payload.name, detail=f"{payload.kind} {payload.target}")
    return {"target": created}


@uptime_router.put("/targets/{target_id}")
def update_uptime_target(
    target_id: str,
    payload: UptimeTargetUpdate,
    request: Request,
) -> dict[str, Any]:
    runner = _get_runner(request)
    try:
        updated = runner.uptime_store.update_target(
            target_id,
            name=payload.name,
            kind=payload.kind,
            target=payload.target,
            interval_seconds=payload.interval_seconds,
            timeout_seconds=payload.timeout_seconds,
            failure_threshold=payload.failure_threshold,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Target tidak ditemukan.")
    audit_event(request, "uptime.update", target=target_id, detail=f"Memperbarui target uptime {target_id}.")
    return {"target": updated}


@uptime_router.delete("/targets/{target_id}")
def delete_uptime_target(target_id: str, request: Request) -> dict[str, Any]:
    runner = _get_runner(request)
    try:
        deleted = runner.uptime_store.delete_target(target_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Target tidak ditemukan.")
    audit_event(request, "uptime.delete", target=target_id, detail=f"Menghapus target uptime {target_id}.")
    return {"deleted": True, "id": target_id}


@uptime_router.post("/check-now")
async def check_uptime_now(request: Request) -> dict[str, Any]:
    runner = _get_runner(request)
    result = await runner.run_uptime_check_now()
    audit_event(request, "uptime.check_now", target="uptime", detail="Menjalankan pengecekan uptime manual.")
    return result


@uptime_router.get("/incidents")
def get_uptime_incidents(request: Request, limit: int = 50) -> dict[str, Any]:
    runner = _get_runner(request)
    return {"incidents": runner.uptime_store.list_incidents(limit=limit)}
