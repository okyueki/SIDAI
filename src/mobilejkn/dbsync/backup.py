"""Streaming MySQL/MariaDB SQL backup via mysqldump/mariadb-dump or PyMySQL SSCursor fallback."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any

import pymysql
from pymysql.cursors import SSCursor

from mobilejkn.dbsync.connector import clean_conn, connect, q
from mobilejkn.dbsync.schema_diff import get_create_table, get_tables


def safe_filename(name: str) -> str:
    """Sanitize a database name for ``Content-Disposition`` filenames."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "db"


def has_dump_binary(which_fn: Callable[[str], str | None] = shutil.which) -> bool:
    """Return True if ``mysqldump`` or ``mariadb-dump`` is available on ``PATH``."""
    return bool(which_fn("mysqldump") or which_fn("mariadb-dump"))


def _stream_file_then_delete(path: str, chunk: int = 1 << 20) -> Iterator[bytes]:
    try:
        with open(path, "rb") as fh:
            while data := fh.read(chunk):
                yield data
    finally:
        with suppress(OSError):
            os.remove(path)


def python_dump(
    info: dict[str, Any] | Any,
    *,
    include_data: bool = True,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> Iterator[str]:
    """Streaming Python SQL dump fallback using ``SSCursor`` (tables + data only)."""
    conn = connect(info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)
    try:
        yield "-- Backup DB Sync (fallback pymysql: HANYA TABEL - tanpa view/trigger/routine/event)\n"
        yield f"-- Database: {info.get('database')}\n-- Waktu: {datetime.now().isoformat(timespec='seconds')}\n"
        yield "SET NAMES utf8mb4;\nSET FOREIGN_KEY_CHECKS=0;\nSET UNIQUE_CHECKS=0;\nSET SQL_MODE='NO_AUTO_VALUE_ON_ZERO';\n\n"

        for table in get_tables(conn):
            try:
                yield f"DROP TABLE IF EXISTS {q(table)};\n{get_create_table(conn, table)};\n\n"
                if include_data:
                    with conn.cursor(SSCursor) as cur:
                        cur.execute(f"SELECT * FROM {q(table)}")
                        cols = ", ".join(q(d[0]) for d in (cur.description or ()))
                        batch: list[str] = []
                        for row in cur:
                            batch.append("(" + ", ".join(conn.escape(v) for v in row) + ")")
                            if len(batch) >= 200:
                                yield f"INSERT INTO {q(table)} ({cols}) VALUES\n" + ",\n".join(batch) + ";\n"
                                batch = []
                        if batch:
                            yield f"INSERT INTO {q(table)} ({cols}) VALUES\n" + ",\n".join(batch) + ";\n"
                        yield "\n"
            except Exception as exc:
                yield f"-- !!! ERROR tabel {table}: {str(exc)[:300]!r} - BACKUP TIDAK LENGKAP\n"

        yield "SET FOREIGN_KEY_CHECKS=1;\nSET UNIQUE_CHECKS=1;\n-- Dump completed\n"
    finally:
        conn.close()


def create_backup_stream(
    conn_info: dict[str, Any] | Any,
    *,
    include_data: bool = True,
    timeout_seconds: int = 3600,
    allowed_hosts: set[str] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> tuple[Iterator[bytes], str, dict[str, str]]:
    """Create a streaming SQL backup iterator, method name, and HTTP response headers."""
    cleaned = clean_conn(conn_info, allowed_hosts=allowed_hosts)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"backup_{safe_filename(str(cleaned['database']))}_{stamp}.sql"
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
    }

    dump_bin = which_fn("mysqldump") or which_fn("mariadb-dump")
    mysqldump_error: str | None = None
    if dump_bin:
        fd, temp_path = tempfile.mkstemp(prefix="dbsync_", suffix=".sql")
        os.close(fd)
        with suppress(OSError):
            os.chmod(temp_path, 0o600)
        base_cmd = [
            dump_bin,
            f"--host={cleaned['host']}",
            f"--port={cleaned['port']}",
            f"--user={cleaned['user']}",
            "--protocol=TCP",
            "--single-transaction",
            "--quick",
            "--routines",
            "--triggers",
            "--events",
            "--hex-blob",
            "--default-character-set=utf8mb4",
            f"--result-file={temp_path}",
        ]
        if not include_data:
            base_cmd.append("--no-data")
        flags = ["--set-gtid-purged=OFF", "--column-statistics=0"]
        env = dict(os.environ, MYSQL_PWD=cleaned["password"]) if cleaned["password"] else dict(os.environ)
        env.pop("MYSQL_HOST", None)
        proc = None
        for _ in range(3):
            proc = subprocess.run(
                base_cmd + flags + ["--", str(cleaned["database"])],
                capture_output=True,
                env=env,
                timeout=max(1, int(timeout_seconds)),
            )
            if proc.returncode == 0:
                break
            err = (proc.stderr or b"").decode("utf-8", "replace")
            dropped = False
            for flag in list(flags):
                if flag.split("=")[0].lstrip("-") in err:
                    flags.remove(flag)
                    dropped = True
            if not dropped:
                break
        if proc is not None and proc.returncode == 0:
            headers["X-Backup-Method"] = "mysqldump"
            return _stream_file_then_delete(temp_path), "mysqldump", headers
        mysqldump_error = (proc.stderr or b"").decode("utf-8", "replace")[:300] if proc else "gagal"
        with suppress(OSError):
            os.remove(temp_path)

    # Validate connection before starting streaming response so errors return JSON HTTP errors.
    connect(conn_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn).close()
    headers["X-Backup-Method"] = "pymysql-fallback"
    if mysqldump_error:
        headers["X-Backup-Note"] = re.sub(r"[^\x20-\x7e]", " ", mysqldump_error)[:200]

    def _byte_stream() -> Iterator[bytes]:
        for text_chunk in python_dump(
            conn_info,
            include_data=include_data,
            allowed_hosts=allowed_hosts,
            connect_fn=connect_fn,
        ):
            yield text_chunk.encode("utf-8")

    return _byte_stream(), "pymysql-fallback", headers
