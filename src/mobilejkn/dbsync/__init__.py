"""MySQL/MariaDB structure comparison, safe DDL execution, INSERT-only sync, and SQL backup."""

from mobilejkn.dbsync.backup import create_backup_stream, has_dump_binary, python_dump, safe_filename
from mobilejkn.dbsync.connector import (
    DbSyncValidationError,
    clean_conn,
    connect,
    list_databases,
    parse_allowed_hosts,
    q,
)
from mobilejkn.dbsync.data_sync import (
    KHANZA_RISKY_TABLES,
    RISKY_PREFIXES,
    execute_ddl_script,
    get_data_overview,
    preview_data_diff,
    run_data_sync,
)
from mobilejkn.dbsync.schema_diff import compare_schemas, fetch_table_detail
from mobilejkn.dbsync.sqlguard import SQLGuardError, classify, prepare_script

__all__ = [
    "KHANZA_RISKY_TABLES",
    "RISKY_PREFIXES",
    "DbSyncValidationError",
    "SQLGuardError",
    "classify",
    "clean_conn",
    "compare_schemas",
    "connect",
    "create_backup_stream",
    "execute_ddl_script",
    "fetch_table_detail",
    "get_data_overview",
    "has_dump_binary",
    "list_databases",
    "parse_allowed_hosts",
    "prepare_script",
    "preview_data_diff",
    "python_dump",
    "q",
    "run_data_sync",
    "safe_filename",
]
