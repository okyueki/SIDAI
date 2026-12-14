"""SQL tokenizer and DDL allowlist guard for DB Sync (CREATE/ALTER TABLE only)."""

from __future__ import annotations

import re

MAX_SCRIPT_BYTES = 2_000_000
MAX_STATEMENTS = 500

_WORD_RE = re.compile(r"[A-Za-z_$\u0080-\uffff][A-Za-z0-9_$\u0080-\uffff]*")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_EXEC_COMMENT_RE = re.compile(r"/\*M?!\d*")

_FORBIDDEN_WORDS = frozenset(
    {
        "SELECT",
        "INTO",
        "OUTFILE",
        "DUMPFILE",
        "LOAD_FILE",
        "DIRECTORY",
        "CONNECTION",
        "UNION",
        "GRANT",
        "REVOKE",
        "SLEEP",
        "BENCHMARK",
    }
)
_MUTATING_CLAUSES = frozenset(
    {
        "MODIFY",
        "CHANGE",
        "ALTER",
        "ENGINE",
        "DEFAULT",
        "CHARACTER",
        "CHARSET",
        "COLLATE",
        "CONVERT",
        "ROW_FORMAT",
        "AUTO_INCREMENT",
        "COMMENT",
        "ALGORITHM",
        "LOCK",
        "FORCE",
    }
)
_DROP_OK = frozenset({"INDEX", "KEY", "FOREIGN", "CONSTRAINT", "CHECK", "PRIMARY"})

Token = tuple[str, str, int, int]


class SQLGuardError(ValueError):
    """Raised when a SQL statement violates the DB Sync DDL allowlist."""


def _scan_quoted(sql: str, start: int, quote_char: str, allow_backslash: bool) -> int:
    """Return index of closing quote character or raise ``SQLGuardError``."""
    n = len(sql)
    j = start + 1
    while j < n:
        ch = sql[j]
        if allow_backslash and ch == "\\":
            j += 2
            continue
        if ch == quote_char:
            if j + 1 < n and sql[j + 1] == quote_char:
                j += 2
                continue
            return j
        j += 1
    label = "Identifier `" if quote_char == "`" else "String"
    raise SQLGuardError(f"{label} tidak ditutup")


def tokenize(sql: str) -> list[Token]:
    """Tokenize SQL into ``(kind, text, start, end)``, rejecting executable comments."""
    toks: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c.isspace() or c == "\x00":
            i += 1
            continue
        if c == "-" and sql.startswith("--", i) and (i + 2 >= n or sql[i + 2].isspace() or ord(sql[i + 2]) < 32):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "#":
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and sql.startswith("/*", i):
            if sql.startswith("/*!", i) or sql.startswith("/*M!", i):
                raise SQLGuardError("Komentar eksekutabel (/*! ... */) diblokir")
            j = sql.find("*/", i + 2)
            if j < 0:
                raise SQLGuardError("Komentar /* ... */ tidak ditutup")
            i = j + 2
            continue
        if c in ("'", '"'):
            j = _scan_quoted(sql, i, c, allow_backslash=True)
            toks.append(("string", sql[i + 1 : j], i, j + 1))
            i = j + 1
            continue
        if c == "`":
            j = _scan_quoted(sql, i, "`", allow_backslash=False)
            toks.append(("ident", sql[i + 1 : j].replace("``", "`"), i, j + 1))
            i = j + 1
            continue
        m = _NUM_RE.match(sql, i)
        if m and c.isdigit():
            toks.append(("number", m.group(0), i, m.end()))
            i = m.end()
            continue
        m = _WORD_RE.match(sql, i)
        if m:
            toks.append(("word", m.group(0), i, m.end()))
            i = m.end()
            continue
        toks.append(("punct", c, i, i + 1))
        i += 1
    return toks


def unwrap_executable_comments(sql: str) -> str:
    """Unwrap server-generated ``/*!...*/`` wrappers from ``SHOW CREATE TABLE`` output."""
    out: list[str] = []
    i, n, in_exec = 0, len(sql), False
    while i < n:
        c = sql[i]
        if c in ("'", '"', "`"):
            try:
                j = _scan_quoted(sql, i, c, allow_backslash=(c != "`"))
            except SQLGuardError:
                j = n - 1
            out.append(sql[i : j + 1])
            i = j + 1
            continue
        if not in_exec and (sql.startswith("/*!", i) or sql.startswith("/*M!", i)):
            m = _EXEC_COMMENT_RE.match(sql, i)
            i = m.end() if m else i + 3
            in_exec = True
            continue
        if in_exec and sql.startswith("*/", i):
            in_exec = False
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def split_statements(sql: str) -> list[tuple[str, list[Token]]]:
    """Split SQL into ``(statement_text, tokens)`` separated by top-level semicolons."""
    if len(sql.encode("utf-8", "ignore")) > MAX_SCRIPT_BYTES:
        raise SQLGuardError("SQL terlalu besar")
    toks = tokenize(sql)
    out: list[list[Token]] = []
    cur: list[Token] = []
    for t in toks:
        if t[0] == "punct" and t[1] == ";":
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    if len(out) > MAX_STATEMENTS:
        raise SQLGuardError(f"Terlalu banyak statement (maks {MAX_STATEMENTS} per permintaan)")
    return [(sql[s[0][2] : s[-1][3]], s) for s in out]


