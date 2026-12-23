"""SQLite WAL store for SIDAI users, opaque sessions, MFA readiness, and audit log."""

from __future__ import annotations

import base64
from collections import deque
import csv
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any

VALID_ROLES = frozenset({"admin_it", "viewer"})
_USERNAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_MIN_PASSWORD_LEN = 8
_LAST_SEEN_THROTTLE_SECONDS = 60
_PRUNE_INTERVAL_SECONDS = 3600
_MAX_FAILURE_BUCKETS = 1000
_SCRYPT_N = 1 << 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

_SECRET_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "user_key",
    "cons_id",
    "totp_secret",
    "authorization",
    "cookie",
    "enrollment_key",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('admin_it', 'viewer')),
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    totp_secret_enc TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mfa_verified INTEGER NOT NULL DEFAULT 1,
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS mfa_recovery_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user_id INTEGER,
    username TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL DEFAULT '',
    after_json TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(username, ts DESC);
"""


class AuthError(ValueError):
    """Raised on validation or auth business-rule failures."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitError(AuthError):
    """Raised when login attempts exceed the configured window limit."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        super().__init__(
            f"Terlalu banyak percobaan gagal — coba lagi dalam {self.retry_after_seconds} detik.",
            status_code=429,
        )


def resolve_auth_db_path(configured: str = "") -> Path:
    """Resolve writable SQLite path for auth & audit storage."""
    raw = (configured or "").strip() or os.environ.get("MJKN_AUTH_DB_PATH", "").strip()
    if raw:
        return Path(raw)
    if Path("/app/data").is_dir():
        return Path("/app/data/auth.db")
    return Path(__file__).resolve().parents[3] / "data" / "auth.db"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def hash_password(password: str) -> str:
    """Hash a plaintext password using stdlib scrypt with random 16-byte salt."""
    if not isinstance(password, str) or len(password) < _MIN_PASSWORD_LEN:
        raise AuthError(f"Password minimal {_MIN_PASSWORD_LEN} karakter.", status_code=400)
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dk_b64 = base64.urlsafe_b64encode(dk).decode("ascii")
    return f"scrypt${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = base64.urlsafe_b64decode(parts[1].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[2].encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    try:
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def redact_dict(value: Any) -> Any:
    """Recursively redact sensitive keys before storing JSON diffs in audit_log."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            key_l = key_str.lower()
            if any(tok in key_l for tok in _SECRET_KEY_TOKENS):
                out[key_str] = "***REDACTED***" if v not in ("", None, False) else v
            else:
                out[key_str] = redact_dict(v)
        return out
    if isinstance(value, list):
        return [redact_dict(item) for item in value]
    return value


