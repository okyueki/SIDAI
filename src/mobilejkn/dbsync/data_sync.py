"""DDL script execution and INSERT-only primary-key data synchronization for DB Sync."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Any

import pymysql

from mobilejkn.dbsync.connector import DbSyncValidationError, clean_conn, connect, q
from mobilejkn.dbsync.schema_diff import (
    get_all_table_status,
    get_primary_key_columns,
    get_row_count,
    get_table_columns,
    get_tables,
    is_generated_column,
)
from mobilejkn.dbsync.sqlguard import prepare_script

KHANZA_RISKY_TABLES = frozenset(
    {
        "reg_periksa",
        "detail_periksa_lab",
        "detail_periksa_labpa",
        "detail_periksa_labmb",
        "detail_hasil_radiologi",
        "periksa_radiologi",
        "periksa_lab",
        "rawat_jl_dr",
        "rawat_jl_pr",
        "rawat_jl_drpr",
        "rawat_inap_dr",
        "rawat_inap_pr",
        "rawat_inap_drpr",
        "kamar_inap",
        "resep_obat",
        "resep_dokter",
        "detail_pemberian_obat",
        "detailjurnal",
        "tampjurnal",
        "billing",
        "nota_jalan",
        "nota_inap",
        "pembayaran_periksa",
        "tagihan_bpjs",
        "mlite_settings",
    }
)
RISKY_PREFIXES = ("detail_", "rawat_", "nota_", "resep_")


def _require_confirm_db(target_info: dict[str, Any] | Any, confirm_database: str, *, allowed_hosts: set[str] | None) -> None:
    expected = str(clean_conn(target_info, allowed_hosts=allowed_hosts)["database"])
    if str(confirm_database or "").strip() != expected:
        raise DbSyncValidationError(f"Konfirmasi nama database tujuan tidak cocok (wajib ketik '{expected}')")


def execute_ddl_script(
    target_info: dict[str, Any] | Any,
    sql: str,
    *,
    safe_mode: bool = True,
    confirm_database: str = "",
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Validate DDL script via ``sqlguard`` and execute it on the target database."""
    _require_confirm_db(target_info, confirm_database, allowed_hosts=allowed_hosts)
    plan = prepare_script(str(sql or ""), safe_mode=safe_mode)
    run_items = [item for item in plan if item["kind"] != "SET"]
    with closing(
        connect(
            target_info,
            writable=True,
            allowed_hosts=allowed_hosts,
            fk_checks=False,
            mode_add=("NO_AUTO_VALUE_ON_ZERO",),
            mode_remove=("NO_BACKSLASH_ESCAPES", "ANSI_QUOTES"),
            connect_fn=connect_fn,
        )
    ) as conn:
        conn.autocommit(True)
        with conn.cursor() as cur:
            for item in run_items:
                cur.execute(item["sql"])
    return {
        "success": True,
        "message": f"Berhasil dijalankan ({len(run_items)} statement)",
        "statements": len(run_items),
    }


def _norm_key(val: Any) -> Any:
    if isinstance(val, str):
        return val.casefold().rstrip(" ")
    if isinstance(val, (bytes, bytearray)):
        return bytes(val)
    return val


