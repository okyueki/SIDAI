"""Emergency CLI to reset a SIDAI user's password inside Docker or locally.

Usage:
    python -m mobilejkn.auth.reset_password <username> <new_password>
"""

from __future__ import annotations

import sys

from mobilejkn.auth.store import AuthError, AuthStore, resolve_auth_db_path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("Usage: python -m mobilejkn.auth.reset_password <username> <new_password>", file=sys.stderr)
        return 2
    username, new_password = args
    store = AuthStore(resolve_auth_db_path())
    try:
        user = store.reset_password_force(username, new_password)
        print(f"OK: Password untuk '{user['username']}' ({user['role']}) telah direset dan akun diaktifkan.")
        return 0
    except AuthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
