"""FastAPI routes, session cookie helpers, and RBAC middleware for SIDAI."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import threading
from typing import Any, Literal

logger = logging.getLogger(__name__)

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from mobilejkn.auth.store import AuthError, AuthStore, RateLimitError

SESSION_COOKIE_NAME = "sidai_session"
_STATIC_DIR = Path(__file__).resolve().parent / "static"

_PUBLIC_EXACT_PATHS = frozenset(
    {
        "/health",
        "/login",
        "/setup",
        "/api/auth/state",
        "/api/auth/login",
        "/api/auth/setup",
        "/api/auth/register",
        "/api/auth/forgot-password",
        "/styles.css",
        "/favicon.ico",
        "/favicon.svg",
    }
)
_PUBLIC_PREFIXES = ("/api/agent/", "/agent/")
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_VIEWER_ALLOWED_MUTATIONS = frozenset({"/api/auth/logout", "/api/auth/password"})
_ADMIN_ONLY_GET_PREFIXES = (
    "/api/auth/users",
    "/api/auth/audit",
    "/api/db-sync",
)

auth_router = APIRouter(tags=["auth"])


class SetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="Admin IT", max_length=80)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=80)


class ForgotPasswordRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)


def _notify_telegram_async(request: Request, title: str, message: str) -> None:
    """Send a best-effort non-blocking notification to Dept IT Telegram if configured."""
    runner = getattr(request.app.state, "runner", None)
    wa_alert = getattr(runner, "wa_alert", None) if runner is not None else None
    if wa_alert is None or not getattr(wa_alert, "is_configured", False):
        return

    def _send() -> None:
        try:
            wa_alert.send_alert(title, message)
        except Exception as exc:
            logger.debug("Notifikasi Telegram auth dilewati: %s", exc)

    threading.Thread(target=_send, daemon=True, name="auth-tg-notify").start()


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(default="", max_length=80)
    role: Literal["admin_it", "viewer"] = "viewer"
    password: str = Field(min_length=8, max_length=128)


class UserUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=80)
    role: Literal["admin_it", "viewer"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


def get_auth_store(request: Request) -> AuthStore:
    return request.app.state.auth_store


def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


_TRUST_PROXY_HEADERS = os.environ.get("MJKN_TRUST_PROXY_HEADERS", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _client_ip(request: Request) -> str:
    if _TRUST_PROXY_HEADERS:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else ""


def _user_agent(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:240]


def _req_meta(request: Request) -> dict[str, str]:
    return {"ip_address": _client_ip(request), "user_agent": _user_agent(request)}


def _set_session_cookie(response: Response, request: Request, token: str, max_age: int) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=max_age,
        secure=_is_https(request),
    )


def _clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        samesite="lax",
        secure=_is_https(request),
    )


def get_current_user(request: Request) -> dict[str, Any] | None:
    return getattr(request.state, "auth_user", None)


def require_admin(request: Request) -> dict[str, Any]:
    auth_enabled = bool(getattr(request.app.state, "auth_enabled", True))
    if not auth_enabled:
        return {"id": None, "username": "local", "display_name": "Local (Auth Off)", "role": "admin_it"}
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Silakan login terlebih dahulu.")
    if user.get("role") != "admin_it":
        raise HTTPException(status_code=403, detail="Akses khusus Tim IT (admin_it).")
    return user


def audit_event(
    request: Request,
    action: str,
    *,
    target: str = "",
    detail: str = "",
    before: Any = None,
    after: Any = None,
    status: str = "ok",
) -> None:
    """Best-effort helper for route handlers to append an audit_log record."""
    store: AuthStore | None = getattr(request.app.state, "auth_store", None)
    if store is None:
        return
    try:
        store.record_audit(
            user=get_current_user(request),
            action=action,
            target=target,
            detail=detail,
            before=before,
            after=after,
            status=status,
            **_req_meta(request),
        )
    except Exception as exc:
        # Audit failures must never break the primary operational response.
        logger.debug("Audit event gagal dicatat (%s): %s", action, exc)


def _auth_page_response() -> Response:
    page = _STATIC_DIR / "login.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="Halaman login tidak ditemukan.")
    return FileResponse(page, media_type="text/html; charset=utf-8")


@auth_router.get("/login")
def login_page(request: Request) -> Response:
    if not bool(getattr(request.app.state, "auth_enabled", True)):
        return RedirectResponse(url="/", status_code=302)
    store = get_auth_store(request)
    if not store.has_users():
        return RedirectResponse(url="/setup", status_code=302)
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if store.get_session_user(token):
        return RedirectResponse(url="/", status_code=302)
    return _auth_page_response()


@auth_router.get("/setup")
def setup_page(request: Request) -> Response:
    if not bool(getattr(request.app.state, "auth_enabled", True)):
        return RedirectResponse(url="/", status_code=302)
    store = get_auth_store(request)
    if store.has_users():
        return RedirectResponse(url="/login", status_code=302)
    return _auth_page_response()


@auth_router.get("/api/auth/state")
def get_auth_state(request: Request) -> dict[str, Any]:
    auth_enabled = bool(getattr(request.app.state, "auth_enabled", True))
    if not auth_enabled:
        return {
            "auth_enabled": False,
            "needs_setup": False,
            "authenticated": True,
            "user": {"username": "local", "display_name": "Local (Auth Off)", "role": "admin_it"},
        }
    store = get_auth_store(request)
    needs_setup = not store.has_users()
    user = None if needs_setup else store.get_session_user(request.cookies.get(SESSION_COOKIE_NAME))
    return {
        "auth_enabled": True,
        "needs_setup": needs_setup,
        "authenticated": user is not None,
        "user": user,
    }


@auth_router.post("/api/auth/setup")
def auth_setup(payload: SetupRequest, request: Request, response: Response) -> dict[str, Any]:
    store = get_auth_store(request)
    try:
        user, token = store.setup_first_admin(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
            **_req_meta(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _set_session_cookie(response, request, token, max_age=store.session_ttl_seconds)
    return {"ok": True, "user": user}


@auth_router.post("/api/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    store = get_auth_store(request)
    try:
        user, token = store.login(
            username=payload.username,
            password=payload.password,
            **_req_meta(request),
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    _set_session_cookie(response, request, token, max_age=store.session_ttl_seconds)
    return {"ok": True, "user": user, "mfa_required": bool(user.get("totp_enabled"))}


@auth_router.post("/api/auth/register")
def auth_register(payload: RegisterRequest, request: Request) -> dict[str, Any]:
    store = get_auth_store(request)
    try:
        user = store.register_pending_user(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
            **_req_meta(request),
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    _notify_telegram_async(
        request,
        "[SIDAI] Pendaftaran Akun Baru",
        f"Username: {user['username']}\nNama: {user['display_name']}\nIP: {_client_ip(request)}\nStatus: Menunggu persetujuan di Diagnostik & Config → 12. Manajemen User.",
    )
    return {
        "ok": True,
        "pending": True,
        "message": "Pendaftaran diterima. Akun menunggu persetujuan Admin IT sebelum bisa masuk.",
        "user": user,
    }


@auth_router.post("/api/auth/forgot-password")
def auth_forgot_password(payload: ForgotPasswordRequest, request: Request) -> dict[str, Any]:
    store = get_auth_store(request)
    try:
        found_user = store.record_forgot_password(
            username=payload.username,
            **_req_meta(request),
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc

    if found_user is not None:
        _notify_telegram_async(
            request,
            "[SIDAI] Permintaan Reset Password",
            f"Username: {found_user['username']}\nRole: {found_user['role']}\nIP: {_client_ip(request)}\nSilakan klik 'Reset PW' di Diagnostik & Config → 12. Manajemen User.",
        )
    return {
        "ok": True,
        "message": "Jika username terdaftar, permintaan reset telah dikirim ke Admin IT.",
    }


@auth_router.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    store = get_auth_store(request)
    token = request.cookies.get(SESSION_COOKIE_NAME)
    store.logout(token, **_req_meta(request))
    _clear_session_cookie(response, request)
    return {"ok": True}


@auth_router.get("/api/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    auth_enabled = bool(getattr(request.app.state, "auth_enabled", True))
    if not auth_enabled:
        return {
            "auth_enabled": False,
            "user": {"username": "local", "display_name": "Local (Auth Off)", "role": "admin_it"},
        }
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Belum login.")
    return {"auth_enabled": True, "user": user}


@auth_router.post("/api/auth/password")
def auth_change_password(payload: PasswordChangeRequest, request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if not user or user.get("id") is None:
        raise HTTPException(status_code=401, detail="Belum login.")
    store = get_auth_store(request)
    try:
        updated = store.change_password(
            user_id=int(user["id"]),
            old_password=payload.old_password,
            new_password=payload.new_password,
            keep_token=request.cookies.get(SESSION_COOKIE_NAME),
            **_req_meta(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "user": updated}


@auth_router.get("/api/auth/users")
def list_users(request: Request) -> dict[str, Any]:
    require_admin(request)
    return {"users": get_auth_store(request).list_users()}


@auth_router.post("/api/auth/users")
def create_user(payload: UserCreateRequest, request: Request) -> dict[str, Any]:
    actor = require_admin(request)
    try:
        user = get_auth_store(request).create_user(
            username=payload.username,
            password=payload.password,
            role=payload.role,
            display_name=payload.display_name,
            actor=actor,
            **_req_meta(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"user": user}


@auth_router.patch("/api/auth/users/{user_id}")
def update_user(user_id: int, payload: UserUpdateRequest, request: Request) -> dict[str, Any]:
    actor = require_admin(request)
    try:
        user = get_auth_store(request).update_user(
            user_id,
            display_name=payload.display_name,
            role=payload.role,
            is_active=payload.is_active,
            password=payload.password,
            actor=actor,
            **_req_meta(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"user": user}


@auth_router.delete("/api/auth/users/{user_id}")
def delete_user(user_id: int, request: Request) -> dict[str, Any]:
    actor = require_admin(request)
    try:
        deleted = get_auth_store(request).delete_user(
            user_id,
            actor=actor,
            **_req_meta(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"deleted": True, "user": deleted}


@auth_router.get("/api/auth/audit")
def list_audit_logs(
    request: Request,
    user: str = Query(""),
    action: str = Query(""),
    status: str = Query(""),
    q: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    require_admin(request)
    items = get_auth_store(request).query_audit(
        user=user,
        action=action,
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "total": len(items)}


@auth_router.get("/api/auth/audit/export")
def export_audit_logs(
    request: Request,
    user: str = Query(""),
    action: str = Query(""),
    status: str = Query(""),
    q: str = Query(""),
    limit: int = Query(500, ge=1, le=500),
) -> Response:
    require_admin(request)
    csv_text = get_auth_store(request).export_audit_csv(
        user=user, action=action, status=status, q=q, limit=limit
    )
    audit_event(
        request,
        "audit.export",
        target="audit_log",
        detail=f"Ekspor CSV audit trail (filter user={user or '-'}, action={action or '-'}).",
    )
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="sidai-audit-log.csv"'},
    )


def install_auth_middleware(fastapi_app: FastAPI) -> None:
    """Enforce session auth and default-deny RBAC for viewer across SIDAI routes."""

    @fastapi_app.middleware("http")
    async def auth_rbac_middleware(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if not bool(getattr(request.app.state, "auth_enabled", True)):
            request.state.auth_user = {
                "id": None,
                "username": "local",
                "display_name": "Local (Auth Off)",
                "role": "admin_it",
            }
            return await call_next(request)

        if path in _PUBLIC_EXACT_PATHS or any(path.startswith(p) for p in _PUBLIC_PREFIXES):
            return await call_next(request)

        store: AuthStore = request.app.state.auth_store
        token = request.cookies.get(SESSION_COOKIE_NAME)
        user = store.get_session_user(token)

        if user is None:
            if path.startswith("/api/"):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Sesi tidak valid atau belum login."},
                )
            dest = "/setup" if not store.has_users() else "/login"
            return RedirectResponse(url=dest, status_code=302)

        request.state.auth_user = user

        # Default-deny RBAC for viewer on mutating API calls & admin-only read endpoints.
        if user.get("role") != "admin_it":
            if path.startswith("/api/"):
                is_mutation = request.method in _MUTATING_METHODS and path not in _VIEWER_ALLOWED_MUTATIONS
                is_admin_get = request.method == "GET" and any(
                    path.startswith(p) for p in _ADMIN_ONLY_GET_PREFIXES
                )
                if is_mutation or is_admin_get:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Akses ditolak — fitur ini khusus Tim IT (admin_it)."},
                    )

        return await call_next(request)
