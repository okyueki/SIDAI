"""FastAPI routes for DB Sync & Backup (/api/db-sync/*)."""

from __future__ import annotations

from collections.abc import Callable
import subprocess
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
import pymysql

from mobilejkn.config import DbSyncConfig
from mobilejkn.web.auth_routes import audit_event
from mobilejkn.dbsync import (
    DbSyncValidationError,
    SQLGuardError,
    compare_schemas,
    create_backup_stream,
    execute_ddl_script,
    fetch_table_detail,
    get_data_overview,
    has_dump_binary,
    list_databases,
    parse_allowed_hosts,
    preview_data_diff,
    run_data_sync,
)

dbsync_router = APIRouter(prefix="/api/db-sync", tags=["db-sync"])

_T = TypeVar("_T")


class DbConnIn(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = Field(min_length=1, max_length=128)
    password: str = ""
    database: str | None = None


class DbCompareIn(BaseModel):
    source: DbConnIn
    target: DbConnIn
    include_row_count: bool = False
    include_indexes: bool = True
    include_fks: bool = True


class DbTableDetailIn(BaseModel):
    source: DbConnIn | None = None
    target: DbConnIn | None = None
    side: Literal["source", "target"] = "target"
    table: str = Field(min_length=1)


class DbDataOverviewIn(BaseModel):
    source: DbConnIn
    target: DbConnIn
    exact: bool = False
    tables: list[str] | None = None


class DbDataDiffIn(BaseModel):
    source: DbConnIn
    target: DbConnIn
    table: str = Field(min_length=1)
    max_rows: int = Field(default=500, ge=1, le=20000)


class DbBackupIn(BaseModel):
    conn: DbConnIn
    include_data: bool = True
    structure_only: bool = False


class DbExecuteDdlIn(BaseModel):
    target: DbConnIn
    sql: str = Field(min_length=1)
    safe_mode: bool = True
    confirm_database: str = ""


class DbDataSyncIn(BaseModel):
    source: DbConnIn
    target: DbConnIn
    table: str = Field(min_length=1)
    max_rows: int = Field(default=500, ge=1, le=20000)
    dry_run: bool = False
    confirm_database: str = ""


def _get_dbsync_config(request: Request) -> DbSyncConfig:
    return request.app.state.runner.config.db_sync


def _require_enabled(cfg: Annotated[DbSyncConfig, Depends(_get_dbsync_config)]) -> DbSyncConfig:
    if not cfg.enabled:
        raise HTTPException(status_code=403, detail="Fitur DB Sync nonaktif (aktifkan db_sync.enabled di config/env).")
    return cfg


def _require_writable(cfg: Annotated[DbSyncConfig, Depends(_require_enabled)]) -> DbSyncConfig:
    if not cfg.allow_write:
        raise HTTPException(
            status_code=403,
            detail="Mode baca saja: penulisan DDL/data dinonaktifkan (aktifkan db_sync.allow_write di config/env).",
        )
    return cfg


EnabledCfg = Annotated[DbSyncConfig, Depends(_require_enabled)]
WritableCfg = Annotated[DbSyncConfig, Depends(_require_writable)]


def _run_guarded(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    try:
        return fn(*args, **kwargs)
    except (DbSyncValidationError, SQLGuardError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (pymysql.MySQLError, OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=502, detail=f"Kesalahan DB/Backup: {exc}") from exc


@dbsync_router.get("/status")
def dbsync_status(cfg: Annotated[DbSyncConfig, Depends(_get_dbsync_config)]) -> dict[str, Any]:
    return {
        "enabled": cfg.enabled,
        "allow_write": cfg.allow_write,
        "safe_mode": cfg.safe_mode,
        "allowed_db_hosts": cfg.allowed_db_hosts,
        "backup_timeout_seconds": cfg.backup_timeout_seconds,
        "has_mysqldump": has_dump_binary(),
    }


@dbsync_router.post("/list-databases")
def dbsync_list_databases(body: DbConnIn, cfg: EnabledCfg) -> dict[str, Any]:
    return _run_guarded(
        list_databases,
        body.model_dump(),
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )


@dbsync_router.post("/compare")
def dbsync_compare(body: DbCompareIn, cfg: EnabledCfg) -> dict[str, Any]:
    return _run_guarded(
        compare_schemas,
        body.source.model_dump(),
        body.target.model_dump(),
        include_row_count=body.include_row_count,
        include_indexes=body.include_indexes,
        include_fks=body.include_fks,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )


@dbsync_router.post("/table-detail")
def dbsync_table_detail(body: DbTableDetailIn, cfg: EnabledCfg) -> dict[str, Any]:
    conn = body.source if body.side == "source" else body.target
    if conn is None:
        raise HTTPException(status_code=400, detail=f"Koneksi {body.side} tidak disediakan")
    return _run_guarded(
        fetch_table_detail,
        conn.model_dump(),
        body.table,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )


@dbsync_router.post("/data-overview")
def dbsync_data_overview(body: DbDataOverviewIn, cfg: EnabledCfg) -> dict[str, Any]:
    return _run_guarded(
        get_data_overview,
        body.source.model_dump(),
        body.target.model_dump(),
        exact=body.exact,
        tables=body.tables,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )


@dbsync_router.post("/data-diff")
def dbsync_data_diff(body: DbDataDiffIn, cfg: EnabledCfg) -> dict[str, Any]:
    return _run_guarded(
        preview_data_diff,
        body.source.model_dump(),
        body.target.model_dump(),
        body.table,
        max_rows=body.max_rows,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )


@dbsync_router.post("/backup")
def dbsync_backup(body: DbBackupIn, request: Request, cfg: EnabledCfg) -> StreamingResponse:
    include_data = (not body.structure_only) and body.include_data
    stream, _method, headers = _run_guarded(
        create_backup_stream,
        body.conn.model_dump(),
        include_data=include_data,
        timeout_seconds=cfg.backup_timeout_seconds,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )
    audit_event(
        request,
        "dbsync.backup",
        target=f"{body.conn.host}/{body.conn.database}",
        detail=f"include_data={include_data}",
    )
    return StreamingResponse(stream, media_type="application/sql", headers=headers)


@dbsync_router.post("/execute-one")
def dbsync_execute_one(body: DbExecuteDdlIn, request: Request, cfg: WritableCfg) -> dict[str, Any]:
    effective_safe_mode = True if cfg.safe_mode else body.safe_mode
    result = _run_guarded(
        execute_ddl_script,
        body.target.model_dump(),
        body.sql,
        safe_mode=effective_safe_mode,
        confirm_database=body.confirm_database,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )
    audit_event(
        request,
        "dbsync.write",
        target=f"{body.target.host}/{body.target.database}",
        detail=f"execute-one (safe_mode={effective_safe_mode})",
    )
    return result


@dbsync_router.post("/data-sync")
def dbsync_data_sync(body: DbDataSyncIn, request: Request, cfg: WritableCfg) -> dict[str, Any]:
    result = _run_guarded(
        run_data_sync,
        body.source.model_dump(),
        body.target.model_dump(),
        body.table,
        max_rows=body.max_rows,
        dry_run=body.dry_run,
        confirm_database=body.confirm_database,
        allowed_hosts=parse_allowed_hosts(cfg.allowed_db_hosts),
    )
    audit_event(
        request,
        "dbsync.write",
        target=f"{body.target.host}/{body.target.database}.{body.table}",
        detail=f"data-sync (dry_run={body.dry_run}, max_rows={body.max_rows})",
    )
    return result
