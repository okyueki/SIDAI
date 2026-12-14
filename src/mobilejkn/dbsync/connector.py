"""MySQL/MariaDB connection validation and read-only session helpers for DB Sync."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
import re
from typing import Any

import pymysql
from pymysql.cursors import DictCursor

_HOST_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]{1,255}$")
_SYSTEM_DBS = frozenset({"information_schema", "mysql", "performance_schema", "sys"})


class DbSyncValidationError(ValueError):
    """Raised when DB Sync connection parameters or inputs fail validation."""


def q(name: Any) -> str:
    """Quote a MySQL identifier safely using escaped backticks."""
    return "`" + str(name).replace("`", "``") + "`"


def parse_allowed_hosts(raw: str) -> set[str] | None:
    """Parse comma-separated allowed DB hostnames into a lowercase set, or ``None`` if unrestricted."""
    hosts = {item.strip().lower() for item in (raw or "").split(",") if item.strip()}
    return hosts or None


def clean_conn(
    info: dict[str, Any] | Any,
    *,
    need_db: bool = True,
    allowed_hosts: set[str] | None = None,
) -> dict[str, Any]:
    """Validate and normalize MySQL connection parameters."""
    if not isinstance(info, dict):
        raise DbSyncValidationError("Data koneksi tidak valid")

    host = str(info.get("host") or "").strip()
    user = str(info.get("user") or "").strip()
    database = str(info.get("database") or "").strip()

    if not host:
        raise DbSyncValidationError("Host tidak boleh kosong")
    if host.startswith("-") or not _HOST_RE.match(host):
        raise DbSyncValidationError("Host mengandung karakter yang tidak diizinkan")
    if allowed_hosts and host.lower() not in allowed_hosts:
        raise DbSyncValidationError(f"Host '{host}' tidak ada di daftar allowed_db_hosts")

    try:
        raw_port = info.get("port")
        port = 3306 if raw_port is None or str(raw_port).strip() == "" else int(raw_port)
    except (TypeError, ValueError) as exc:
        raise DbSyncValidationError("Port harus angka") from exc
    if not 1 <= port <= 65535:
        raise DbSyncValidationError("Port di luar rentang")

    if not user or len(user) > 128 or re.search(r"[\x00-\x1f]", user):
        raise DbSyncValidationError("User tidak valid")

    if need_db:
        if not database:
            raise DbSyncValidationError("Nama database tidak boleh kosong")
        if len(database) > 64 or database.startswith("-") or re.search(r"[\x00-\x1f`]", database):
            raise DbSyncValidationError("Nama database tidak valid")

    return {
        "host": host,
        "port": port,
        "user": user,
        "password": str(info.get("password") or ""),
        "database": database if need_db else None,
    }


def connect(
    info: dict[str, Any] | Any,
    *,
    need_db: bool = True,
    writable: bool = False,
    allowed_hosts: set[str] | None = None,
    mode_add: tuple[str, ...] = (),
    mode_remove: tuple[str, ...] = (),
    fk_checks: bool = True,
    read_timeout: int = 180,
    write_timeout: int = 120,
    cursorclass: Any = DictCursor,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> Any:
    """Open a PyMySQL connection with read-only session protection by default."""
    cleaned = clean_conn(info, need_db=need_db, allowed_hosts=allowed_hosts)
    kwargs: dict[str, Any] = {
        "host": cleaned["host"],
        "port": cleaned["port"],
        "user": cleaned["user"],
        "password": cleaned["password"],
        "charset": "utf8mb4",
        "cursorclass": cursorclass,
        "connect_timeout": 10,
        "read_timeout": read_timeout,
        "write_timeout": write_timeout,
        "local_infile": False,
        "autocommit": False,
    }
    if need_db:
        kwargs["database"] = cleaned["database"]

    conn = connect_fn(**kwargs)
    try:
        with conn.cursor() as cur:
            if not writable:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
            if mode_add or mode_remove:
                cur.execute("SELECT @@sql_mode AS m")
                row = cur.fetchone() or {}
                raw_modes = str(row.get("m") or "")
                modes = [m for m in raw_modes.split(",") if m and m not in mode_remove]
                modes.extend(m for m in mode_add if m not in modes)
                cur.execute("SET SESSION sql_mode = %s", (",".join(modes),))
            if not fk_checks:
                cur.execute("SET FOREIGN_KEY_CHECKS=0")
    except Exception:
        conn.close()
        raise
    return conn


def list_databases(
    info: dict[str, Any] | Any,
    *,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """List databases and MySQL/MariaDB server version for a connection."""
    with closing(
        connect(
            info,
            need_db=False,
            read_timeout=30,
            allowed_hosts=allowed_hosts,
            connect_fn=connect_fn,
        )
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW DATABASES")
            rows = cur.fetchall()
            key = next(iter(rows[0].keys())) if rows else "Database"
            dbs = sorted(str(r[key]) for r in rows)
            cur.execute("SELECT VERSION() AS v")
            ver_row = cur.fetchone() or {}
            ver = str(ver_row.get("v") or "")

    user_dbs = [d for d in dbs if d not in _SYSTEM_DBS]
    ordered = user_dbs + [d for d in dbs if d in _SYSTEM_DBS]
    return {
        "success": True,
        "databases": ordered,
        "user_databases": user_dbs,
        "version": ver,
        "message": f"Ditemukan {len(user_dbs)} database (total {len(ordered)}). MySQL {ver}",
    }