def _serialize_audit_json(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        return value[:8000]
    try:
        return json.dumps(redact_dict(value), ensure_ascii=False, sort_keys=True)[:8000]
    except (TypeError, ValueError):
        return str(value)[:2000]


def _csv_safe(val: Any) -> str:
    text = "" if val is None else str(val)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _dict_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


def _row_to_user(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"] or row["username"]),
        "role": str(row["role"]),
        "is_active": bool(row["is_active"]),
        "totp_enabled": bool(row["totp_enabled"]),
        "last_login_at": row["last_login_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_audit(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "ts": str(row["ts"]),
        "user_id": row["user_id"],
        "username": str(row["username"]),
        "role": str(row["role"]),
        "action": str(row["action"]),
        "target": str(row["target"]),
        "detail": str(row["detail"]),
        "ip_address": str(row["ip_address"]),
        "user_agent": str(row["user_agent"]),
        "before_json": str(row["before_json"]),
        "after_json": str(row["after_json"]),
        "status": str(row["status"]),
    }


class AuthStore:
    """Thread-safe SQLite WAL store for users, sessions, rate limiting, and audit logs."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        session_ttl_hours: int = 24,
        session_idle_hours: int = 4,
        audit_retention_days: int = 180,
        rate_limit_max_attempts: int = 5,
        rate_limit_window_seconds: int = 60,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else resolve_auth_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_ttl_seconds = max(300, int(session_ttl_hours) * 3600)
        self.session_idle_seconds = max(300, int(session_idle_hours) * 3600)
        self.audit_retention_days = max(7, int(audit_retention_days))
        self.rate_limit_max_attempts = max(1, int(rate_limit_max_attempts))
        self.rate_limit_window_seconds = max(10, int(rate_limit_window_seconds))

        self._lock = threading.RLock()
        self._failures: dict[tuple[str, str], deque[float]] = {}
        self._last_prune_mono = 0.0

        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = _dict_factory
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _validate_username(self, username: str) -> str:
        clean = (username or "").strip()
        if len(clean) < 3 or len(clean) > 64:
            raise AuthError("Username harus 3–64 karakter.")
        if not all(ch in _USERNAME_CHARS for ch in clean):
            raise AuthError("Username hanya boleh berisi huruf, angka, titik, underscore, atau strip.")
        return clean

    def _validate_role(self, role: str) -> str:
        clean = (role or "").strip().lower()
        if clean not in VALID_ROLES:
            raise AuthError("Role tidak valid (gunakan 'admin_it' atau 'viewer').")
        return clean

    def _count_active_admins_locked(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin_it' AND is_active = 1"
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def has_users(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return bool(row and int(row["cnt"]) > 0)

    def bootstrap_from_env(
        self,
        username: str | None = None,
        password: str | None = None,
        display_name: str = "Admin IT",
    ) -> dict[str, Any] | None:
        """Create initial admin_it user from env if users table is empty."""
        user_val = (username if username is not None else os.environ.get("MJKN_ADMIN_USER", "")).strip()
        pass_val = password if password is not None else os.environ.get("MJKN_ADMIN_PASSWORD", "")
        if not user_val or not pass_val:
            return None
        if self.has_users():
            return None
        pw_hash = hash_password(pass_val)
        with self._lock:
            if self.has_users():
                return None
            user = self._create_user_locked(
                username=user_val,
                password_hash=pw_hash,
                role="admin_it",
                display_name=display_name or user_val,
            )
            self._record_audit_locked(
                user=user,
                action="auth.setup",
                target=user["username"],
                detail="Bootstrap akun admin_it pertama dari environment variable.",
                status="ok",
            )
            self._conn.commit()
            return user

    def _create_user_locked(
        self,
        *,
        username: str,
        password_hash: str,
        role: str,
        display_name: str = "",
        is_active: bool = True,
    ) -> dict[str, Any]:
        clean_user = self._validate_username(username)
        clean_role = self._validate_role(role)
        now = _iso_utc(_utc_now())
        disp = (display_name or "").strip()[:80] or clean_user
        try:
            cur = self._conn.execute(
                """
                INSERT INTO users (username, display_name, role, password_hash, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_user, disp, clean_role, password_hash, 1 if is_active else 0, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise AuthError(f"Username '{clean_user}' sudah digunakan.", status_code=409) from exc
        row = self._conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
        if row is None:
            raise AuthError("Gagal membaca user yang baru dibuat.", status_code=500)
        return _row_to_user(row)

    def setup_first_admin(
        self,
        *,
        username: str,
        password: str,
        display_name: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> tuple[dict[str, Any], str]:
        """Create the first admin_it account and start a session. Fails with 409 if users exist."""
        clean_user = self._validate_username(username)
        if self.has_users():
            raise AuthError("Setup sudah selesai — silakan login.", status_code=409)
        pw_hash = hash_password(password)
        with self._lock:
            if self.has_users():
                raise AuthError("Setup sudah selesai — silakan login.", status_code=409)
            user = self._create_user_locked(
                username=clean_user,
                password_hash=pw_hash,
                role="admin_it",
                display_name=display_name or "Admin IT",
            )
            token = self._create_session_locked(
                user["id"], ip_address=ip_address, user_agent=user_agent
            )
            now = _iso_utc(_utc_now())
            self._conn.execute("UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?", (now, now, user["id"]))
            user["last_login_at"] = now
            self._record_audit_locked(
                user=user,
                action="auth.setup",
                target=user["username"],
                detail="Akun admin_it pertama dibuat melalui Setup Wizard.",
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._conn.commit()
            return user, token

    def _sweep_stale_failures_locked(self, now_mono: float) -> None:
        cutoff = now_mono - self.rate_limit_window_seconds
        stale = [k for k, dq in self._failures.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            self._failures.pop(k, None)
        if len(self._failures) >= _MAX_FAILURE_BUCKETS:
            oldest_key = min(self._failures, key=lambda k: self._failures[k][-1])
            self._failures.pop(oldest_key, None)

    def _check_rate_limit_locked(self, ip: str, username: str) -> None:
        key = (ip or "", (username or "").strip().lower())
        now_mono = time.monotonic()
        cutoff = now_mono - self.rate_limit_window_seconds
        bucket = self._failures.get(key)
        if not bucket:
            return
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(key, None)
            return
        if len(bucket) >= self.rate_limit_max_attempts:
            retry_after = int(self.rate_limit_window_seconds - (now_mono - bucket[0])) + 1
            raise RateLimitError(retry_after)

    def _record_failure_locked(self, ip: str, username: str) -> None:
        key = (ip or "", (username or "").strip().lower())
        now_mono = time.monotonic()
        if len(self._failures) >= _MAX_FAILURE_BUCKETS:
            self._sweep_stale_failures_locked(now_mono)
        bucket = self._failures.setdefault(key, deque())
        cutoff = now_mono - self.rate_limit_window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        bucket.append(now_mono)

    def _clear_failures_locked(self, ip: str, username: str) -> None:
        self._failures.pop((ip or "", (username or "").strip().lower()), None)

    def login(
        self,
        *,
        username: str,
        password: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> tuple[dict[str, Any], str]:
        """Authenticate username/password with brute-force protection and create an opaque session."""
        clean_user = (username or "").strip()
        # Step 1: quick lock to check rate limit and read stored hash.
        with self._lock:
            self._check_rate_limit_locked(ip_address, clean_user)
            row = self._conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (clean_user,),
            ).fetchone()
            stored_hash = str(row["password_hash"]) if row else ""
            is_active = bool(row and int(row["is_active"]) == 1)
            user_snapshot = _row_to_user(row) if row else None

        # Step 2: CPU-bound scrypt runs OUTSIDE self._lock so concurrent session checks never stall.
        valid = bool(user_snapshot and is_active and verify_password(password or "", stored_hash))

        # Step 3: quick lock to record failure or issue session.
        with self._lock:
            if not valid:
                self._record_failure_locked(ip_address, clean_user)
                self._record_audit_locked(
                    user=None,
                    username=clean_user,
                    role="",
                    action="auth.login_failed",
                    target=clean_user,
                    detail="Username atau password salah / akun nonaktif.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    status="failed",
                )
                self._conn.commit()
                raise AuthError("Username atau password salah.", status_code=401)

            if user_snapshot is None:
                raise AuthError("Username atau password salah.", status_code=401)
            self._clear_failures_locked(ip_address, clean_user)
            now = _iso_utc(_utc_now())
            self._conn.execute(
                "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
                (now, now, user_snapshot["id"]),
            )
            user_snapshot["last_login_at"] = now
            token = self._create_session_locked(
                user_snapshot["id"],
                ip_address=ip_address,
                user_agent=user_agent,
                mfa_verified=not bool(user_snapshot["totp_enabled"]),
            )
            self._record_audit_locked(
                user=user_snapshot,
                action="auth.login",
                target=user_snapshot["username"],
                detail="Login berhasil.",
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._maybe_prune_locked()
            self._conn.commit()
            return user_snapshot, token

    def _create_session_locked(
        self,
        user_id: int,
        *,
        ip_address: str = "",
        user_agent: str = "",
        mfa_verified: bool = True,
    ) -> str:
        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        now_dt = _utc_now()
        exp_dt = now_dt + timedelta(seconds=self.session_ttl_seconds)
        now = _iso_utc(now_dt)
        self._conn.execute(
            """
            INSERT INTO sessions (token_hash, user_id, mfa_verified, ip_address, user_agent, created_at, last_seen_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token_hash,
                int(user_id),
                1 if mfa_verified else 0,
                (ip_address or "")[:64],
                (user_agent or "")[:240],
                now,
                now,
                _iso_utc(exp_dt),
            ),
        )
        return raw_token

    def get_session_user(self, raw_token: str | None) -> dict[str, Any] | None:
        """Validate session token against TTL, idle timeout, and active user status."""
        if not raw_token:
            return None
        token_hash = _hash_token(raw_token)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT s.token_hash, s.mfa_verified, s.last_seen_at, s.expires_at,
                       u.id, u.username, u.display_name, u.role, u.is_active,
                       u.totp_enabled, u.last_login_at, u.created_at, u.updated_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if not row:
                return None

            now_dt = _utc_now()
            exp_dt = _parse_iso(row["expires_at"])
            last_seen_dt = _parse_iso(row["last_seen_at"])
            expired = (
                int(row["is_active"]) != 1
                or exp_dt is None
                or exp_dt <= now_dt
                or last_seen_dt is None
                or (now_dt - last_seen_dt).total_seconds() > self.session_idle_seconds
            )
            if expired:
                self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                self._conn.commit()
                return None

            if (now_dt - last_seen_dt).total_seconds() >= _LAST_SEEN_THROTTLE_SECONDS:
                self._conn.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                    (_iso_utc(now_dt), token_hash),
                )
                self._conn.commit()

            user = _row_to_user(row)
            user["mfa_verified"] = bool(row["mfa_verified"])
            return user

    def logout(self, raw_token: str | None, *, ip_address: str = "", user_agent: str = "") -> bool:
        if not raw_token:
            return False
        token_hash = _hash_token(raw_token)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT u.* FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            cur = self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            if row:
                user = _row_to_user(row)
                self._record_audit_locked(
                    user=user,
                    action="auth.logout",
                    target=user["username"],
                    detail="Logout berhasil.",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    status="ok",
                )
            self._conn.commit()
            return cur.rowcount > 0

    def register_pending_user(
        self,
        *,
        username: str,
        password: str,
        display_name: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Self-register a viewer account in inactive/pending state awaiting admin_it approval."""
        clean_user = self._validate_username(username)
        with self._lock:
            self._check_rate_limit_locked(ip_address, "__register__")
        pw_hash = hash_password(password)
        with self._lock:
            self._record_failure_locked(ip_address, "__register__")
            if not self.has_users():
                raise AuthError("Belum ada akun admin — gunakan halaman Setup terlebih dahulu.", status_code=409)
            user = self._create_user_locked(
                username=clean_user,
                password_hash=pw_hash,
                role="viewer",
                display_name=display_name or clean_user,
                is_active=False,
            )
            self._record_audit_locked(
                user=user,
                action="auth.register",
                target=user["username"],
                detail="Pendaftaran akun baru (pending persetujuan admin_it).",
                ip_address=ip_address,
                user_agent=user_agent,
                status="pending",
            )
            self._conn.commit()
            return user

    def record_forgot_password(
        self,
        *,
        username: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any] | None:
        """Record a password reset request with rate limiting without disclosing user existence."""
        clean_user = (username or "").strip()[:64]
        with self._lock:
            self._check_rate_limit_locked(ip_address, "__forgot__")
            self._record_failure_locked(ip_address, "__forgot__")
            row = self._conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (clean_user,),
            ).fetchone()
            target_user = _row_to_user(row) if row else None
            self._record_audit_locked(
                user=None,
                username=clean_user,
                role=target_user["role"] if target_user else "",
                action="auth.forgot_password",
                target=clean_user,
                detail=(
                    "Permintaan reset password diterima (akun ditemukan)."
                    if target_user
                    else "Permintaan reset password diterima (akun tidak ditemukan)."
                ),
                ip_address=ip_address,
                user_agent=user_agent,
                status="pending",
            )
            self._conn.commit()
            return target_user

    def reset_password_force(self, username: str, new_password: str) -> dict[str, Any]:
        """Emergency local CLI reset that bypasses old password and revokes active sessions."""
        clean_user = (username or "").strip()
        pw_hash = hash_password(new_password)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (clean_user,),
            ).fetchone()
            if not row:
                raise AuthError(f"User '{clean_user}' tidak ditemukan.", status_code=404)
            now = _iso_utc(_utc_now())
            self._conn.execute(
                "UPDATE users SET password_hash = ?, is_active = 1, updated_at = ? WHERE id = ?",
                (pw_hash, now, int(row["id"])),
            )
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (int(row["id"]),))
            user = _row_to_user(row)
            user["is_active"] = True
            self._record_audit_locked(
                user=user,
                action="auth.password_reset_cli",
                target=user["username"],
                detail="Reset password darurat via CLI.",
                status="ok",
            )
            self._conn.commit()
            return user

    def change_password(
        self,
        *,
        user_id: int,
        old_password: str,
        new_password: str,
        keep_token: str | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if not row:
                raise AuthError("User tidak ditemukan.", status_code=404)
            stored_hash = str(row["password_hash"])
        if not verify_password(old_password or "", stored_hash):
            raise AuthError("Password lama tidak sesuai.", status_code=400)
        new_hash = hash_password(new_password)
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if not row:
                raise AuthError("User tidak ditemukan.", status_code=404)
            now = _iso_utc(_utc_now())
            self._conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (new_hash, now, int(user_id)),
            )
            if keep_token:
                self._conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                    (int(user_id), _hash_token(keep_token)),
                )
            else:
                self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (int(user_id),))
            user = _row_to_user(row)
            user["updated_at"] = now
            self._record_audit_locked(
                user=user,
                action="auth.password_change",
                target=user["username"],
                detail="User mengganti password sendiri.",
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._conn.commit()
            return user

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM users ORDER BY role ASC, username ASC"
            ).fetchall()
            return [_row_to_user(r) for r in rows]

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str,
        display_name: str = "",
        actor: dict[str, Any] | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        clean_user = self._validate_username(username)
        clean_role = self._validate_role(role)
        pw_hash = hash_password(password)
        with self._lock:
            user = self._create_user_locked(
                username=clean_user,
                password_hash=pw_hash,
                role=clean_role,
                display_name=display_name,
            )
            self._record_audit_locked(
                user=actor,
                action="user.create",
                target=user["username"],
                detail=f"Menambah user baru dengan role '{user['role']}'.",
                after={"username": user["username"], "display_name": user["display_name"], "role": user["role"]},
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._conn.commit()
            return user

    def update_user(
        self,
        user_id: int,
        *,
        display_name: str | None = None,
        role: str | None = None,
        is_active: bool | None = None,
        password: str | None = None,
        actor: dict[str, Any] | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        pw_hash = hash_password(password) if password else None
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if not row:
                raise AuthError("User tidak ditemukan.", status_code=404)
            before = _row_to_user(row)

            new_disp = before["display_name"] if display_name is None else (display_name.strip()[:80] or before["username"])
            new_role = before["role"] if role is None else self._validate_role(role)
            new_active = before["is_active"] if is_active is None else bool(is_active)

            # Protect last active admin_it from deactivation or demotion.
            if before["role"] == "admin_it" and before["is_active"]:
                if (new_role != "admin_it" or not new_active) and self._count_active_admins_locked() <= 1:
                    raise AuthError(
                        "Tidak dapat menonaktifkan atau menurunkan role admin_it terakhir.",
                        status_code=400,
                    )

            now = _iso_utc(_utc_now())
            self._conn.execute(
                """
                UPDATE users
                SET display_name = ?, role = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_disp, new_role, 1 if new_active else 0, now, int(user_id)),
            )

            action = "user.update"
            detail = "Memperbarui profil/role user."
            if pw_hash:
                self._conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                    (pw_hash, now, int(user_id)),
                )
                self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (int(user_id),))
                action = "user.reset_password"
                detail = "Reset password user oleh admin_it."
            elif not new_active:
                self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (int(user_id),))

            updated_row = self._conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if updated_row is None:
                raise AuthError("User tidak ditemukan.", status_code=404)
            after = _row_to_user(updated_row)
            self._record_audit_locked(
                user=actor,
                action=action,
                target=after["username"],
                detail=detail,
                before={
                    "display_name": before["display_name"],
                    "role": before["role"],
                    "is_active": before["is_active"],
                },
                after={
                    "display_name": after["display_name"],
                    "role": after["role"],
                    "is_active": after["is_active"],
                },
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._conn.commit()
            return after

    def delete_user(
        self,
        user_id: int,
        *,
        actor: dict[str, Any] | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if not row:
                raise AuthError("User tidak ditemukan.", status_code=404)
            target_user = _row_to_user(row)
            if actor and int(actor.get("id") or 0) == int(user_id):
                raise AuthError("Tidak dapat menghapus akun sendiri.", status_code=400)
            if target_user["role"] == "admin_it" and target_user["is_active"]:
                if self._count_active_admins_locked() <= 1:
                    raise AuthError("Tidak dapat menghapus admin_it terakhir.", status_code=400)
            self._conn.execute("DELETE FROM users WHERE id = ?", (int(user_id),))
            self._record_audit_locked(
                user=actor,
                action="user.delete",
                target=target_user["username"],
                detail=f"Menghapus user '{target_user['username']}' ({target_user['role']}).",
                before={
                    "username": target_user["username"],
                    "display_name": target_user["display_name"],
                    "role": target_user["role"],
                },
                ip_address=ip_address,
                user_agent=user_agent,
                status="ok",
            )
            self._conn.commit()
            return target_user

    def _record_audit_locked(
        self,
        *,
        user: dict[str, Any] | None = None,
        username: str = "",
        role: str = "",
        action: str,
        target: str = "",
        detail: str = "",
        ip_address: str = "",
        user_agent: str = "",
        before: Any = None,
        after: Any = None,
        status: str = "ok",
    ) -> None:
        uid = int(user["id"]) if user and user.get("id") is not None else None
        uname = (user.get("username") if user else username) or ""
        urole = (user.get("role") if user else role) or ""
        self._conn.execute(
            """
            INSERT INTO audit_log
                (ts, user_id, username, role, action, target, detail, ip_address, user_agent, before_json, after_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _iso_utc(_utc_now()),
                uid,
                str(uname)[:64],
                str(urole)[:32],
                str(action)[:64],
                str(target)[:160],
                str(detail)[:500],
                str(ip_address or "")[:64],
                str(user_agent or "")[:240],
                _serialize_audit_json(before),
                _serialize_audit_json(after),
                str(status or "ok")[:16],
            ),
        )

    def record_audit(
        self,
        *,
        user: dict[str, Any] | None = None,
        action: str,
        target: str = "",
        detail: str = "",
        ip_address: str = "",
        user_agent: str = "",
        before: Any = None,
        after: Any = None,
        status: str = "ok",
    ) -> None:
        """Append an audit trail entry (thread-safe, redacts secrets automatically)."""
        with self._lock:
            self._record_audit_locked(
                user=user,
                action=action,
                target=target,
                detail=detail,
                ip_address=ip_address,
                user_agent=user_agent,
                before=before,
                after=after,
                status=status,
            )
            self._maybe_prune_locked()
            self._conn.commit()

    def _maybe_prune_locked(self) -> None:
        now_mono = time.monotonic()
        if now_mono - self._last_prune_mono < _PRUNE_INTERVAL_SECONDS:
            return
        self._last_prune_mono = now_mono
        now_dt = _utc_now()
        self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_iso_utc(now_dt),))
        cutoff_audit = _iso_utc(now_dt - timedelta(days=self.audit_retention_days))
        self._conn.execute("DELETE FROM audit_log WHERE ts < ?", (cutoff_audit,))

    def query_audit(
        self,
        *,
        user: str = "",
        action: str = "",
        status: str = "",
        q: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if user.strip():
            clauses.append("username LIKE ?")
            params.append(f"%{user.strip()}%")
        if action.strip():
            clauses.append("action LIKE ?")
            params.append(f"%{action.strip()}%")
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(username LIKE ? OR action LIKE ? OR target LIKE ? OR detail LIKE ?)")
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 500))
        off = max(0, int(offset))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM audit_log {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, lim, off),
            ).fetchall()
            return [_row_to_audit(r) for r in rows]

    def export_audit_csv(
        self,
        *,
        user: str = "",
        action: str = "",
        status: str = "",
        q: str = "",
        limit: int = 500,
    ) -> str:
        rows = self.query_audit(user=user, action=action, status=status, q=q, limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "ts", "username", "role", "action", "target", "status", "detail", "ip_address"])
        for r in rows:
            writer.writerow(
                [
                    r["id"],
                    _csv_safe(r["ts"]),
                    _csv_safe(r["username"]),
                    _csv_safe(r["role"]),
                    _csv_safe(r["action"]),
                    _csv_safe(r["target"]),
                    _csv_safe(r["status"]),
                    _csv_safe(r["detail"]),
                    _csv_safe(r["ip_address"]),
                ]
            )
        return buf.getvalue()