def _norm_tuple(values: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(_norm_key(v) for v in values)


def _in_clause(pk: list[str], count: int) -> str:
    if len(pk) == 1:
        return f"{q(pk[0])} IN ({','.join(['%s'] * count)})"
    one = "(" + ",".join(["%s"] * len(pk)) + ")"
    return f"({', '.join(q(c) for c in pk)}) IN ({','.join([one] * count)})"


def _flat(keys: list[tuple[Any, ...]]) -> list[Any]:
    return [val for key in keys for val in key]


def _data_columns(conn_s: Any, conn_t: Any, table: str) -> tuple[list[str], list[dict[str, str]]]:
    cols_s = get_table_columns(conn_s, table)
    cols_t = get_table_columns(conn_t, table)
    tgt_map = {c["Field"]: c for c in cols_t}
    used: list[str] = []
    skipped: list[dict[str, str]] = []
    for c in cols_s:
        field = str(c["Field"])
        if field not in tgt_map:
            skipped.append({"column": field, "reason": "tidak ada di Target"})
        elif is_generated_column(c) or is_generated_column(tgt_map[field]):
            skipped.append({"column": field, "reason": "kolom generated"})
        else:
            used.append(field)
    return used, skipped


def _scan_missing(
    conn_s: Any,
    conn_t: Any,
    table: str,
    pk: list[str],
    cols: list[str],
    max_rows: int,
    stats: dict[str, Any],
    *,
    scan_limit: int = 2_000_000,
    chunk: int = 1000,
) -> Iterator[list[tuple[Any, ...]]]:
    tq = q(table)
    pk_sql = ", ".join(q(c) for c in pk)
    col_sql = ", ".join(q(c) for c in cols)
    last: tuple[Any, ...] | None = None
    stats.update(scanned=0, found=0, truncated=False, scan_capped=False)

    while True:
        if last is None:
            where, params = "", []
        elif len(pk) == 1:
            where, params = f"WHERE {q(pk[0])} > %s", [last[0]]
        else:
            where, params = f"WHERE ({pk_sql}) > ({','.join(['%s'] * len(pk))})", list(last)

        with conn_s.cursor() as cur:
            cur.execute(f"SELECT {pk_sql} FROM {tq} {where} ORDER BY {pk_sql} LIMIT {int(chunk)}", params)
            keys = [tuple(r[c] for c in pk) for r in cur.fetchall()]
        if not keys:
            return

        stats["scanned"] += len(keys)
        with conn_t.cursor() as cur:
            cur.execute(f"SELECT {pk_sql} FROM {tq} WHERE {_in_clause(pk, len(keys))}", _flat(keys))
            present = {_norm_tuple(tuple(r[c] for c in pk)) for r in cur.fetchall()}

        missing = [k for k in keys if _norm_tuple(k) not in present]
        room = max_rows - stats["found"]
        if len(missing) > room:
            missing, stats["truncated"] = missing[:room], True

        if missing:
            with conn_s.cursor() as cur:
                cur.execute(
                    f"SELECT {col_sql} FROM {tq} WHERE {_in_clause(pk, len(missing))} ORDER BY {pk_sql}",
                    _flat(missing),
                )
                rows = [tuple(r[c] for c in cols) for r in cur.fetchall()]
            stats["found"] += len(rows)
            yield rows

        if stats["truncated"] or stats["found"] >= max_rows:
            stats["truncated"] = stats["truncated"] or len(keys) == chunk
            return
        if len(keys) < chunk:
            return
        if stats["scanned"] >= scan_limit:
            stats["scan_capped"] = True
            return
        last = keys[-1]


def _validate_data_params(table: str, max_rows: int) -> tuple[str, int]:
    clean_table = str(table or "").strip()
    if not clean_table:
        raise DbSyncValidationError("Nama tabel wajib diisi")
    clamped = max(1, min(int(max_rows or 500), 20000))
    return clean_table, clamped


def _prepare_table(conn_s: Any, conn_t: Any, table: str) -> tuple[list[str], list[str], list[dict[str, str]]]:
    if table not in get_tables(conn_s):
        raise DbSyncValidationError(f"Tabel `{table}` tidak ada di Source")
    if table not in get_tables(conn_t):
        raise DbSyncValidationError(f"Tabel `{table}` tidak ada di Target — sinkronkan struktur dulu")
    pk = get_primary_key_columns(conn_s, table)
    if not pk:
        raise DbSyncValidationError(f"Tabel `{table}` tidak punya PRIMARY KEY — data sync dilewati (aman).")
    cols, skipped = _data_columns(conn_s, conn_t, table)
    if not set(pk) <= set(cols):
        raise DbSyncValidationError(f"Kolom PRIMARY KEY `{table}` tidak lengkap di Target")
    return pk, cols, skipped


def _all_primary_keys(conn: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY TABLE_NAME, ORDINAL_POSITION"
        )
        for r in cur.fetchall():
            out.setdefault(r["TABLE_NAME"], []).append(r["COLUMN_NAME"])
    return out


def get_data_overview(
    src_info: dict[str, Any] | Any,
    tgt_info: dict[str, Any] | Any,
    *,
    exact: bool = False,
    tables: list[str] | None = None,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Compare row counts across common tables and mark risky Khanza transaction tables."""
    want = set(tables or [])
    with (
        closing(connect(src_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_s,
        closing(connect(tgt_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_t,
    ):
        common = sorted(set(get_tables(conn_s)) & set(get_tables(conn_t)))
        if want:
            common = [t for t in common if t in want]
        st_s, st_t = get_all_table_status(conn_s), get_all_table_status(conn_t)
        pks_s, pks_t = _all_primary_keys(conn_s), _all_primary_keys(conn_t)
        items: list[dict[str, Any]] = []
        for t in common:
            pk = pks_s.get(t) or pks_t.get(t) or []
            rc_s = get_row_count(conn_s, t) if exact else st_s.get(t, {}).get("TABLE_ROWS")
            rc_t = get_row_count(conn_t, t) if exact else st_t.get(t, {}).get("TABLE_ROWS")
            low = t.lower()
            items.append(
                {
                    "table": t,
                    "pk": pk,
                    "rows_source": rc_s,
                    "rows_target": rc_t,
                    "diff": (rc_s or 0) - (rc_t or 0),
                    "has_pk": bool(pk),
                    "approx": not exact,
                    "large": (rc_s or 0) > 10000 or (rc_t or 0) > 10000,
                    "risky": low in KHANZA_RISKY_TABLES or low.startswith(RISKY_PREFIXES),
                }
            )
    return {"success": True, "tables": items, "count": len(items), "approx": not exact}


def preview_data_diff(
    src_info: dict[str, Any] | Any,
    tgt_info: dict[str, Any] | Any,
    table: str,
    *,
    max_rows: int = 500,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Preview rows present in Source but missing from Target without modifying data."""
    clean_table, clamped = _validate_data_params(table, max_rows)
    with (
        closing(connect(src_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_s,
        closing(connect(tgt_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_t,
    ):
        pk, cols, skipped = _prepare_table(conn_s, conn_t, clean_table)
        stats: dict[str, Any] = {}
        preview: list[str] = []
        sample: list[dict[str, str]] = []
        col_sql = ", ".join(q(c) for c in cols)
        for rows in _scan_missing(conn_s, conn_t, clean_table, pk, cols, clamped, stats):
            for r in rows:
                if len(preview) < 50:
                    vals = ", ".join(conn_s.escape(v) for v in r)
                    preview.append(f"INSERT INTO {q(clean_table)} ({col_sql}) VALUES ({vals});")
                if len(sample) < 20:
                    sample.append({c: str(r[cols.index(c)]) for c in pk})
    return {
        "success": True,
        "table": clean_table,
        "pk": pk,
        "missing_count": stats.get("found", 0),
        "scanned_source": stats.get("scanned", 0),
        "inserts": preview,
        "sample_keys": sample,
        "truncated": stats.get("truncated", False),
        "scan_capped": stats.get("scan_capped", False),
        "skipped_columns": skipped,
    }


def run_data_sync(
    src_info: dict[str, Any] | Any,
    tgt_info: dict[str, Any] | Any,
    table: str,
    *,
    max_rows: int = 500,
    dry_run: bool = False,
    confirm_database: str = "",
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Insert missing rows from Source into Target using server-side parameterized ``INSERT``."""
    clean_table, clamped = _validate_data_params(table, max_rows)
    if not dry_run:
        _require_confirm_db(tgt_info, confirm_database, allowed_hosts=allowed_hosts)

    with (
        closing(connect(src_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_s,
        closing(
            connect(
                tgt_info,
                writable=not dry_run,
                allowed_hosts=allowed_hosts,
                mode_add=("NO_AUTO_VALUE_ON_ZERO",),
                connect_fn=connect_fn,
            )
        ) as conn_t,
    ):
        pk, cols, skipped = _prepare_table(conn_s, conn_t, clean_table)
        pk_indices = [(col, cols.index(col)) for col in pk]
        stats: dict[str, Any] = {}
        ok = 0
        dup = 0
        errors: list[dict[str, Any]] = []
        ins_sql = f"INSERT INTO {q(clean_table)} ({', '.join(q(c) for c in cols)}) VALUES ({','.join(['%s'] * len(cols))})"

        for rows in _scan_missing(conn_s, conn_t, clean_table, pk, cols, clamped, stats):
            if dry_run:
                ok += len(rows)
                continue
            try:
                with conn_t.cursor() as cur:
                    cur.executemany(ins_sql, rows)
                conn_t.commit()
                ok += len(rows)
            except pymysql.MySQLError:
                conn_t.rollback()
                for row in rows:
                    try:
                        with conn_t.cursor() as cur:
                            cur.execute(ins_sql, row)
                        conn_t.commit()
                        ok += 1
                    except pymysql.MySQLError as exc:
                        conn_t.rollback()
                        if exc.args and exc.args[0] == 1062:
                            dup += 1
                        else:
                            errors.append({"key": {col: str(row[idx]) for col, idx in pk_indices}, "message": str(exc)})

    err_count = len(errors)
    verb = "Pratinjau" if dry_run else "Data sync"
    return {
        "success": err_count == 0,
        "table": clean_table,
        "dry_run": dry_run,
        "message": f"{verb} `{clean_table}`: {'akan disisipkan' if dry_run else 'berhasil'} {ok}, duplikat dilewati {dup}, gagal {err_count}",
        "success_count": ok,
        "duplicate_count": dup,
        "error_count": err_count,
        "errors": errors[:50],
        "missing_count": stats.get("found", 0),
        "scanned_source": stats.get("scanned", 0),
        "truncated": stats.get("truncated", False),
        "scan_capped": stats.get("scan_capped", False),
        "skipped_columns": skipped,
    }
