"""FastAPI read-only routes for Portal Sifast Ticketing (2nd MySQL connection)."""

from __future__ import annotations

from datetime import date as dt_date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from mobilejkn.services.ticketing_service import TicketingService

ticketing_router = APIRouter(tags=["ticketing"])


class TicketingWaSendIn(BaseModel):
    date: dt_date | None = None
    group_jid: str = ""
    shift_group: Literal["all", "pagi", "siang"] = "all"
    mode: Literal["recap", "reminder"] = "recap"


@ticketing_router.get("/api/ticketing/wa/groups")
def ticketing_wa_groups(request: Request) -> dict[str, Any]:
    svc = _get_service(request)
    try:
        groups = svc.list_wa_groups()
        return {
            "instance": svc.wa_instance_name,
            "default_group_jid": svc.config.wa_group_jid,
            "groups": groups,
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal memuat grup WA: {exc}") from exc


@ticketing_router.post("/api/ticketing/wa/send")
def ticketing_wa_send(body: TicketingWaSendIn, request: Request) -> dict[str, Any]:
    svc = _get_service(request)
    try:
        return svc.send_daily_wa_report(
            body.date,
            group_jid=body.group_jid,
            shift_group=body.shift_group,
            mode=body.mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal mengirim laporan WA: {exc}") from exc


def _get_service(request: Request) -> TicketingService:
    return request.app.state.ticketing_service


@ticketing_router.post("/api/ticketing/test")
def ticketing_test(request: Request) -> dict[str, Any]:
    return _get_service(request).test_connection()


@ticketing_router.get("/api/ticketing/daily")
def ticketing_daily(
    request: Request,
    tanggal: dt_date | None = Query(default=None, alias="date"),
) -> dict[str, Any]:
    svc = _get_service(request)
    if not svc.enabled:
        raise HTTPException(
            status_code=503,
            detail="Koneksi Ticketing dinonaktifkan. Set ticketing.enabled=true di config.json.",
        )
    target = tanggal or dt_date.today()
    try:
        return svc.get_daily_report(target)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca database Ticketing: {exc}") from exc


@ticketing_router.get("/api/ticketing/monthly")
def ticketing_monthly(
    request: Request,
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
) -> dict[str, Any]:
    svc = _get_service(request)
    if not svc.enabled:
        raise HTTPException(
            status_code=503,
            detail="Koneksi Ticketing dinonaktifkan. Set ticketing.enabled=true di config.json.",
        )
    today = dt_date.today()
    y = year or today.year
    m = month or today.month
    try:
        return svc.get_monthly_report(y, m)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal membaca database Ticketing: {exc}") from exc
