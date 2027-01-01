"""FastAPI receiver for sidai-service Go Windows Agent & /api/devices/* dashboard API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from mobilejkn.services.agent_store import AgentError, AgentStore
from mobilejkn.web.auth_routes import _client_ip, audit_event, require_admin

agent_router = APIRouter(tags=["agent"])

_MAX_SCREEN_FRAME_BYTES = 2 * 1024 * 1024


class _StreamSlot:
    __slots__ = ("viewers", "seq", "frame", "updated_at")

    def __init__(self) -> None:
        self.viewers = 0
        self.seq = 0
        self.frame: bytes | None = None
        self.updated_at = 0.0


class _ScreenRelay:
    """Zero-disk in-memory JPEG frame relay for MJPEG live screen viewing."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._slots: dict[int, _StreamSlot] = {}

    def start_viewer(self, device_id: int) -> bool:
        with self._cond:
            slot = self._slots.setdefault(device_id, _StreamSlot())
            is_first = slot.viewers == 0
            slot.viewers += 1
            return is_first

    def stop_viewer(self, device_id: int) -> None:
        with self._cond:
            slot = self._slots.get(device_id)
            if slot is None:
                return
            slot.viewers = max(0, slot.viewers - 1)
            if slot.viewers == 0:
                slot.frame = None
                self._slots.pop(device_id, None)
            self._cond.notify_all()

    def publish(self, device_id: int, jpeg_bytes: bytes) -> bool:
        with self._cond:
            slot = self._slots.get(device_id)
            if slot is None or slot.viewers <= 0:
                return False
            slot.seq += 1
            slot.frame = jpeg_bytes
            slot.updated_at = time.monotonic()
            self._cond.notify_all()
            return True

    def wait_frame(self, device_id: int, last_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        with self._cond:
            slot = self._slots.get(device_id)
            if slot is None:
                return last_seq, None
            if slot.seq <= last_seq:
                self._cond.wait(timeout=timeout)
                slot = self._slots.get(device_id)
                if slot is None:
                    return last_seq, None
            if slot.seq > last_seq and slot.frame:
                return slot.seq, slot.frame
            return slot.seq, None


_screen_relay = _ScreenRelay()


class CommandResultIn(BaseModel):
    command_id: int
    status: str = Field(min_length=1, max_length=32)
    result: dict[str, Any] | None = None


class DevicePatchIn(BaseModel):
    display_label: str | None = Field(default=None, max_length=120)
    room: str | None = Field(default=None, max_length=80)
    is_critical: bool | None = None
    operating_hours: dict[str, Any] | None = None


class DeviceCommandIn(BaseModel):
    type: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] | None = None


def _get_store(request: Request) -> AgentStore:
    return request.app.state.agent_store


def _request_id() -> str:
    return f"req_{secrets.token_hex(8)}"


def _ok_envelope(data: dict[str, Any]) -> dict[str, Any]:
    return {"success": True, "data": {**data, "request_id": _request_id()}}


def _err_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "success": False,
            "error": {
                "code": code,
                "message": message,
                "request_id": _request_id(),
            },
        },
    )


