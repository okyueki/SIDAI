"""MySQL/MariaDB schema introspection, diffing, and DDL SQL generation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from datetime import datetime
import re
from typing import Any

import pymysql

from mobilejkn.dbsync.connector import DbSyncValidationError, clean_conn, connect, q
from mobilejkn.dbsync.sqlguard import classify, unwrap_executable_comments

_TS_FUNC = re.compile(r"^(?:current_timestamp|now|localtime|localtimestamp)(?:[ \t]{0,10}\([ \t]{0,10}(\d{0,4})[ \t]{0,10}\))?$", re.I)
_INT_WIDTH = re.compile(r"\b(tinyint|smallint|mediumint|int|integer|bigint)\((\d+)\)", re.I)
_NUMERIC_BASES = frozenset(
    {
        "tinyint",
        "smallint",
        "mediumint",
        "int",
        "integer",
        "bigint",
        "decimal",
        "numeric",
        "dec",
        "fixed",
        "float",
        "double",
        "real",
        "year",
        "bit",
        "bool",
        "boolean",
    }
)
_STRING_TYPE = re.compile(r"^(char|varchar|tinytext|text|mediumtext|longtext|enum|set)\b", re.I)
_NUM_LITERAL = re.compile(r"^-?\d+(\.\d+)?([eE][+-]?\d+)?$")
_SAFE_WORD = re.compile(r"^[A-Za-z0-9_]+$")
_AUTO_INC_OPT = re.compile(r"(?<!\S)AUTO_INCREMENT=\d+", re.I)


def _first_value_list(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return []
    keys = [k for k in rows[0] if k.lower().startswith("tables_in_")]
    key = keys[0] if keys else next(iter(rows[0]))
    return sorted(str(r[key]) for r in rows)


def get_tables(conn: Any) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'")
        return _first_value_list(cur.fetchall())


def get_views(conn: Any) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SHOW FULL TABLES WHERE Table_type = 'VIEW'")
        return _first_value_list(cur.fetchall())


def is_generated_column(col: dict[str, Any]) -> bool:
    extra = str(col.get("Extra") or "").lower()
    return "generated" in extra or "persistent" in extra


def get_table_columns(conn: Any, table: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(f"SHOW FULL COLUMNS FROM {q(table)}")
        cols: list[dict[str, Any]] = cur.fetchall()
        if any(is_generated_column(c) for c in cols):
            try:
                cur.execute(
                    "SELECT COLUMN_NAME, GENERATION_EXPRESSION FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
                    (table,),
                )
                expr = {r["COLUMN_NAME"]: r["GENERATION_EXPRESSION"] for r in cur.fetchall()}
                for c in cols:
                    if is_generated_column(c):
                        c["GenExpr"] = expr.get(c["Field"])
            except pymysql.MySQLError:
                pass
        return cols


def get_table_indexes(conn: Any, table: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(f"SHOW INDEX FROM {q(table)}")
        rows = cur.fetchall()
    indexes: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = r["Key_name"]
        ix = indexes.setdefault(
            name,
            {
                "name": name,
                "unique": not r["Non_unique"],
                "type": str(r.get("Index_type") or "").upper(),
                "columns": [],
            },
        )
        ix["columns"].append(
            {
                "column": r["Column_name"],
                "seq": r["Seq_in_index"],
                "collation": r.get("Collation"),
                "sub_part": r.get("Sub_part"),
            }
        )
    return list(indexes.values())


def get_create_table(conn: Any, table: str) -> str:
    with conn.cursor() as cur:
        cur.execute(f"SHOW CREATE TABLE {q(table)}")
        row = cur.fetchone() or {}
        for k, v in row.items():
            if "create" in k.lower() and "table" in k.lower():
                return str(v)
        values = list(row.values())
        return str(values[1]) if len(values) > 1 else ""


def _row_format(create_options: Any) -> str:
    m = re.search(r"row_format=(\w+)", str(create_options or ""), re.I)
    return m.group(1).upper() if m else ""


def get_all_table_status(conn: Any) -> dict[str, dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT TABLE_NAME, ENGINE, TABLE_COLLATION, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, "
            "AUTO_INCREMENT, CREATE_OPTIONS, TABLE_COMMENT "
            "FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
        )
        return {r["TABLE_NAME"]: r for r in cur.fetchall()}


def _fk_rule(rule: Any) -> str:
    val = str(rule or "RESTRICT").upper()
    return "RESTRICT" if val == "NO ACTION" else val


def get_foreign_keys(conn: Any) -> dict[str, list[dict[str, Any]]]:
    sql = (
        "SELECT k.TABLE_NAME, k.CONSTRAINT_NAME, k.COLUMN_NAME, k.ORDINAL_POSITION, "
        "k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.UPDATE_RULE, r.DELETE_RULE "
        "FROM information_schema.KEY_COLUMN_USAGE k "
        "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
        "  ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
        "  AND r.TABLE_NAME = k.TABLE_NAME "
        "WHERE k.TABLE_SCHEMA = DATABASE() AND k.REFERENCED_TABLE_NAME IS NOT NULL "
        "AND k.REFERENCED_TABLE_SCHEMA = DATABASE() "
        "ORDER BY k.TABLE_NAME, k.CONSTRAINT_NAME, k.ORDINAL_POSITION"
    )
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
    except pymysql.MySQLError:
        return out
    tmp: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["TABLE_NAME"], r["CONSTRAINT_NAME"])
        fk = tmp.setdefault(
            key,
            {
                "name": r["CONSTRAINT_NAME"],
                "columns": [],
                "ref_table": r["REFERENCED_TABLE_NAME"],
                "ref_columns": [],
                "on_update": _fk_rule(r["UPDATE_RULE"]),
                "on_delete": _fk_rule(r["DELETE_RULE"]),
            },
        )
        fk["columns"].append(r["COLUMN_NAME"])
        fk["ref_columns"].append(r["REFERENCED_COLUMN_NAME"])
    for (table, _), fk in tmp.items():
        out.setdefault(table, []).append(fk)
    return out


def get_view_definitions(conn: Any, db_name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT TABLE_NAME, VIEW_DEFINITION FROM information_schema.VIEWS WHERE TABLE_SCHEMA = DATABASE()")
            for r in cur.fetchall():
                defn = str(r.get("VIEW_DEFINITION") or "").replace(f"`{db_name}`.", "")
                out[r["TABLE_NAME"]] = re.sub(r"\s+", " ", defn).strip().lower()
    except pymysql.MySQLError:
        pass
    return out


def get_row_count(conn: Any, table: str) -> int | None:
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM {q(table)}")
            row = cur.fetchone() or {}
            return int(row["cnt"])
    except pymysql.MySQLError:
        return None


def get_primary_key_columns(conn: Any, table: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(f"SHOW KEYS FROM {q(table)} WHERE Key_name = 'PRIMARY'")
        rows = cur.fetchall()
    return [r["Column_name"] for r in sorted(rows, key=lambda x: x.get("Seq_in_index") or 0)]


def normalize_default(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    m = _TS_FUNC.match(s)
    if m:
        return "CURRENT_TIMESTAMP" + (f"({m.group(2)})" if m.group(2) else "")
    return s


def normalize_type(t: Any) -> str:
    """Strip MySQL 8.0.19+ integer display widths (preserving ``tinyint(1)``)."""
    text = str(t or "").lower().strip()
    return _INT_WIDTH.sub(
        lambda m: m.group(0) if (m.group(1) == "tinyint" and m.group(2) == "1") else m.group(1),
        text,
    )


def normalize_extra(extra: Any) -> str:
    e = str(extra or "").lower().replace("default_generated", "")
    e = re.sub(r"current_timestamp\(\s*\)", "current_timestamp", e)
    return re.sub(r"\s+", " ", e).strip()


def compare_columns(cols_a: list[dict[str, Any]], cols_b: list[dict[str, Any]]) -> dict[str, Any]:
    dict_a = {c["Field"]: c for c in cols_a}
    dict_b = {c["Field"]: c for c in cols_b}
    only_a = [c["Field"] for c in cols_a if c["Field"] not in dict_b]
    only_b = [c["Field"] for c in cols_b if c["Field"] not in dict_a]
    modified: list[dict[str, Any]] = []
    for col in [c["Field"] for c in cols_a if c["Field"] in dict_b]:
        a, b = dict_a[col], dict_b[col]
        diffs: list[dict[str, Any]] = []
        checks = (
            ("Type", a.get("Type"), b.get("Type"), normalize_type(a.get("Type")), normalize_type(b.get("Type"))),
            ("Null", a.get("Null"), b.get("Null"), a.get("Null") or "", b.get("Null") or ""),
            ("Default", a.get("Default"), b.get("Default"), normalize_default(a.get("Default")), normalize_default(b.get("Default"))),
            ("Extra", a.get("Extra"), b.get("Extra"), normalize_extra(a.get("Extra")), normalize_extra(b.get("Extra"))),
            ("Collation", a.get("Collation"), b.get("Collation"), a.get("Collation") or "", b.get("Collation") or ""),
            ("Comment", a.get("Comment"), b.get("Comment"), a.get("Comment") or "", b.get("Comment") or ""),
            (
                "Generation",
                a.get("GenExpr"),
                b.get("GenExpr"),
                re.sub(r"\s+", "", str(a.get("GenExpr") or "")),
                re.sub(r"\s+", "", str(b.get("GenExpr") or "")),
            ),
        )
        for prop, va, vb, na, nb in checks:
            if na != nb:
                diffs.append({"property": prop, "source": va, "target": vb})
        if diffs:
            modified.append({"column": col, "differences": diffs})
    return {"only_in_source": only_a, "only_in_target": only_b, "modified": modified}


def _ix_signature(ix: dict[str, Any]) -> list[tuple[Any, Any]]:
    return [
        (c["column"], c.get("sub_part"))
        for c in sorted(ix.get("columns") or [], key=lambda x: x.get("seq") or 0)
    ]


def compare_indexes(idx_a: list[dict[str, Any]], idx_b: list[dict[str, Any]]) -> dict[str, Any]:
    dict_a = {i["name"]: i for i in idx_a}
    dict_b = {i["name"]: i for i in idx_b}
    only_a = [i["name"] for i in idx_a if i["name"] not in dict_b]
    only_b = [i["name"] for i in idx_b if i["name"] not in dict_a]
    modified: list[dict[str, Any]] = []
    for name in [i["name"] for i in idx_a if i["name"] in dict_b]:
        a, b = dict_a[name], dict_b[name]
        diffs: list[dict[str, Any]] = []
        if bool(a.get("unique")) != bool(b.get("unique")):
            diffs.append({"property": "unique", "source": a.get("unique"), "target": b.get("unique")})
        sa, sb = _ix_signature(a), _ix_signature(b)
        if sa != sb:
            fmt = lambda seq: [f"{c}({p})" if p else c for c, p in seq]
            diffs.append({"property": "columns", "source": fmt(sa), "target": fmt(sb)})
        ta = a.get("type") if a.get("type") in ("FULLTEXT", "SPATIAL") else "BTREE/HASH"
        tb = b.get("type") if b.get("type") in ("FULLTEXT", "SPATIAL") else "BTREE/HASH"
        if ta != tb:
            diffs.append({"property": "type", "source": a.get("type"), "target": b.get("type")})
        if diffs:
            modified.append({"index": name, "differences": diffs})
    return {"only_in_source": only_a, "only_in_target": only_b, "modified": modified}


def _fk_sig(fk: dict[str, Any]) -> tuple[Any, ...]:
    return (tuple(fk["columns"]), fk["ref_table"], tuple(fk["ref_columns"]), fk["on_update"], fk["on_delete"])


def compare_fks(fk_a: list[dict[str, Any]], fk_b: list[dict[str, Any]]) -> dict[str, Any]:
    sa = {_fk_sig(f): f for f in fk_a}
    sb = {_fk_sig(f): f for f in fk_b}
    return {
        "only_in_source": [f for k, f in sa.items() if k not in sb],
        "only_in_target": [f for k, f in sb.items() if k not in sa],
    }


def sql_str(val: Any) -> str:
    text = str(val)
    for src_ch, esc_ch in (("\\", "\\\\"), ("'", "''"), ("\x00", "\\0"), ("\n", "\\n"), ("\r", "\\r"), ("\x1a", "\\Z")):
        text = text.replace(src_ch, esc_ch)
    return f"'{text}'"


def col_to_definition(col: dict[str, Any]) -> str | None:
    extra = str(col.get("Extra") or "")
    ctype = str(col.get("Type") or "")
    if is_generated_column(col):
        expr = str(col.get("GenExpr") or "").strip()
        if not expr:
            return None
        kind = "STORED" if ("stored" in extra.lower() or "persistent" in extra.lower()) else "VIRTUAL"
        parts = [q(col["Field"]), ctype]
        if col.get("Collation") and _STRING_TYPE.match(ctype):
            parts.append(f"COLLATE {col['Collation']}")
        parts.append(f"GENERATED ALWAYS AS ({expr}) {kind}")
        if col.get("Null") == "NO":
            parts.append("NOT NULL")
        if col.get("Comment"):
            parts.append(f"COMMENT {sql_str(col['Comment'])}")
        return " ".join(parts)

    base_match = re.match(r"[a-z]+", ctype.lower())
    base = base_match.group(0) if base_match else ""
    parts = [q(col["Field"]), ctype]
    if col.get("Collation") and _STRING_TYPE.match(ctype):
        parts.append(f"COLLATE {col['Collation']}")
    parts.append("NOT NULL" if col.get("Null") == "NO" else "NULL")

    default = col.get("Default")
    auto = "auto_increment" in extra.lower()
    if default is not None:
        d = str(default)
        m = _TS_FUNC.match(d.strip())
        if m:
            parts.append("DEFAULT CURRENT_TIMESTAMP" + (f"({m.group(2)})" if m.group(2) else ""))
        elif base in _NUMERIC_BASES and (_NUM_LITERAL.match(d) or re.fullmatch(r"b'[01]+'", d)):
            parts.append(f"DEFAULT {d}")
        else:
            parts.append(f"DEFAULT {sql_str(d)}")
    elif col.get("Null") == "YES" and not auto:
        parts.append("DEFAULT NULL")

    if auto:
        parts.append("AUTO_INCREMENT")
    m = re.search(r"on update (current_timestamp)(?:\(\s*(\d*)\s*\))?", extra, re.I)
    if m:
        parts.append("ON UPDATE CURRENT_TIMESTAMP" + (f"({m.group(2)})" if m.group(2) else ""))
    if col.get("Comment"):
        parts.append(f"COMMENT {sql_str(col['Comment'])}")
    return " ".join(parts)


def _ix_cols_sql(ix: dict[str, Any]) -> str | None:
    out: list[str] = []
    for c in sorted(ix.get("columns") or [], key=lambda x: x.get("seq") or 0):
        if not c.get("column"):
            return None
        s = q(c["column"])
        if c.get("sub_part"):
            s += f"({int(c['sub_part'])})"
        if c.get("collation") == "D":
            s += " DESC"
        out.append(s)
    return ", ".join(out)


def index_add_clause(ix: dict[str, Any]) -> str | None:
    cols = _ix_cols_sql(ix)
    if cols is None:
        return None
    name = str(ix.get("name") or "idx")
    itype = str(ix.get("type") or "").upper()
    if name.upper() == "PRIMARY":
        return f"ADD PRIMARY KEY ({cols})"
    if itype in ("FULLTEXT", "SPATIAL"):
        return f"ADD {itype} INDEX {q(name)} ({cols})"
    uniq = "UNIQUE " if ix.get("unique") else ""
    using = " USING HASH" if itype == "HASH" else ""
    return f"ADD {uniq}INDEX {q(name)} ({cols}){using}"


def fk_add_clause(fk: dict[str, Any], taken_names: set[str]) -> str:
    name = str(fk["name"])
    cons = f"CONSTRAINT {q(name)} " if name not in taken_names else ""
    s = (
        f"ADD {cons}FOREIGN KEY ({', '.join(q(c) for c in fk['columns'])}) "
        f"REFERENCES {q(fk['ref_table'])} ({', '.join(q(c) for c in fk['ref_columns'])})"
    )
    if fk["on_delete"] != "RESTRICT":
        s += f" ON DELETE {fk['on_delete']}"
    if fk["on_update"] != "RESTRICT":
        s += f" ON UPDATE {fk['on_update']}"
    return s


def _stmt(table: str, kind: str, sql: str) -> dict[str, Any]:
    return {"table": table, "kind": kind, "sql": sql, "manual": False, "additive": classify(sql)}


def _manual(table: str, text: str) -> dict[str, Any]:
    return {"table": table, "kind": "MANUAL", "sql": "-- " + text.replace("\n", "\n-- "), "manual": True, "additive": False}


def generate_alter_items(
    table: str,
    ref_cols: list[dict[str, Any]],
    dst_cols: list[dict[str, Any]],
    only_ref: list[str],
    only_dst: list[str],
    modified_names: list[str],
    ref_idx: list[dict[str, Any]],
    dst_idx: list[dict[str, Any]],
    idx_diff: dict[str, Any] | None,
    fk_diff_ref_only: list[dict[str, Any]],
    fk_diff_dst_only: list[dict[str, Any]],
    meta: list[dict[str, Any]],
    dst_fk_names: set[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    ref_map = {c["Field"]: c for c in ref_cols}
    ref_prev = {c["Field"]: (ref_cols[i - 1]["Field"] if i else None) for i, c in enumerate(ref_cols)}
    existing = {c["Field"] for c in dst_cols}
    tq = q(table)

    for name in only_ref:
        defn = col_to_definition(ref_map[name])
        if defn is None:
            items.append(_manual(table, f"Kolom generated `{name}` — salin definisinya dari SHOW CREATE TABLE tabel acuan."))
            continue
        prev = ref_prev.get(name)
        pos = " FIRST" if prev is None else (f" AFTER {q(prev)}" if prev in existing else "")
        items.append(_stmt(table, "ADD COLUMN", f"ALTER TABLE {tq} ADD COLUMN {defn}{pos};"))
        existing.add(name)
    for name in only_dst:
        items.append(
            _manual(
                table,
                f"Kolom `{name}` hanya ada di sisi yang disamakan. Jika ingin dihapus (HATI-HATI, data hilang): ALTER TABLE {tq} DROP COLUMN {q(name)};",
            )
        )
    for name in modified_names:
        defn = col_to_definition(ref_map[name])
        if defn is None:
            items.append(_manual(table, f"Kolom generated `{name}` berbeda — ubah manual."))
        else:
            items.append(_stmt(table, "MODIFY COLUMN", f"ALTER TABLE {tq} MODIFY COLUMN {defn};"))

    if idx_diff is not None:
        ref_by = {i["name"]: i for i in ref_idx}
        dst_names = {i["name"] for i in dst_idx}
        for ix in ref_idx:
            if ix["name"] not in dst_names:
                clause = index_add_clause(ix)
                items.append(
                    _stmt(table, "ADD INDEX", f"ALTER TABLE {tq} {clause};")
                    if clause
                    else _manual(table, f"Index fungsional `{ix['name']}` — buat manual.")
                )
        for mod in idx_diff["modified"]:
            ix = ref_by.get(mod["index"])
            clause = index_add_clause(ix) if ix else None
            if not clause:
                items.append(_manual(table, f"Index `{mod['index']}` berbeda — ubah manual."))
                continue
            drop = "DROP PRIMARY KEY" if mod["index"].upper() == "PRIMARY" else f"DROP INDEX {q(mod['index'])}"
            items.append(_stmt(table, "REPLACE INDEX", f"ALTER TABLE {tq} {drop}, {clause};"))
        for name in [n for n in (i["name"] for i in dst_idx) if n not in ref_by]:
            items.append(
                _manual(table, f"Index `{name}` hanya ada di sisi yang disamakan. Hapus manual jika perlu: ALTER TABLE {tq} DROP INDEX {q(name)};")
            )

    taken = set(dst_fk_names)
    dst_only_names = {f["name"] for f in fk_diff_dst_only}
    replaced: set[str] = set()
    for fk in fk_diff_ref_only:
        if fk["name"] in dst_only_names:
            replaced.add(fk["name"])
            items.append(_stmt(table, "REPLACE FOREIGN KEY", f"ALTER TABLE {tq} DROP FOREIGN KEY {q(fk['name'])};"))
            clause = fk_add_clause(fk, taken - {fk["name"]})
            items.append({"table": table, "kind": "REPLACE FOREIGN KEY", "sql": f"ALTER TABLE {tq} {clause};", "manual": False, "additive": False})
            continue
        items.append(_stmt(table, "ADD FOREIGN KEY", f"ALTER TABLE {tq} {fk_add_clause(fk, taken)};"))
        taken.add(fk["name"])
    for fk in fk_diff_dst_only:
        if fk["name"] not in replaced:
            items.append(
                _manual(table, f"Foreign key `{fk['name']}` hanya ada di sisi yang disamakan: ALTER TABLE {tq} DROP FOREIGN KEY {q(fk['name'])};")
            )

    meta_clauses = {"ENGINE": "ENGINE", "COLLATION": "COLLATE", "ROW_FORMAT": "ROW_FORMAT"}
    for m in meta:
        prop, val = m["property"], m["ref"]
        if prop in meta_clauses and val and _SAFE_WORD.match(str(val)):
            clean_val = "DEFAULT" if (prop == "ROW_FORMAT" and val == "(default)") else val
            items.append(_stmt(table, prop, f"ALTER TABLE {tq} {meta_clauses[prop]}={clean_val};"))
        elif prop == "COMMENT":
            items.append(_stmt(table, "COMMENT", f"ALTER TABLE {tq} COMMENT={sql_str(val or '')};"))
    return items


def prepare_create(create_sql: str) -> str:
    """Prepare ``SHOW CREATE TABLE`` output for execution by unwrapping comments and stripping ``AUTO_INCREMENT``."""
    sql = unwrap_executable_comments(create_sql or "").rstrip().rstrip(";")
    return _AUTO_INC_OPT.sub("", sql) + ";"


def _table_detail_item(
    conn: Any,
    table: str,
    status: dict[str, dict[str, Any]],
    include_row_count: bool,
    include_indexes: bool,
) -> dict[str, Any]:
    cols = get_table_columns(conn, table)
    st = status.get(table, {})
    item: dict[str, Any] = {
        "table": table,
        "columns": cols,
        "column_count": len(cols),
        "create_sql": get_create_table(conn, table),
        "engine": st.get("ENGINE"),
        "collation": st.get("TABLE_COLLATION"),
        "comment": st.get("TABLE_COMMENT"),
    }
    if include_row_count:
        item["row_count"] = get_row_count(conn, table)
    if include_indexes:
        item["indexes"] = get_table_indexes(conn, table)
    return item


def _collect_meta_diffs(ss: dict[str, Any], st: dict[str, Any]) -> list[dict[str, Any]]:
    meta_diff: list[dict[str, Any]] = []
    for prop, key in (("ENGINE", "ENGINE"), ("COLLATION", "TABLE_COLLATION"), ("COMMENT", "TABLE_COMMENT")):
        va, vb = ss.get(key) or "", st.get(key) or ""
        if va != vb:
            meta_diff.append({"property": prop, "source": ss.get(key) or "", "target": st.get(key) or ""})
    rf_s, rf_t = _row_format(ss.get("CREATE_OPTIONS")), _row_format(st.get("CREATE_OPTIONS"))
    if rf_s != rf_t:
        meta_diff.append({"property": "ROW_FORMAT", "source": rf_s or "(default)", "target": rf_t or "(default)"})
    return meta_diff


def _build_statements(
    creates: list[dict[str, Any]],
    table_diffs: list[dict[str, Any]],
    alter_key: str,
) -> list[dict[str, Any]]:
    items = [
        {
            "id": f"create-{t['table']}",
            "table": t["table"],
            "kind": "CREATE",
            "sql": prepare_create(t["create_sql"]),
            "checked": True,
            "additive": True,
        }
        for t in creates
    ]
    for td in table_diffs:
        for idx, stmt_item in enumerate(td[alter_key]):
            if not stmt_item["manual"]:
                items.append(
                    {
                        "id": f"alter-{td['table']}-{idx}",
                        "table": td["table"],
                        "kind": stmt_item["kind"],
                        "sql": stmt_item["sql"],
                        "checked": True,
                        "additive": stmt_item["additive"],
                    }
                )
    return items


def compare_schemas(
    src_info: dict[str, Any] | Any,
    tgt_info: dict[str, Any] | Any,
    *,
    include_row_count: bool = False,
    include_indexes: bool = True,
    include_fks: bool = True,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Compare two MySQL/MariaDB schemas and generate DDL statements in both directions."""
    db_s = str(clean_conn(src_info, allowed_hosts=allowed_hosts)["database"])
    db_t = str(clean_conn(tgt_info, allowed_hosts=allowed_hosts)["database"])

    with (
        closing(connect(src_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_s,
        closing(connect(tgt_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn_t,
    ):
        tables_s, tables_t = set(get_tables(conn_s)), set(get_tables(conn_t))
        views_s, views_t = set(get_views(conn_s)), set(get_views(conn_t))
        status_s, status_t = get_all_table_status(conn_s), get_all_table_status(conn_t)
        fks_s = get_foreign_keys(conn_s) if include_fks else {}
        fks_t = get_foreign_keys(conn_t) if include_fks else {}
        all_fk_names_t = {f["name"] for fl in fks_t.values() for f in fl}
        all_fk_names_s = {f["name"] for fl in fks_s.values() for f in fl}

        only_in_source = sorted(tables_s - tables_t)
        only_in_target = sorted(tables_t - tables_s)
        common_tables = sorted(tables_s & tables_t)

        detail_only_in_source = [
            _table_detail_item(conn_s, t, status_s, include_row_count, include_indexes) for t in only_in_source
        ]
        detail_only_in_target = [
            _table_detail_item(conn_t, t, status_t, include_row_count, include_indexes) for t in only_in_target
        ]

        table_diffs: list[dict[str, Any]] = []
        identical_tables: list[str] = []
        for t in common_tables:
            cols_s, cols_t = get_table_columns(conn_s, t), get_table_columns(conn_t, t)
            diff = compare_columns(cols_s, cols_t)
            idx_s: list[dict[str, Any]] = []
            idx_t: list[dict[str, Any]] = []
            idx_diff: dict[str, Any] | None = None
            if include_indexes:
                idx_s, idx_t = get_table_indexes(conn_s, t), get_table_indexes(conn_t, t)
                idx_diff = compare_indexes(idx_s, idx_t)
            fk_diff = (
                compare_fks(fks_s.get(t, []), fks_t.get(t, []))
                if include_fks
                else {"only_in_source": [], "only_in_target": []}
            )
            ss, st = status_s.get(t, {}), status_t.get(t, {})
            meta_diff = _collect_meta_diffs(ss, st)

            has_col = bool(diff["only_in_source"] or diff["only_in_target"] or diff["modified"])
            has_idx = bool(idx_diff and (idx_diff["only_in_source"] or idx_diff["only_in_target"] or idx_diff["modified"]))
            has_fk = bool(fk_diff["only_in_source"] or fk_diff["only_in_target"])
            if not (has_col or has_idx or has_fk or meta_diff):
                identical_tables.append(t)
                continue

            mod_names = [m["column"] for m in diff["modified"]]
            s2t = generate_alter_items(
                t, cols_s, cols_t, diff["only_in_source"], diff["only_in_target"], mod_names,
                idx_s, idx_t, idx_diff, fk_diff["only_in_source"], fk_diff["only_in_target"],
                [{"property": m["property"], "ref": m["source"]} for m in meta_diff], all_fk_names_t,
            )
            idx_diff_rev = (
                {"only_in_source": idx_diff["only_in_target"], "only_in_target": idx_diff["only_in_source"], "modified": idx_diff["modified"]}
                if idx_diff is not None
                else None
            )
            t2s = generate_alter_items(
                t, cols_t, cols_s, diff["only_in_target"], diff["only_in_source"], mod_names,
                idx_t, idx_s, idx_diff_rev, fk_diff["only_in_target"], fk_diff["only_in_source"],
                [{"property": m["property"], "ref": m["target"]} for m in meta_diff], all_fk_names_s,
            )
            item: dict[str, Any] = {
                "table": t,
                "diff": diff,
                "index_diff": idx_diff,
                "fk_diff": fk_diff,
                "meta_diff": meta_diff,
                "alter_source_to_target": s2t,
                "alter_target_to_source": t2s,
                "engine_source": ss.get("ENGINE"),
                "engine_target": st.get("ENGINE"),
            }
            if include_row_count:
                item["row_count_source"] = get_row_count(conn_s, t)
                item["row_count_target"] = get_row_count(conn_t, t)
            table_diffs.append(item)

        def_s, def_t = get_view_definitions(conn_s, db_s), get_view_definitions(conn_t, db_t)

    common_views = sorted(views_s & views_t)
    changed_views = [v for v in common_views if def_s.get(v) and def_t.get(v) and def_s[v] != def_t[v]]

    def build_notes(alter_key: str) -> list[dict[str, str]]:
        return [
            {"table": td["table"], "text": a["sql"].replace("-- ", "", 1).replace("\n-- ", "\n")}
            for td in table_diffs
            for a in td[alter_key]
            if a["manual"]
        ]

    return {
        "success": True,
        "compared_at": datetime.now().isoformat(timespec="seconds"),
        "summary": {
            "source_table_count": len(tables_s),
            "target_table_count": len(tables_t),
            "common_tables": len(common_tables),
            "identical_tables": len(identical_tables),
            "only_in_source_count": len(only_in_source),
            "only_in_target_count": len(only_in_target),
            "tables_with_diff_count": len(table_diffs),
            "source_view_count": len(views_s),
            "target_view_count": len(views_t),
            "only_views_source": len(views_s - views_t),
            "only_views_target": len(views_t - views_s),
            "changed_views": len(changed_views),
        },
        "only_in_source": only_in_source,
        "only_in_target": only_in_target,
        "detail_only_in_source": detail_only_in_source,
        "detail_only_in_target": detail_only_in_target,
        "table_diffs": table_diffs,
        "identical_tables": identical_tables,
        "common_tables": common_tables,
        "views": {
            "only_in_source": sorted(views_s - views_t),
            "only_in_target": sorted(views_t - views_s),
            "common": common_views,
            "changed": changed_views,
        },
        "statements_source_to_target": _build_statements(detail_only_in_source, table_diffs, "alter_source_to_target"),
        "statements_target_to_source": _build_statements(detail_only_in_target, table_diffs, "alter_target_to_source"),
        "notes_source_to_target": build_notes("alter_source_to_target"),
        "notes_target_to_source": build_notes("alter_target_to_source"),
    }


def fetch_table_detail(
    conn_info: dict[str, Any] | Any,
    table: str,
    *,
    allowed_hosts: set[str] | None = None,
    connect_fn: Callable[..., Any] = pymysql.connect,
) -> dict[str, Any]:
    """Fetch columns, indexes, CREATE TABLE SQL, and status for one table."""
    clean_table = str(table or "").strip()
    if not clean_table:
        raise DbSyncValidationError("Nama tabel wajib diisi")
    with closing(connect(conn_info, allowed_hosts=allowed_hosts, connect_fn=connect_fn)) as conn:
        if clean_table not in get_tables(conn):
            raise DbSyncValidationError("Tabel tidak ditemukan")
        return {
            "success": True,
            "table": clean_table,
            "columns": get_table_columns(conn, clean_table),
            "create_sql": get_create_table(conn, clean_table),
            "indexes": get_table_indexes(conn, clean_table),
            "status": get_all_table_status(conn).get(clean_table, {}),
        }
