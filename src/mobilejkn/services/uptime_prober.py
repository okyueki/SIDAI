"""Async TCP & HTTP prober for Uptime Monitor."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import inspect
import time
from typing import Any
from urllib.parse import urlparse

import aiohttp

from mobilejkn.services.uptime_state import UptimeStateStore, _parse_iso


def parse_tcp_target(raw: str) -> tuple[str, int]:
    """Parse ``host:port`` or ``tcp://host:port`` into ``(host, port)``."""
    cleaned = raw.strip()
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if not parsed.hostname or parsed.port is None:
            raise ValueError(f"Invalid TCP target: {raw!r}")
        return parsed.hostname, int(parsed.port)
    if cleaned.startswith("[") and "]:" in cleaned:
        host_part, port_part = cleaned[1:].split("]:", 1)
        return host_part, int(port_part)
    if ":" not in cleaned:
        raise ValueError(f"TCP target must be host:port, got {raw!r}")
    host_part, port_part = cleaned.rsplit(":", 1)
    host = host_part.strip()
    port = int(port_part.strip())
    if not host or not (1 <= port <= 65535):
        raise ValueError(f"Invalid TCP host/port in {raw!r}")
    return host, port


async def probe_tcp(host: str, port: int, timeout_seconds: float) -> tuple[bool, float, str | None]:
    """Measure TCP handshake latency and reachability."""
    started = time.perf_counter()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=max(0.5, float(timeout_seconds)),
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        _ = reader
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return True, elapsed_ms, None
    except asyncio.TimeoutError:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return False, elapsed_ms, f"TCP timeout after {timeout_seconds}s"
    except OSError as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return False, elapsed_ms, str(exc) or exc.__class__.__name__


async def probe_http(
    session: aiohttp.ClientSession,
    url: str,
    timeout_seconds: float,
) -> tuple[bool, float, str | None]:
    """Measure HTTP endpoint reachability (status < 500 treated as reachable/UP)."""
    normalized = url.strip()
    if "://" not in normalized:
        normalized = f"http://{normalized}"
    started = time.perf_counter()
    timeout = aiohttp.ClientTimeout(total=max(0.5, float(timeout_seconds)))
    try:
        async with session.get(normalized, timeout=timeout, ssl=False, allow_redirects=True) as resp:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if resp.status < 500:
                return True, elapsed_ms, None
            return False, elapsed_ms, f"HTTP {resp.status}"
    except asyncio.TimeoutError:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return False, elapsed_ms, f"HTTP timeout after {timeout_seconds}s"
    except aiohttp.ClientError as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return False, elapsed_ms, str(exc) or exc.__class__.__name__


async def probe_target(
    target: dict[str, Any],
    session: aiohttp.ClientSession,
) -> tuple[bool, float, str | None]:
    """Probe one target dict (``tcp`` or ``http``)."""
    kind = str(target.get("kind", "http")).strip().lower()
    timeout_s = float(target.get("timeout_seconds", 5))
    raw_target = str(target.get("target", ""))
    if kind == "tcp":
        try:
            host, port = parse_tcp_target(raw_target)
        except ValueError as exc:
            return False, 0.0, str(exc)
        return await probe_tcp(host, port, timeout_s)
    return await probe_http(session, raw_target, timeout_s)


async def run_probe_cycle(
    store: UptimeStateStore,
    *,
    targets: list[dict[str, Any]] | None = None,
    session: aiohttp.ClientSession | None = None,
    on_transition: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    max_concurrency: int = 10,
    due_only: bool = False,
) -> list[dict[str, Any]]:
    """Probe enabled targets in parallel and record transitions without noisy UP logs."""
    active_targets = (
        targets
        if targets is not None
        else store.list_targets(enabled_only=True)
    )
    if due_only and active_targets:
        now = datetime.now(timezone.utc)
        due_targets: list[dict[str, Any]] = []
        for item in active_targets:
            last_dt = _parse_iso(item.get("last_checked_at"))
            interval = max(10, int(item.get("interval_seconds", 60)))
            if last_dt is None or (now - last_dt).total_seconds() >= interval:
                due_targets.append(item)
        active_targets = due_targets
    if not active_targets:
        return []

    semaphore = asyncio.Semaphore(max(1, int(max_concurrency)))
    owns_session = session is None
    client_session = session or aiohttp.ClientSession()
    transitions: list[dict[str, Any]] = []

    async def _check_one(item: dict[str, Any]) -> None:
        async with semaphore:
            ok, latency_ms, err = await probe_target(item, client_session)
            transition = store.record_probe_result(
                item["id"],
                ok=ok,
                latency_ms=latency_ms,
                error=err,
            )
            if transition is not None:
                transitions.append(transition)
                if on_transition is not None:
                    res = on_transition(transition)
                    if inspect.isawaitable(res):
                        await res

    try:
        await asyncio.gather(*(_check_one(t) for t in active_targets))
    finally:
        if owns_session:
            await client_session.close()

    return transitions
