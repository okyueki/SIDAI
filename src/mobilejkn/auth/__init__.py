"""Authentication, RBAC, and append-only audit trail package for SIDAI."""

from mobilejkn.auth.store import (
    AuthError,
    AuthStore,
    RateLimitError,
    VALID_ROLES,
    hash_password,
    redact_dict,
    resolve_auth_db_path,
    verify_password,
)

__all__ = [
    "AuthError",
    "AuthStore",
    "RateLimitError",
    "VALID_ROLES",
    "hash_password",
    "redact_dict",
    "resolve_auth_db_path",
    "verify_password",
]