def _up(tok: Token) -> str | None:
    return tok[1].upper() if tok[0] == "word" else None


def _table_name_end(toks: list[Token], i: int, what: str) -> int:
    """Ensure ``toks[i]`` is an unqualified table name and return the next token index."""
    if i >= len(toks) or toks[i][0] not in ("word", "ident"):
        raise SQLGuardError(f"Nama tabel setelah {what} tidak ditemukan")
    if i + 1 < len(toks) and toks[i + 1][0] == "punct" and toks[i + 1][1] == ".":
        raise SQLGuardError("Nama tabel dengan schema (db.tabel) diblokir; gunakan nama tabel saja")
    return i + 1


def _split_clauses(toks: list[Token]) -> list[list[Token]]:
    clauses: list[list[Token]] = []
    cur: list[Token] = []
    depth = 0
    for t in toks:
        if t[0] == "punct":
            if t[1] == "(":
                depth += 1
            elif t[1] == ")":
                depth -= 1
            elif t[1] == "," and depth == 0:
                clauses.append(cur)
                cur = []
                continue
        cur.append(t)
    if cur:
        clauses.append(cur)
    return clauses


def check_statement(toks: list[Token], safe_mode: bool = True) -> dict[str, Any]:
    """Validate one tokenized SQL statement against the DDL allowlist."""
    if not toks or toks[0][0] != "word":
        raise SQLGuardError("Statement tidak dikenali")
    first = _up(toks[0])
    words = [tok[1].upper() for tok in toks if tok[0] == "word"]
    bad = _FORBIDDEN_WORDS.intersection(words)
    if bad:
        raise SQLGuardError("Kata terlarang: " + ", ".join(sorted(bad)))

    if first == "SET":
        if (
            len(toks) == 4
            and _up(toks[1]) == "FOREIGN_KEY_CHECKS"
            and toks[2][1] == "="
            and toks[3][0] == "number"
            and toks[3][1] in ("0", "1")
        ):
            return {"kind": "SET", "additive": True}
        raise SQLGuardError("Hanya SET FOREIGN_KEY_CHECKS yang diizinkan")

    if first == "CREATE":
        if len(toks) < 3 or _up(toks[1]) != "TABLE":
            raise SQLGuardError("Hanya CREATE TABLE yang diizinkan")
        i = 2
        if _up(toks[i]) == "IF" and i + 2 < len(toks) and _up(toks[i + 1]) == "NOT" and _up(toks[i + 2]) == "EXISTS":
            i += 3
        _table_name_end(toks, i, "CREATE TABLE")
        return {"kind": "CREATE", "additive": True}

    if first == "ALTER":
        if len(toks) < 4 or _up(toks[1]) != "TABLE":
            raise SQLGuardError("Hanya ALTER TABLE yang diizinkan")
        i = _table_name_end(toks, 2, "ALTER TABLE")
        clauses = _split_clauses(toks[i:])
        if not clauses:
            raise SQLGuardError("ALTER TABLE tanpa klausa")
        additive = True
        for cl in clauses:
            head = _up(cl[0]) if cl else None
            if head == "ADD":
                continue
            if head == "DROP":
                nxt = _up(cl[1]) if len(cl) > 1 else None
                if nxt not in _DROP_OK:
                    raise SQLGuardError("DROP COLUMN / DROP objek lain diblokir demi keamanan data")
                additive = False
                continue
            if head in _MUTATING_CLAUSES:
                additive = False
                continue
            raise SQLGuardError(f"Klausa ALTER '{cl[0][1]}' tidak diizinkan")
        if safe_mode and not additive:
            raise SQLGuardError(
                "Mode Aman: hanya CREATE TABLE dan penambahan (ADD COLUMN/INDEX/KEY). MODIFY/DROP dilewati"
            )
        return {"kind": "ALTER", "additive": additive}

    raise SQLGuardError(f"Perintah {toks[0][1].upper()} tidak diizinkan (hanya CREATE TABLE / ALTER TABLE)")


def prepare_script(sql: str, safe_mode: bool = True) -> list[dict[str, Any]]:
    """Split and validate a SQL DDL script; reject the entire script if any statement fails."""
    stmts = split_statements(sql or "")
    if not stmts:
        raise SQLGuardError("SQL kosong")
    out: list[dict[str, Any]] = []
    for idx, (text, toks) in enumerate(stmts, 1):
        try:
            info = check_statement(toks, safe_mode=safe_mode)
        except SQLGuardError as exc:
            raise SQLGuardError(f"Statement #{idx}: {exc}") from None
        out.append({"sql": text, "kind": info["kind"], "additive": info["additive"]})
    return out


def classify(sql: str) -> bool:
    """Return True if ``sql`` is a single additive DDL statement; never raises."""
    try:
        stmts = split_statements(sql)
        if len(stmts) != 1:
            return False
        return bool(check_statement(stmts[0][1], safe_mode=False)["additive"])
    except SQLGuardError:
        return False