def _extract_bearer(request: Request) -> str:
    auth_hdr = (request.headers.get("authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return ""


def _ps_single_quote(val: str) -> str:
    """Safely escape a string for PowerShell single-quoted literals."""
    return "'" + (val or "").replace("'", "''") + "'"


def _resolve_active_key(request: Request) -> tuple[str, str]:
    cfg = request.app.state.agent_config
    return _get_store(request).get_enrollment_key(cfg.enrollment_key)


def _server_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _resolve_named_binary(filename: str) -> Path | None:
    repo_root = Path(__file__).resolve().parents[3]
    for candidate in (
        Path("/app/data/agent") / filename,
        repo_root / "data" / "agent" / filename,
        repo_root / "sidai-service" / "dist" / filename,
    ):
        if candidate.is_file():
            return candidate
    return None


def _resolve_agent_binary() -> Path | None:
    return _resolve_named_binary("sidai-service.exe")


def _resolve_tray_binary() -> Path | None:
    return _resolve_named_binary("sidai-tray.exe")


_BINARY_HASH_CACHE: dict[tuple[str, int, int], str] = {}


def _file_sha256(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _BINARY_HASH_CACHE.get(key)
    if cached is not None:
        return cached
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if len(_BINARY_HASH_CACHE) > 16:
        _BINARY_HASH_CACHE.clear()
    _BINARY_HASH_CACHE[key] = digest
    return digest


def _check_query_enrollment_key(request: Request, provided_key: str) -> str:
    expected, _src = _resolve_active_key(request)
    if not provided_key or not hmac.compare_digest(provided_key.strip(), expected):
        raise HTTPException(status_code=401, detail="Enrollment key tidak valid.")
    return expected


def _check_binary_download_auth(request: Request, provided_key: str) -> None:
    """Allow download via enrollment key query param OR valid registered agent Bearer api_key."""
    bearer = _extract_bearer(request)
    if bearer:
        try:
            store = _get_store(request)
            with store._lock:
                store._authenticate_device_locked(bearer)
            return
        except AgentError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _check_query_enrollment_key(request, provided_key)


# ---------------------------------------------------------------------------
# LAN 1-Line Installer Endpoints (protected by enrollment key or agent Bearer)
# ---------------------------------------------------------------------------

def _serve_agent_binary(request: Request, key: str, filename: str, err_code: str) -> Response:
    _check_binary_download_auth(request, key)
    binary = _resolve_named_binary(filename)
    if binary is None:
        return _err_response(
            404,
            err_code,
            f"{filename} belum tersedia di server (letakkan di data/agent/{filename}).",
        )
    return FileResponse(
        binary,
        media_type="application/octet-stream",
        filename=filename,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Agent-SHA256": _file_sha256(binary),
        },
    )


@agent_router.get("/agent/sidai-service.exe")
def download_agent_binary(request: Request, key: str = Query("")) -> Response:
    return _serve_agent_binary(request, key, "sidai-service.exe", "binary_not_found")


@agent_router.get("/agent/sidai-tray.exe")
def download_tray_binary(request: Request, key: str = Query("")) -> Response:
    return _serve_agent_binary(request, key, "sidai-tray.exe", "tray_not_found")


@agent_router.get("/agent/install.ps1")
def download_agent_installer_ps1(request: Request, key: str = Query("")) -> Response:
    expected = _check_query_enrollment_key(request, key)
    binary = _resolve_agent_binary()
    if binary is None:
        return Response(
            content="Write-Error 'sidai-service.exe belum tersedia di server (letakkan di data/agent/sidai-service.exe).'\nexit 1\n",
            status_code=404,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    digest = _file_sha256(binary).upper()
    tray_binary = _resolve_tray_binary()
    tray_digest = _file_sha256(tray_binary).upper() if tray_binary is not None else ""
    server = _server_url(request)
    dl_url = f"{server}/agent/sidai-service.exe?key={expected}"
    tray_dl_url = f"{server}/agent/sidai-tray.exe?key={expected}"
    tray_lines: list[str] = []
    if tray_binary is not None:
        tray_lines = [
            "$trayPath = Join-Path $binDir 'sidai-tray.exe'",
            "$tmpTray = Join-Path $env:TEMP 'sidai-tray.download.exe'",
            f"$trayHash = {_ps_single_quote(tray_digest)}",
            f"$trayUrl = {_ps_single_quote(tray_dl_url)}",
            "try {",
            "  Write-Host 'Mengunduh sidai-tray.exe...'",
            "  Invoke-WebRequest -Uri $trayUrl -OutFile $tmpTray -UseBasicParsing",
            "  $actualTrayHash = (Get-FileHash -Path $tmpTray -Algorithm SHA256).Hash.ToUpper()",
            "  if ($actualTrayHash -eq $trayHash) {",
            "    Get-Process -Name 'sidai-tray' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue",
            "    Start-Sleep -Milliseconds 300",
            "    Move-Item -Path $tmpTray -Destination $trayPath -Force",
            "    Set-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run' -Name 'SidaiAgentTray' -Value ('\"' + $trayPath + '\"')",
            "    Start-Process -FilePath $trayPath",
            "    Write-Host 'Icon tray SIDAI Agent aktif di System Tray!'",
            "  } else {",
            "    Remove-Item $tmpTray -Force -ErrorAction SilentlyContinue",
            "    Write-Warning 'Checksum sidai-tray.exe tidak cocok; tray dilewati.'",
            "  }",
            "} catch {",
            "  Remove-Item $tmpTray -Force -ErrorAction SilentlyContinue",
            "  Write-Warning ('Gagal memasang tray: ' + $_.Exception.Message)",
            "}",
        ]
    script = "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {",
            "  Write-Error 'Jalankan PowerShell sebagai Administrator.'",
            "  exit 1",
            "}",
            "$binDir = Join-Path $env:ProgramFiles 'PortalSifast Agent'",
            "$dataDir = Join-Path $env:ProgramData 'PortalSifast Agent'",
            "$exePath = Join-Path $binDir 'sidai-service.exe'",
            "$cfgPath = Join-Path $dataDir 'config.json'",
            "$tmpExe = Join-Path $env:TEMP 'sidai-service.download.exe'",
            "$svcName = 'PortalSifastAgent'",
            f"$expectedHash = {_ps_single_quote(digest)}",
            f"$dlUrl = {_ps_single_quote(dl_url)}",
            f"$serverUrl = {_ps_single_quote(server)}",
            f"$enrollKey = {_ps_single_quote(expected)}",
            "New-Item -ItemType Directory -Force -Path $binDir, $dataDir | Out-Null",
            "Write-Host 'Mengunduh sidai-service.exe dari SIDAI lokal...'",
            "Invoke-WebRequest -Uri $dlUrl -OutFile $tmpExe -UseBasicParsing",
            "$actualHash = (Get-FileHash -Path $tmpExe -Algorithm SHA256).Hash.ToUpper()",
            "if ($actualHash -ne $expectedHash) {",
            "  Remove-Item $tmpExe -Force -ErrorAction SilentlyContinue",
            "  Write-Error 'Checksum SHA-256 tidak cocok. Instalasi dibatalkan.'",
            "  exit 1",
            "}",
            "if (Get-Service -Name $svcName -ErrorAction SilentlyContinue) {",
            "  Stop-Service -Name $svcName -Force -ErrorAction SilentlyContinue",
            "  Start-Sleep -Seconds 1",
            "}",
            "Move-Item -Path $tmpExe -Destination $exePath -Force",
            "$needNewCfg = -not (Test-Path $cfgPath)",
            "if (-not $needNewCfg) {",
            "  try {",
            "    $curCfg = Get-Content -Path $cfgPath -Raw | ConvertFrom-Json",
            "    if (-not $curCfg.api_key) { $needNewCfg = $true }",
            "    else {",
            "      try {",
            "        $hbBody = @{ cpu_percent = 0; ram_percent = 0; disk_percent = 0; uptime_seconds = 0 } | ConvertTo-Json",
            "        Invoke-RestMethod -Uri ($serverUrl + '/api/agent/heartbeat') -Method Post -ContentType 'application/json' -Headers @{ Authorization = ('Bearer ' + $curCfg.api_key) } -Body $hbBody -TimeoutSec 5 | Out-Null",
            "      } catch {",
            "        $code = 0",
            "        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }",
            "        if ($code -eq 401 -or $code -eq 403) {",
            "          Write-Host 'Token lama ditolak/dicabut; mendaftar ulang otomatis...'",
            "          $needNewCfg = $true",
            "        }",
            "      }",
            "    }",
            "  } catch { $needNewCfg = $true }",
            "}",
            "if ($needNewCfg) {",
            "  $cfg = @{ server = $serverUrl; enrollment_key = $enrollKey; api_key = ''; interval = 10; log_level = 'info'; uuid = '' } | ConvertTo-Json",
            "  Set-Content -Path $cfgPath -Value $cfg -Encoding UTF8",
            "}",
            "if (-not (Get-Service -Name $svcName -ErrorAction SilentlyContinue)) {",
            "  $binArg = '\"' + $exePath + '\" -config \"' + $cfgPath + '\"'",
            "  New-Service -Name $svcName -BinaryPathName $binArg -DisplayName 'SIDAI Endpoint Agent' -StartupType Automatic | Out-Null",
            "  sc.exe failure $svcName reset= 86400 actions= restart/5000/restart/15000/restart/60000 | Out-Null",
            "}",
            "Start-Service -Name $svcName",
            *tray_lines,
            "Write-Host 'Selesai! SIDAI Endpoint Agent aktif & berjalan di background.'",
            "",
        ]
    )
    return Response(
        content=script,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


# ---------------------------------------------------------------------------
# Go Agent Endpoints (exact contract from sidai-service/internal/api/client.go)
# ---------------------------------------------------------------------------

@agent_router.post("/api/agent/register")
def agent_register(body: dict[str, Any], request: Request) -> Any:
    cfg = request.app.state.agent_config
    if not cfg.enabled:
        return _err_response(503, "agent_disabled", "Endpoint agent receiver dinonaktifkan.")
    expected_key, _source = _resolve_active_key(request)
    if not expected_key:
        return _err_response(
            503,
            "enrollment_key_not_configured",
            "SIDAI_AGENT_ENROLLMENT_KEY belum dikonfigurasi di server.",
        )
    provided_key = str(body.get("enrollment_key") or "").strip()
    if not provided_key or not hmac.compare_digest(provided_key, expected_key):
        return _err_response(401, "invalid_enrollment_key", "Enrollment key tidak valid.")

    try:
        res = _get_store(request).register_device(
            body,
            existing_api_key=_extract_bearer(request),
            client_ip=_client_ip(request),
        )
    except AgentError as exc:
        return _err_response(exc.status_code, exc.code, str(exc))
    return _ok_envelope(res)


@agent_router.post("/api/agent/heartbeat")
def agent_heartbeat(body: dict[str, Any], request: Request) -> Any:
    cfg = request.app.state.agent_config
    if not cfg.enabled:
        return _err_response(503, "agent_disabled", "Endpoint agent receiver dinonaktifkan.")
    try:
        res = _get_store(request).record_heartbeat(_extract_bearer(request), body)
    except AgentError as exc:
        return _err_response(exc.status_code, exc.code, str(exc))
    binary = _resolve_agent_binary()
    if binary is not None:
        res["update"] = {
            "sha256": _file_sha256(binary),
            "download_url": "/agent/sidai-service.exe",
        }
    return _ok_envelope(res)


@agent_router.post("/api/agent/commands/result")
def agent_command_result(body: CommandResultIn, request: Request) -> Any:
    cfg = request.app.state.agent_config
    if not cfg.enabled:
        return _err_response(503, "agent_disabled", "Endpoint agent receiver dinonaktifkan.")
    try:
        res = _get_store(request).report_command_result(
            _extract_bearer(request),
            command_id=body.command_id,
            status=body.status,
            result=body.result,
        )
    except AgentError as exc:
        return _err_response(exc.status_code, exc.code, str(exc))
    return _ok_envelope(res)


# ---------------------------------------------------------------------------
# Dashboard Endpoints (/api/devices/* — protected by SIDAI Auth/RBAC middleware)
# ---------------------------------------------------------------------------

@agent_router.get("/api/devices/onboarding")
def devices_onboarding(request: Request) -> Response:
    require_admin(request)
    key, source = _resolve_active_key(request)
    server = _server_url(request)
    binary = _resolve_agent_binary()
    ps_cmd = f"irm {_ps_single_quote(f'{server}/agent/install.ps1?key={key}')} | iex"
    audit_event(request, "agent.onboarding_view", target="enrollment_key", detail=f"source={source}")
    return JSONResponse(
        content={
            "server_url": server,
            "enrollment_key": key,
            "source": source,
            "ps_command": ps_cmd,
            "binary_available": binary is not None,
            "binary_sha256": _file_sha256(binary) if binary is not None else "",
        },
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@agent_router.post("/api/devices/onboarding/rotate")
def devices_onboarding_rotate(request: Request) -> dict[str, Any]:
    require_admin(request)
    cfg = request.app.state.agent_config
    if (cfg.enrollment_key or "").strip():
        raise HTTPException(
            status_code=400,
            detail="Enrollment key dikunci oleh env SIDAI_AGENT_ENROLLMENT_KEY. Ubah di .env lalu restart container.",
        )
    new_key = _get_store(request).rotate_enrollment_key()
    audit_event(request, "agent.enrollment_rotate", target="enrollment_key", detail="Key enrollment dirotasi.")
    return {"rotated": True, "enrollment_key": new_key, "source": "auto"}


@agent_router.get("/api/devices/onboarding/config.json")
def devices_onboarding_config_download(request: Request) -> Response:
    require_admin(request)
    key, _source = _resolve_active_key(request)
    payload = {
        "server": _server_url(request),
        "enrollment_key": key,
        "api_key": "",
        "interval": 10,
        "log_level": "info",
        "uuid": "",
    }
    audit_event(request, "agent.config_download", target="config.json", detail="Unduh config.json siap pakai.")
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="config.json"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@agent_router.get("/api/devices/overview")
def devices_overview(request: Request) -> dict[str, Any]:
    return _get_store(request).get_overview()


@agent_router.get("/api/devices")
def devices_list(
    request: Request,
    q: str = Query(""),
    status: Literal["all", "online", "offline", "warn", "revoked"] = Query("all"),
    critical: Literal["all", "1"] = Query("all"),
) -> dict[str, Any]:
    items = _get_store(request).list_devices(q=q, status=status, critical=critical)
    return {"devices": items, "total": len(items)}


@agent_router.get("/api/devices/{device_id}")
def devices_detail(device_id: int, request: Request) -> dict[str, Any]:
    item = _get_store(request).get_device(device_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan.")
    return {"device": item}


@agent_router.get("/api/devices/{device_id}/metrics")
def devices_metrics(
    device_id: int,
    request: Request,
    hours: int = Query(24, ge=1, le=168),
) -> dict[str, Any]:
    store = _get_store(request)
    if store.get_device(device_id) is None:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan.")
    return {"metrics": store.get_metrics(device_id, hours=hours)}


@agent_router.patch("/api/devices/{device_id}")
def devices_patch(device_id: int, body: DevicePatchIn, request: Request) -> dict[str, Any]:
    updated = _get_store(request).update_device(
        device_id,
        display_label=body.display_label,
        room=body.room,
        is_critical=body.is_critical,
        operating_hours=body.operating_hours,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan.")
    audit_event(
        request,
        "agent.device_update",
        target=f"device:{device_id}",
        detail=f"label={updated['display_label']}, room={updated['room']}, critical={updated['is_critical']}",
    )
    return {"device": updated}


@agent_router.post("/api/devices/{device_id}/commands")
def devices_queue_command(device_id: int, body: DeviceCommandIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    payload = body.payload if isinstance(body.payload, dict) else {}
    if body.type == "kill_pid":
        raw_pid = payload.get("pid")
        if isinstance(raw_pid, bool) or not isinstance(raw_pid, int) or raw_pid <= 0:
            raise HTTPException(status_code=400, detail="Field payload.pid harus berupa bilangan bulat positif.")
        payload = {"pid": raw_pid, "exe": str(payload.get("exe") or "").strip()[:120]}
    try:
        cmd = _get_store(request).queue_command(
            device_id,
            command_type=body.type,
            payload=payload,
        )
    except AgentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if cmd["type"] == "capture_desktop":
        action = "agent.screen_view"
        detail = f"type=capture_desktop, command_id={cmd['id']}"
    elif cmd["type"] == "kill_pid":
        action = "agent.kill_pid"
        detail = f"pid={payload.get('pid')}, exe={payload.get('exe') or '-'}, command_id={cmd['id']}"
    elif cmd["type"] == "restart_pc":
        action = "agent.restart_pc"
        detail = f"type=restart_pc, command_id={cmd['id']}"
    else:
        action = "agent.command_queue"
        detail = f"type={cmd['type']}, command_id={cmd['id']}"
    audit_event(
        request,
        action,
        target=f"device:{device_id}",
        detail=detail,
    )
    return {"command": cmd}


@agent_router.post("/api/agent/screen/frame")
async def agent_screen_frame(request: Request) -> Any:
    cfg = request.app.state.agent_config
    if not cfg.enabled:
        return _err_response(503, "agent_disabled", "Endpoint agent receiver dinonaktifkan.")
    try:
        dev_id = _get_store(request).authenticate_device_id(_extract_bearer(request))
    except AgentError as exc:
        return _err_response(exc.status_code, exc.code, str(exc))
    raw = await request.body()
    if not raw or len(raw) > _MAX_SCREEN_FRAME_BYTES:
        return _err_response(400, "invalid_frame", "Ukuran frame JPEG tidak valid.")
    keep_streaming = _screen_relay.publish(dev_id, raw)
    return _ok_envelope({"stop": not keep_streaming})


@agent_router.get("/api/devices/{device_id}/screen.mjpeg")
async def devices_screen_mjpeg(device_id: int, request: Request) -> StreamingResponse:
    require_admin(request)
    store = _get_store(request)
    if store.get_device(device_id) is None:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan.")
    audit_event(request, "agent.screen_view", target=f"device:{device_id}", detail="stream=mjpeg")

    if _screen_relay.start_viewer(device_id):
        try:
            store.queue_command(device_id, command_type="stream_screen", payload={})
        except AgentError as exc:
            _screen_relay.stop_viewer(device_id)
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    async def _gen():
        last_seq = 0
        try:
            while not await request.is_disconnected():
                last_seq, frame = await asyncio.to_thread(
                    _screen_relay.wait_frame, device_id, last_seq, 1.0
                )
                if frame is not None:
                    yield (
                        b"--sidai\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n"
                        + frame + b"\r\n"
                    )
        finally:
            _screen_relay.stop_viewer(device_id)

    return StreamingResponse(
        _gen(),
        media_type="multipart/x-mixed-replace; boundary=sidai",
        headers={"Cache-Control": "no-store, no-cache", "X-Accel-Buffering": "no"},
    )


@agent_router.get("/api/devices/{device_id}/commands/{command_id}")
def devices_get_command(device_id: int, command_id: int, request: Request) -> dict[str, Any]:
    cmd = _get_store(request).get_command(device_id, command_id)
    if cmd is None:
        raise HTTPException(status_code=404, detail="Command tidak ditemukan.")
    return {"command": cmd}


@agent_router.get("/api/devices/{device_id}/commands")
def devices_list_commands(
    device_id: int,
    request: Request,
    limit: int = Query(30, ge=1, le=100),
) -> dict[str, Any]:
    return {"commands": _get_store(request).list_commands(device_id, limit=limit)}


@agent_router.post("/api/devices/{device_id}/restore")
def devices_restore(device_id: int, request: Request) -> dict[str, Any]:
    require_admin(request)
    ok = _get_store(request).restore_device(device_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan atau tidak sedang dicabut.")
    audit_event(request, "agent.device_restore", target=f"device:{device_id}", detail="Memulihkan akses perangkat.")
    return {"restored": True, "device_id": device_id}


@agent_router.delete("/api/devices/{device_id}")
def devices_revoke(device_id: int, request: Request, hard: bool = Query(False)) -> dict[str, Any]:
    require_admin(request)
    store = _get_store(request)
    if hard:
        ok = store.delete_device_permanent(device_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan.")
        audit_event(request, "agent.device_delete_permanent", target=f"device:{device_id}", detail="Menghapus permanen perangkat.")
        return {"deleted": True, "device_id": device_id}
    ok = store.revoke_device(device_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Perangkat tidak ditemukan atau sudah dicabut.")
    audit_event(
        request,
        "agent.device_revoke",
        target=f"device:{device_id}",
        detail="Mencabut akses perangkat endpoint agent.",
    )
    return {"revoked": True, "device_id": device_id}
