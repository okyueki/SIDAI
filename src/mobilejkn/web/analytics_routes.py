"""REST API endpoints for Log Analytics & streaming anomaly detection."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from mobilejkn.web.auth_routes import audit_event

analytics_router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class FeedbackStatusIn(BaseModel):
    status: Literal["open", "resolved", "ignored"]
    note: str = Field(default="", max_length=300)


def _get_analytics(request: Request) -> Any:
    return request.app.state.runner.analytics


@analytics_router.get("/overview")
def get_analytics_overview(
    request: Request,
    range: Literal["24h", "7d", "30d", "90d"] = Query("24h"),
) -> dict[str, Any]:
    return _get_analytics(request).get_overview(range_key=range)


@analytics_router.get("/trends")
def get_analytics_trends(
    request: Request,
    range: Literal["24h", "7d", "30d", "90d"] = Query("24h"),
    service: str = Query("all"),
) -> dict[str, Any]:
    return _get_analytics(request).get_trends(range_key=range, service=service)


@analytics_router.get("/templates")
def get_analytics_templates(
    request: Request,
    range: Literal["24h", "7d", "30d", "90d"] = Query("7d"),
    service: str = Query("all"),
    status: Literal["all", "open", "resolved", "ignored"] = Query("all"),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    items = _get_analytics(request).list_templates(
        range_key=range, service=service, status=status, limit=limit
    )
    return {"templates": items}


@analytics_router.get("/stuck-entities")
def get_stuck_entities(
    request: Request,
    range: Literal["24h", "7d", "30d"] = Query("24h"),
    min_retries: int | None = Query(None, ge=2, le=100),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    items = _get_analytics(request).list_stuck_entities(
        range_key=range, min_retries=min_retries, limit=limit
    )
    return {"entities": items}


@analytics_router.get("/anomalies")
def get_analytics_anomalies(
    request: Request,
    range: Literal["24h", "7d", "30d", "90d"] = Query("7d"),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    items = _get_analytics(request).list_anomalies(range_key=range, limit=limit)
    return {"anomalies": items}


@analytics_router.patch("/templates/{template_id}/status")
def patch_template_status(
    template_id: str,
    payload: FeedbackStatusIn,
    request: Request,
) -> dict[str, Any]:
    ok = _get_analytics(request).update_template_status(
        template_id, payload.status, payload.note
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Template tidak ditemukan.")
    audit_event(request, "analytics.feedback", target=template_id, detail=f"status={payload.status}")
    return {"updated": True, "template_id": template_id, "status": payload.status}


@analytics_router.patch("/anomalies/{anomaly_id}/status")
def patch_anomaly_status(
    anomaly_id: int,
    payload: FeedbackStatusIn,
    request: Request,
) -> dict[str, Any]:
    ok = _get_analytics(request).update_anomaly_status(
        anomaly_id, payload.status, payload.note
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Anomali tidak ditemukan.")
    audit_event(request, "analytics.feedback", target=f"anomaly:{anomaly_id}", detail=f"status={payload.status}")
    return {"updated": True, "anomaly_id": anomaly_id, "status": payload.status}
