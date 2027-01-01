"""Configuration schema and JSON persistence for the Mobile JKN service."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from typing import Any, TypeVar


def default_config_path() -> Path:
    """Return ``MJKN_CONFIG_PATH`` if set, else ``config.json`` next to executable or project root."""
    env_path = os.environ.get("MJKN_CONFIG_PATH", "").strip()
    if env_path:
        return Path(env_path)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "config.json"
    return Path(__file__).resolve().parents[2] / "config.json"


class ConfigError(Exception):
    """Raised when configuration cannot be loaded or fails validation."""


@dataclass
class DatabaseConfig:
    """MySQL/MariaDB database connection settings."""

    host: str = "localhost"
    port: int = 3306
    database: str = "sik"
    user: str = "root"
    password: str = ""
    connect_timeout: int = 10


@dataclass
class BpjsConfig:
    """BPJS Antrean RS API credentials and HTTP settings."""

    base_url: str = "https://apijkn-dev.bpjs-kesehatan.go.id/antreanrs_dev"
    cons_id: str = ""
    secret_key: str = ""
    user_key: str = ""
    timeout_seconds: int = 15
    verify_ssl: bool = False


_VALID_APLICARES_AVAILABILITY_MODES = frozenset({"khanza_service", "mixed"})


@dataclass
class AplicaresConfig:
    """BPJS Aplicares (bed availability) credentials and sync settings."""

    enabled: bool = False
    base_url: str = "https://new-api.bpjs-kesehatan.go.id/aplicaresws"
    kode_ppk: str = ""
    cons_id: str = ""
    secret_key: str = ""
    user_key: str = ""
    timeout_seconds: int = 15
    verify_ssl: bool = False
    sync_interval_minutes: int = 60
    update_local_table: bool = True
    availability_mode: str = "khanza_service"


@dataclass
class SatuSehatConfig:
    """Kemenkes Satu Sehat (FHIR R4) credentials and isolated sync settings."""

    enabled: bool = True
    auth_url: str = "https://api-satusehat-stg.dto.kemkes.go.id/oauth2/v1"
    fhir_url: str = "https://api-satusehat-stg.dto.kemkes.go.id/fhir-r4/v1"
    organization_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    timeout_seconds: int = 15
    verify_ssl: bool = True
    fast_interval_minutes: int = 4
    batch_interval_minutes: int = 240
    run_on_startup: bool = True
    sync_medication_master: bool = False
    require_paid_for_encounter: bool = False
    state_db_path: str = ""
    allergy_mapping_path: str = ""
    max_workers: int = 2
    max_requests_per_second: int = 4


@dataclass
class OrthancConfig:
    """Orthanc PACS REST credentials and DICOM Router forwarding settings."""

    enabled: bool = False
    url: str = ""
    port: int = 8042
    username: str = ""
    password: str = ""
    modality: str = "DICOMROUTER"
    timeout_seconds: int = 15
    verify_ssl: bool = False
    auto_update_accession: bool = False


@dataclass
class MwlConfig:
    """Orthanc Modality Worklist (.wl) generator settings."""

    enabled: bool = False
    worklist_dir: str = "/app/worklists"
    modality_aet_path: str = "/app/data/modality_aet.json"
    default_aet: str = "ORTHANC"
    interval_minutes: int = 2
    lookback_days: int = 1


@dataclass
class DbSyncConfig:
    """Optional DB structure/data sync and SQL backup tool settings."""

    enabled: bool = False
    allow_write: bool = False
    safe_mode: bool = True
    allowed_db_hosts: str = ""
    backup_timeout_seconds: int = 3600


@dataclass
class SyncConfig:
    """Background scheduler and daily reset timing settings."""

    interval_minutes: int = 5
    trigger_second: int = 1
    daily_reset_time: str = "01:01:01"


@dataclass
class UiConfig:
    """Desktop UI display settings."""

    max_log_lines: int = 2000


@dataclass
class EvolutionConfig:
    """Self-hosted Evolution API v2 connection settings."""

    enabled: bool = False
    base_url: str = "http://evolution-api:8080"
    api_key: str = ""
    instance_name: str = ""
    timeout_seconds: int = 20
    verify_ssl: bool = True
    state_db_path: str = ""


@dataclass
class TelegramConfig:
    """Telegram Bot API settings for alerts, interactive bot, and reports."""

    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    thread_id: str = ""
    timeout_seconds: int = 10
    bot_enabled: bool = False
    allowed_user_ids: str = ""


@dataclass
class UptimeConfig:
    """Async uptime monitor settings."""

    enabled: bool = False
    state_db_path: str = "data/uptime.db"
    default_interval_seconds: int = 60
    default_timeout_seconds: int = 5
    default_failure_threshold: int = 3
    retention_days: int = 30


@dataclass
class AnalyticsConfig:
    """Lightweight log analytics, template mining, and streaming anomaly settings."""

    enabled: bool = True
    state_db_path: str = ""
    raw_retention_days: int = 30
    rollup_retention_days: int = 730
    flush_interval_seconds: int = 5
    analyze_interval_minutes: int = 15
    stuck_retry_threshold: int = 3


@dataclass
class AuthConfig:
    """Local session authentication, RBAC, and audit trail settings."""

    enabled: bool = True
    state_db_path: str = ""
    session_ttl_hours: int = 24
    session_idle_hours: int = 4
    audit_retention_days: int = 180
    rate_limit_max_attempts: int = 5
    rate_limit_window_seconds: int = 60


@dataclass
class TicketingConfig:
    """Optional read-only 2nd MySQL connection for Portal Sifast Ticketing reports."""

    enabled: bool = False
    host: str = "localhost"
    port: int = 3306
    database: str = "portal_sifast"
    user: str = "readonly_user"
    password: str = ""
    connect_timeout: int = 10
    include_internal_comments: bool = True
    wa_instance_name: str = "cobawa"
    wa_group_jid: str = ""
    wa_send_enabled: bool = False
    wa_send_time: str = "17:00"
    wa_pagi_time: str = "14:05"
    wa_siang_time: str = "22:05"

    def to_db_config(self) -> DatabaseConfig:
        return DatabaseConfig(
            host=self.host,
            port=self.port,
            database=self.database,
            user=self.user,
            password=self.password,
            connect_timeout=self.connect_timeout,
        )


@dataclass
class AgentConfig:
    """Go Windows endpoint agent (sidai-service / rs-agent) receiver settings."""

    enabled: bool = True
    state_db_path: str = ""
    enrollment_key: str = ""
    admin_token: str = ""
    metrics_retention_days: int = 7
    offline_alert_minutes: int = 5
    disk_alert_enabled: bool = False
    disk_alert_percent: int = 90


WaAlertConfig = TelegramConfig


@dataclass
class AppConfig:
    """Top-level application configuration."""

    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    bpjs: BpjsConfig = field(default_factory=BpjsConfig)
    aplicares: AplicaresConfig = field(default_factory=AplicaresConfig)
    satusehat: SatuSehatConfig = field(default_factory=SatuSehatConfig)
    orthanc: OrthancConfig = field(default_factory=OrthancConfig)
    mwl: MwlConfig = field(default_factory=MwlConfig)
    db_sync: DbSyncConfig = field(default_factory=DbSyncConfig)
    ticketing: TicketingConfig = field(default_factory=TicketingConfig)
    evolution: EvolutionConfig = field(default_factory=EvolutionConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    uptime: UptimeConfig = field(default_factory=UptimeConfig)
    analytics: AnalyticsConfig = field(default_factory=AnalyticsConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)
    ui: UiConfig = field(default_factory=UiConfig)


_T = TypeVar("_T")


def _validate_value(value: Any, expected_type: type[Any], field_path: str) -> Any:
    """Validate that a parsed JSON value matches the expected scalar type."""
    if expected_type is bool:
        if not isinstance(value, bool):
            raise ConfigError(
                f"Invalid type for '{field_path}': expected bool, got {type(value).__name__}"
            )
        return value

    if expected_type is int:
        # Reject bool because bool is a subclass of int in Python.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(
                f"Invalid type for '{field_path}': expected int, got {type(value).__name__}"
            )
        return value

    if expected_type is str:
        if not isinstance(value, str):
            raise ConfigError(
                f"Invalid type for '{field_path}': expected str, got {type(value).__name__}"
            )
        return value

    raise ConfigError(f"Unsupported config field type for '{field_path}': {expected_type}")


def _build_section(cls: type[_T], raw_root: dict[str, Any], section_name: str) -> _T:
    """Merge a raw JSON object section over dataclass defaults with type checks."""
    defaults = cls()
    if section_name not in raw_root:
        return defaults

    raw_section = raw_root[section_name]
    if not isinstance(raw_section, dict):
        raise ConfigError(
            f"Invalid type for section '{section_name}': expected object, got {type(raw_section).__name__}"
        )

    kwargs: dict[str, Any] = {}
    for dc_field in fields(defaults):
        default_value = getattr(defaults, dc_field.name)
        if dc_field.name in raw_section:
            kwargs[dc_field.name] = _validate_value(
                raw_section[dc_field.name],
                type(default_value),
                f"{section_name}.{dc_field.name}",
            )
        else:
            kwargs[dc_field.name] = default_value

    return cls(**kwargs)


def validate_config(config: AppConfig) -> AppConfig:
    """Validate semantic bounds on configuration values, raising ``ConfigError`` on invalid input."""
    bounds: tuple[tuple[str, int, int, int | None], ...] = (
        ("database.port", config.database.port, 1, 65535),
        ("database.connect_timeout", config.database.connect_timeout, 1, None),
        ("bpjs.timeout_seconds", config.bpjs.timeout_seconds, 1, None),
        ("aplicares.timeout_seconds", config.aplicares.timeout_seconds, 1, None),
        ("aplicares.sync_interval_minutes", config.aplicares.sync_interval_minutes, 1, None),
        ("satusehat.timeout_seconds", config.satusehat.timeout_seconds, 1, None),
        ("satusehat.fast_interval_minutes", config.satusehat.fast_interval_minutes, 1, None),
        ("satusehat.batch_interval_minutes", config.satusehat.batch_interval_minutes, 1, None),
        ("satusehat.max_workers", config.satusehat.max_workers, 1, 16),
        ("satusehat.max_requests_per_second", config.satusehat.max_requests_per_second, 0, 100),
        ("orthanc.port", config.orthanc.port, 1, 65535),
        ("orthanc.timeout_seconds", config.orthanc.timeout_seconds, 1, None),
        ("mwl.interval_minutes", config.mwl.interval_minutes, 1, None),
        ("mwl.lookback_days", config.mwl.lookback_days, 0, None),
        ("db_sync.backup_timeout_seconds", config.db_sync.backup_timeout_seconds, 1, None),
        ("ticketing.port", config.ticketing.port, 1, 65535),
        ("ticketing.connect_timeout", config.ticketing.connect_timeout, 1, None),
        ("evolution.timeout_seconds", config.evolution.timeout_seconds, 1, None),
        ("telegram.timeout_seconds", config.telegram.timeout_seconds, 1, None),
        ("uptime.default_interval_seconds", config.uptime.default_interval_seconds, 10, None),
        ("uptime.default_timeout_seconds", config.uptime.default_timeout_seconds, 1, 30),
        ("uptime.default_failure_threshold", config.uptime.default_failure_threshold, 1, 20),
        ("uptime.retention_days", config.uptime.retention_days, 1, 365),
        ("sync.interval_minutes", config.sync.interval_minutes, 1, None),
        ("sync.trigger_second", config.sync.trigger_second, 0, 59),
        ("ui.max_log_lines", config.ui.max_log_lines, 1, None),
    )
    for field_path, val, min_val, max_val in bounds:
        if max_val is not None and not (min_val <= val <= max_val):
            raise ConfigError(f"Invalid value for '{field_path}': must be between {min_val} and {max_val}, got {val}")
        if max_val is None and val < min_val:
            raise ConfigError(f"Invalid value for '{field_path}': must be >= {min_val}, got {val}")

    if config.aplicares.availability_mode not in _VALID_APLICARES_AVAILABILITY_MODES:
        raise ConfigError(
            "Invalid value for 'aplicares.availability_mode': expected 'khanza_service' or 'mixed', "
            f"got '{config.aplicares.availability_mode}'"
        )
    for field_path, raw in (("orthanc.modality", config.orthanc.modality), ("mwl.default_aet", config.mwl.default_aet)):
        if not raw.strip():
            raise ConfigError(f"Invalid value for '{field_path}': must not be empty")
    try:
        datetime.strptime(config.sync.daily_reset_time, "%H:%M:%S")
    except ValueError as exc:
        raise ConfigError(
            f"Invalid value for 'sync.daily_reset_time': expected HH:MM:SS, got '{config.sync.daily_reset_time}'"
        ) from exc
    return config


def load_config(path: Path) -> AppConfig:
    """Load application configuration from JSON, merging partial data over defaults.

    Returns default ``AppConfig`` when ``path`` does not exist.
    Raises ``ConfigError`` on unreadable files, invalid JSON, or invalid field types/bounds.
    """
    config_path = Path(path)
    if not config_path.exists():
        return AppConfig()

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Failed to read config file '{config_path}': {exc}") from exc

    try:
        raw_data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in config file '{config_path}': {exc}") from exc

    if not isinstance(raw_data, dict):
        raise ConfigError(
            f"Invalid config root in '{config_path}': expected JSON object, got {type(raw_data).__name__}"
        )

    if "telegram" in raw_data:
        tg_cfg = _build_section(TelegramConfig, raw_data, "telegram")
    elif isinstance(raw_data.get("wa_alert"), dict):
        legacy = raw_data["wa_alert"]
        mapped = {
            "enabled": legacy.get("telegram_enabled", False),
            "bot_token": legacy.get("telegram_bot_token", ""),
            "chat_id": legacy.get("telegram_chat_id", ""),
            "thread_id": legacy.get("telegram_thread_id", ""),
            "timeout_seconds": legacy.get("timeout_seconds", 10),
        }
        tg_cfg = _build_section(TelegramConfig, {"telegram": mapped}, "telegram")
    else:
        tg_cfg = TelegramConfig()

    config = AppConfig(
        database=_build_section(DatabaseConfig, raw_data, "database"),
        bpjs=_build_section(BpjsConfig, raw_data, "bpjs"),
        aplicares=_build_section(AplicaresConfig, raw_data, "aplicares"),
        satusehat=_build_section(SatuSehatConfig, raw_data, "satusehat"),
        orthanc=_build_section(OrthancConfig, raw_data, "orthanc"),
        mwl=_build_section(MwlConfig, raw_data, "mwl"),
        db_sync=_build_section(DbSyncConfig, raw_data, "db_sync"),
        ticketing=_build_section(TicketingConfig, raw_data, "ticketing"),
        evolution=_build_section(EvolutionConfig, raw_data, "evolution"),
        telegram=tg_cfg,
        uptime=_build_section(UptimeConfig, raw_data, "uptime"),
        analytics=_build_section(AnalyticsConfig, raw_data, "analytics"),
        auth=_build_section(AuthConfig, raw_data, "auth"),
        agent=_build_section(AgentConfig, raw_data, "agent"),
        sync=_build_section(SyncConfig, raw_data, "sync"),
        ui=_build_section(UiConfig, raw_data, "ui"),
    )
    return validate_config(config)


_BOOL_VALUES = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False}


def apply_env_overrides(config: AppConfig) -> AppConfig:
    """Apply ``MJKN_*`` environment variable overrides over a loaded ``AppConfig``."""
    db = DatabaseConfig(**asdict(config.database))
    bpjs = BpjsConfig(**asdict(config.bpjs))
    aplicares = AplicaresConfig(**asdict(config.aplicares))
    satusehat = SatuSehatConfig(**asdict(config.satusehat))
    orthanc = OrthancConfig(**asdict(config.orthanc))
    mwl = MwlConfig(**asdict(config.mwl))
    db_sync = DbSyncConfig(**asdict(config.db_sync))
    ticketing = TicketingConfig(**asdict(config.ticketing))
    evolution = EvolutionConfig(**asdict(config.evolution))
    telegram = TelegramConfig(**asdict(config.telegram))
    uptime = UptimeConfig(**asdict(config.uptime))
    analytics = AnalyticsConfig(**asdict(config.analytics))
    auth = AuthConfig(**asdict(config.auth))
    agent = AgentConfig(**asdict(config.agent))
    sync = SyncConfig(**asdict(config.sync))
    ui = UiConfig(**asdict(config.ui))

    env_map = (
        ("MJKN_DB_HOST", db, "host", str),
        ("MJKN_DB_PORT", db, "port", int),
        ("MJKN_DB_NAME", db, "database", str),
        ("MJKN_DB_USER", db, "user", str),
        ("MJKN_DB_PASSWORD", db, "password", str),
        ("MJKN_DB_CONNECT_TIMEOUT", db, "connect_timeout", int),
        ("MJKN_BPJS_BASE_URL", bpjs, "base_url", str),
        ("MJKN_BPJS_CONS_ID", bpjs, "cons_id", str),
        ("MJKN_BPJS_SECRET_KEY", bpjs, "secret_key", str),
        ("MJKN_BPJS_USER_KEY", bpjs, "user_key", str),
        ("MJKN_BPJS_TIMEOUT_SECONDS", bpjs, "timeout_seconds", int),
        ("MJKN_BPJS_VERIFY_SSL", bpjs, "verify_ssl", bool),
        ("MJKN_APLICARES_ENABLED", aplicares, "enabled", bool),
        ("MJKN_APLICARES_BASE_URL", aplicares, "base_url", str),
        ("MJKN_APLICARES_KODE_PPK", aplicares, "kode_ppk", str),
        ("MJKN_APLICARES_CONS_ID", aplicares, "cons_id", str),
        ("MJKN_APLICARES_SECRET_KEY", aplicares, "secret_key", str),
        ("MJKN_APLICARES_USER_KEY", aplicares, "user_key", str),
        ("MJKN_APLICARES_TIMEOUT_SECONDS", aplicares, "timeout_seconds", int),
        ("MJKN_APLICARES_VERIFY_SSL", aplicares, "verify_ssl", bool),
        ("MJKN_APLICARES_SYNC_INTERVAL_MINUTES", aplicares, "sync_interval_minutes", int),
        ("MJKN_APLICARES_UPDATE_LOCAL_TABLE", aplicares, "update_local_table", bool),
        ("MJKN_APLICARES_AVAILABILITY_MODE", aplicares, "availability_mode", str),
        ("MJKN_SATUSEHAT_ENABLED", satusehat, "enabled", bool),
        ("MJKN_SATUSEHAT_AUTH_URL", satusehat, "auth_url", str),
        ("MJKN_SATUSEHAT_FHIR_URL", satusehat, "fhir_url", str),
        ("MJKN_SATUSEHAT_ORGANIZATION_ID", satusehat, "organization_id", str),
        ("MJKN_SATUSEHAT_CLIENT_ID", satusehat, "client_id", str),
        ("MJKN_SATUSEHAT_CLIENT_SECRET", satusehat, "client_secret", str),
        ("MJKN_SATUSEHAT_TIMEOUT_SECONDS", satusehat, "timeout_seconds", int),
        ("MJKN_SATUSEHAT_VERIFY_SSL", satusehat, "verify_ssl", bool),
        ("MJKN_SATUSEHAT_FAST_INTERVAL_MINUTES", satusehat, "fast_interval_minutes", int),
        ("MJKN_SATUSEHAT_BATCH_INTERVAL_MINUTES", satusehat, "batch_interval_minutes", int),
        ("MJKN_SATUSEHAT_RUN_ON_STARTUP", satusehat, "run_on_startup", bool),
        ("MJKN_SATUSEHAT_SYNC_MEDICATION_MASTER", satusehat, "sync_medication_master", bool),
        ("MJKN_SATUSEHAT_REQUIRE_PAID_FOR_ENCOUNTER", satusehat, "require_paid_for_encounter", bool),
        ("MJKN_SATUSEHAT_STATE_DB_PATH", satusehat, "state_db_path", str),
        ("MJKN_SATUSEHAT_ALLERGY_MAPPING_PATH", satusehat, "allergy_mapping_path", str),
        ("MJKN_SATUSEHAT_MAX_WORKERS", satusehat, "max_workers", int),
        ("MJKN_SATUSEHAT_MAX_REQUESTS_PER_SECOND", satusehat, "max_requests_per_second", int),
        ("MJKN_ORTHANC_ENABLED", orthanc, "enabled", bool),
        ("MJKN_ORTHANC_URL", orthanc, "url", str),
        ("MJKN_ORTHANC_PORT", orthanc, "port", int),
        ("MJKN_ORTHANC_USERNAME", orthanc, "username", str),
        ("MJKN_ORTHANC_PASSWORD", orthanc, "password", str),
        ("MJKN_ORTHANC_MODALITY", orthanc, "modality", str),
        ("MJKN_ORTHANC_TIMEOUT_SECONDS", orthanc, "timeout_seconds", int),
        ("MJKN_ORTHANC_VERIFY_SSL", orthanc, "verify_ssl", bool),
        ("MJKN_ORTHANC_AUTO_UPDATE_ACCESSION", orthanc, "auto_update_accession", bool),
        ("MJKN_MWL_ENABLED", mwl, "enabled", bool),
        ("MJKN_MWL_WORKLIST_DIR", mwl, "worklist_dir", str),
        ("MJKN_MWL_MODALITY_AET_PATH", mwl, "modality_aet_path", str),
        ("MJKN_MWL_DEFAULT_AET", mwl, "default_aet", str),
        ("MJKN_MWL_INTERVAL_MINUTES", mwl, "interval_minutes", int),
        ("MJKN_MWL_LOOKBACK_DAYS", mwl, "lookback_days", int),
        ("MJKN_DB_SYNC_ENABLED", db_sync, "enabled", bool),
        ("MJKN_DB_SYNC_ALLOW_WRITE", db_sync, "allow_write", bool),
        ("MJKN_DB_SYNC_SAFE_MODE", db_sync, "safe_mode", bool),
        ("MJKN_DB_SYNC_ALLOWED_DB_HOSTS", db_sync, "allowed_db_hosts", str),
        ("MJKN_DB_SYNC_BACKUP_TIMEOUT_SECONDS", db_sync, "backup_timeout_seconds", int),
        ("SIDAI_TICKETING_ENABLED", ticketing, "enabled", bool),
        ("SIDAI_TICKETING_HOST", ticketing, "host", str),
        ("SIDAI_TICKETING_PORT", ticketing, "port", int),
        ("SIDAI_TICKETING_DB_NAME", ticketing, "database", str),
        ("SIDAI_TICKETING_USER", ticketing, "user", str),
        ("SIDAI_TICKETING_PASSWORD", ticketing, "password", str),
        ("SIDAI_TICKETING_CONNECT_TIMEOUT", ticketing, "connect_timeout", int),
        ("SIDAI_TICKETING_INCLUDE_INTERNAL", ticketing, "include_internal_comments", bool),
        ("SIDAI_TICKETING_WA_INSTANCE", ticketing, "wa_instance_name", str),
        ("SIDAI_TICKETING_WA_GROUP_JID", ticketing, "wa_group_jid", str),
        ("SIDAI_TICKETING_WA_SEND_ENABLED", ticketing, "wa_send_enabled", bool),
        ("SIDAI_TICKETING_WA_SEND_TIME", ticketing, "wa_send_time", str),
        ("SIDAI_TICKETING_WA_PAGI_TIME", ticketing, "wa_pagi_time", str),
        ("SIDAI_TICKETING_WA_SIANG_TIME", ticketing, "wa_siang_time", str),
        ("MJKN_EVOLUTION_ENABLED", evolution, "enabled", bool),
        ("MJKN_EVOLUTION_BASE_URL", evolution, "base_url", str),
        ("MJKN_EVOLUTION_API_KEY", evolution, "api_key", str),
        ("MJKN_EVOLUTION_INSTANCE_NAME", evolution, "instance_name", str),
        ("MJKN_EVOLUTION_TIMEOUT_SECONDS", evolution, "timeout_seconds", int),
        ("MJKN_EVOLUTION_VERIFY_SSL", evolution, "verify_ssl", bool),
        ("MJKN_EVOLUTION_STATE_DB_PATH", evolution, "state_db_path", str),
        ("MJKN_WA_ALERT_TELEGRAM_ENABLED", telegram, "enabled", bool),
        ("MJKN_WA_ALERT_TELEGRAM_BOT_TOKEN", telegram, "bot_token", str),
        ("MJKN_WA_ALERT_TELEGRAM_CHAT_ID", telegram, "chat_id", str),
        ("MJKN_WA_ALERT_TELEGRAM_THREAD_ID", telegram, "thread_id", str),
        ("MJKN_WA_ALERT_TIMEOUT_SECONDS", telegram, "timeout_seconds", int),
        ("MJKN_TELEGRAM_ENABLED", telegram, "enabled", bool),
        ("MJKN_TELEGRAM_BOT_TOKEN", telegram, "bot_token", str),
        ("MJKN_TELEGRAM_CHAT_ID", telegram, "chat_id", str),
        ("MJKN_TELEGRAM_THREAD_ID", telegram, "thread_id", str),
        ("MJKN_TELEGRAM_TIMEOUT_SECONDS", telegram, "timeout_seconds", int),
        ("MJKN_TELEGRAM_BOT_ENABLED", telegram, "bot_enabled", bool),
        ("MJKN_TELEGRAM_ALLOWED_USER_IDS", telegram, "allowed_user_ids", str),
        ("MJKN_UPTIME_ENABLED", uptime, "enabled", bool),
        ("MJKN_UPTIME_STATE_DB_PATH", uptime, "state_db_path", str),
        ("MJKN_UPTIME_INTERVAL_SECONDS", uptime, "default_interval_seconds", int),
        ("MJKN_UPTIME_TIMEOUT_SECONDS", uptime, "default_timeout_seconds", int),
        ("MJKN_UPTIME_FAILURE_THRESHOLD", uptime, "default_failure_threshold", int),
        ("MJKN_UPTIME_RETENTION_DAYS", uptime, "retention_days", int),
        ("MJKN_AUTH_ENABLED", auth, "enabled", bool),
        ("MJKN_AUTH_DB_PATH", auth, "state_db_path", str),
        ("MJKN_AUTH_SESSION_TTL_HOURS", auth, "session_ttl_hours", int),
        ("MJKN_AUTH_SESSION_IDLE_HOURS", auth, "session_idle_hours", int),
        ("MJKN_AUTH_AUDIT_RETENTION_DAYS", auth, "audit_retention_days", int),
        ("MJKN_AGENT_ENABLED", agent, "enabled", bool),
        ("MJKN_AGENT_DB_PATH", agent, "state_db_path", str),
        ("MJKN_AGENT_ENROLLMENT_KEY", agent, "enrollment_key", str),
        ("MJKN_AGENT_ADMIN_TOKEN", agent, "admin_token", str),
        ("MJKN_AGENT_METRICS_RETENTION_DAYS", agent, "metrics_retention_days", int),
        ("MJKN_AGENT_OFFLINE_ALERT_MINUTES", agent, "offline_alert_minutes", int),
        ("MJKN_AGENT_DISK_ALERT_ENABLED", agent, "disk_alert_enabled", bool),
        ("MJKN_AGENT_DISK_ALERT_PERCENT", agent, "disk_alert_percent", int),
        ("SIDAI_AGENT_ENABLED", agent, "enabled", bool),
        ("SIDAI_AGENT_DB_PATH", agent, "state_db_path", str),
        ("SIDAI_AGENT_ENROLLMENT_KEY", agent, "enrollment_key", str),
        ("SIDAI_AGENT_ADMIN_TOKEN", agent, "admin_token", str),
        ("SIDAI_AGENT_METRICS_RETENTION_DAYS", agent, "metrics_retention_days", int),
        ("SIDAI_AGENT_OFFLINE_ALERT_MINUTES", agent, "offline_alert_minutes", int),
        ("SIDAI_AGENT_DISK_ALERT_ENABLED", agent, "disk_alert_enabled", bool),
        ("SIDAI_AGENT_DISK_ALERT_PERCENT", agent, "disk_alert_percent", int),
        ("MJKN_SYNC_INTERVAL_MINUTES", sync, "interval_minutes", int),
        ("MJKN_SYNC_TRIGGER_SECOND", sync, "trigger_second", int),
        ("MJKN_SYNC_DAILY_RESET_TIME", sync, "daily_reset_time", str),
        ("MJKN_UI_MAX_LOG_LINES", ui, "max_log_lines", int),
    )

    for env_name, target_obj, attr_name, expected_type in env_map:
        raw_val = os.environ.get(env_name)
        if raw_val is None:
            continue
        try:
            if expected_type is bool:
                parsed: Any = _BOOL_VALUES[raw_val.strip().lower()]
            elif expected_type is int:
                parsed = int(raw_val.strip())
            else:
                parsed = raw_val
        except (KeyError, ValueError) as exc:
            raise ConfigError(f"Invalid value for env '{env_name}': {raw_val!r}") from exc
        setattr(target_obj, attr_name, parsed)

    return validate_config(
        AppConfig(
            database=db,
            bpjs=bpjs,
            aplicares=aplicares,
            satusehat=satusehat,
            orthanc=orthanc,
            mwl=mwl,
            db_sync=db_sync,
            ticketing=ticketing,
            evolution=evolution,
            telegram=telegram,
            uptime=uptime,
            analytics=analytics,
            auth=auth,
            agent=agent,
            sync=sync,
            ui=ui,
        )
    )


_SERVICE_OVERRIDES_LOCK = threading.RLock()

_NON_SECRET_SERVICE_FIELDS: dict[str, tuple[str, ...]] = {
    "database": ("connect_timeout",),
    "bpjs": ("timeout_seconds", "verify_ssl"),
    "aplicares": (
        "enabled",
        "kode_ppk",
        "timeout_seconds",
        "verify_ssl",
        "sync_interval_minutes",
        "update_local_table",
        "availability_mode",
    ),
    "satusehat": (
        "enabled",
        "timeout_seconds",
        "verify_ssl",
        "fast_interval_minutes",
        "batch_interval_minutes",
        "run_on_startup",
        "sync_medication_master",
        "require_paid_for_encounter",
        "max_workers",
        "max_requests_per_second",
    ),
    "orthanc": (
        "enabled",
        "modality",
        "timeout_seconds",
        "verify_ssl",
        "auto_update_accession",
    ),
    "mwl": (
        "enabled",
        "worklist_dir",
        "modality_aet_path",
        "default_aet",
        "interval_minutes",
        "lookback_days",
    ),
    "db_sync": ("backup_timeout_seconds",),
    "ticketing": ("connect_timeout", "include_internal_comments", "wa_group_jid", "wa_send_enabled", "wa_pagi_time", "wa_siang_time"),
    "evolution": (
        "enabled",
        "instance_name",
        "timeout_seconds",
        "verify_ssl",
    ),
    "telegram": (
        "enabled",
        "chat_id",
        "thread_id",
        "timeout_seconds",
        "bot_enabled",
        "allowed_user_ids",
    ),
    "uptime": (
        "enabled",
        "default_interval_seconds",
        "default_timeout_seconds",
        "default_failure_threshold",
        "retention_days",
    ),
    "sync": ("interval_minutes", "trigger_second", "daily_reset_time"),
    "ui": ("max_log_lines",),
}


def resolve_service_overrides_path(config_path: Path | None = None) -> Path:
    """Resolve writable JSON path for non-secret UI service overrides."""
    env_path = os.environ.get("MJKN_SERVICE_OVERRIDES_PATH", "").strip()
    if env_path:
        return Path(env_path)
    if Path("/app/data").is_dir():
        return Path("/app/data/service_overrides.json")
    base_dir = Path(config_path).resolve().parent if config_path is not None else default_config_path().parent
    return base_dir / "data" / "service_overrides.json"


def apply_service_overrides_dict(config: AppConfig, raw_overrides: dict[str, Any]) -> AppConfig:
    """Overlay whitelisted non-secret service settings onto ``config`` and validate."""
    updated = copy.deepcopy(config)
    for section_name, allowed_fields in _NON_SECRET_SERVICE_FIELDS.items():
        raw_section = raw_overrides.get(section_name)
        if not isinstance(raw_section, dict):
            continue
        target_obj = getattr(updated, section_name)
        for field_name in allowed_fields:
            if field_name not in raw_section:
                continue
            current_val = getattr(target_obj, field_name)
            validated = _validate_value(
                raw_section[field_name],
                type(current_val),
                f"{section_name}.{field_name}",
            )
            setattr(target_obj, field_name, validated)
    return validate_config(updated)


def load_service_overrides(path: Path | None = None) -> dict[str, Any]:
    """Load persisted non-secret UI service overrides, returning ``{}`` if missing."""
    target = Path(path) if path is not None else resolve_service_overrides_path()
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to read service overrides '{target}': {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Invalid service overrides root in '{target}': expected object")
    return raw


def save_service_overrides(
    base_config: AppConfig,
    raw_payload: dict[str, Any],
    path: Path | None = None,
) -> AppConfig:
    """Validate and persist whitelisted non-secret UI service settings atomically."""
    if not isinstance(raw_payload, dict):
        raise ConfigError("Service overrides payload must be a JSON object")

    with _SERVICE_OVERRIDES_LOCK:
        existing = load_service_overrides(path)
        merged: dict[str, Any] = {}
        for section_name, allowed_fields in _NON_SECRET_SERVICE_FIELDS.items():
            section_out: dict[str, Any] = {}
            prev_sec = existing.get(section_name)
            if isinstance(prev_sec, dict):
                for f_name in allowed_fields:
                    if f_name in prev_sec:
                        section_out[f_name] = prev_sec[f_name]
            new_sec = raw_payload.get(section_name)
            if isinstance(new_sec, dict):
                for f_name in allowed_fields:
                    if f_name in new_sec:
                        section_out[f_name] = new_sec[f_name]
            if section_out:
                merged[section_name] = section_out

        validated_cfg = apply_service_overrides_dict(base_config, merged)
        target = Path(path) if path is not None else resolve_service_overrides_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f"{target.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(json.dumps(merged, indent=2, ensure_ascii=False))
        os.replace(tmp_path, target)
        return validated_cfg


def load_runtime_config(path: Path | None = None) -> AppConfig:
    """Load config from JSON file, overlay ``MJKN_*`` env, then overlay UI service overrides."""
    target = Path(path) if path is not None else default_config_path()
    base = load_config(target)
    with_env = apply_env_overrides(base)
    overrides = load_service_overrides(resolve_service_overrides_path(target if path is not None else None))
    if not overrides:
        return with_env
    return apply_service_overrides_dict(with_env, overrides)


def sanitize_config_for_display(config: AppConfig) -> dict[str, Any]:
    """Return a non-sensitive dictionary view of configuration for Web UI read-only display."""
    return {
        "database": {
            "host": config.database.host,
            "port": config.database.port,
            "database": config.database.database,
            "user": config.database.user,
            "has_password": bool(config.database.password),
            "connect_timeout": config.database.connect_timeout,
        },
        "bpjs": {
            "base_url": config.bpjs.base_url,
            "environment": "DEV" if "dev" in config.bpjs.base_url.lower() else "PROD",
            "has_cons_id": bool(config.bpjs.cons_id),
            "has_secret_key": bool(config.bpjs.secret_key),
            "has_user_key": bool(config.bpjs.user_key),
            "timeout_seconds": config.bpjs.timeout_seconds,
            "verify_ssl": config.bpjs.verify_ssl,
        },
        "aplicares": {
            "enabled": config.aplicares.enabled,
            "base_url": config.aplicares.base_url,
            "environment": (
                "DEV"
                if any(tok in config.aplicares.base_url.lower() for tok in ("dev", "dvlp"))
                else "PROD"
            ),
            "kode_ppk": config.aplicares.kode_ppk,
            "has_cons_id": bool(config.aplicares.cons_id),
            "has_secret_key": bool(config.aplicares.secret_key),
            "has_user_key": bool(config.aplicares.user_key),
            "timeout_seconds": config.aplicares.timeout_seconds,
            "verify_ssl": config.aplicares.verify_ssl,
            "sync_interval_minutes": config.aplicares.sync_interval_minutes,
            "update_local_table": config.aplicares.update_local_table,
            "availability_mode": config.aplicares.availability_mode,
        },
        "satusehat": {
            "enabled": config.satusehat.enabled,
            "auth_url": config.satusehat.auth_url,
            "fhir_url": config.satusehat.fhir_url,
            "environment": (
                "STAGING"
                if any(tok in config.satusehat.fhir_url.lower() for tok in ("stg", "staging", "dev"))
                else "PROD"
            ),
            "has_organization_id": bool(config.satusehat.organization_id),
            "has_client_id": bool(config.satusehat.client_id),
            "has_client_secret": bool(config.satusehat.client_secret),
            "timeout_seconds": config.satusehat.timeout_seconds,
            "verify_ssl": config.satusehat.verify_ssl,
            "fast_interval_minutes": config.satusehat.fast_interval_minutes,
            "batch_interval_minutes": config.satusehat.batch_interval_minutes,
            "run_on_startup": config.satusehat.run_on_startup,
            "sync_medication_master": config.satusehat.sync_medication_master,
            "require_paid_for_encounter": config.satusehat.require_paid_for_encounter,
            "state_db_path": config.satusehat.state_db_path,
            "allergy_mapping_path": config.satusehat.allergy_mapping_path,
            "max_workers": config.satusehat.max_workers,
            "max_requests_per_second": config.satusehat.max_requests_per_second,
        },
        "orthanc": {
            "enabled": config.orthanc.enabled,
            "url": config.orthanc.url,
            "port": config.orthanc.port,
            "has_username": bool(config.orthanc.username),
            "has_password": bool(config.orthanc.password),
            "modality": config.orthanc.modality,
            "timeout_seconds": config.orthanc.timeout_seconds,
            "verify_ssl": config.orthanc.verify_ssl,
            "auto_update_accession": config.orthanc.auto_update_accession,
        },
        "mwl": asdict(config.mwl),
        "db_sync": asdict(config.db_sync),
        "ticketing": {
            "enabled": config.ticketing.enabled,
            "host": config.ticketing.host,
            "port": config.ticketing.port,
            "database": config.ticketing.database,
            "user": config.ticketing.user,
            "has_password": bool(config.ticketing.password),
            "connect_timeout": config.ticketing.connect_timeout,
            "include_internal_comments": config.ticketing.include_internal_comments,
            "wa_instance_name": config.ticketing.wa_instance_name,
            "wa_group_jid": config.ticketing.wa_group_jid,
            "wa_send_enabled": config.ticketing.wa_send_enabled,
            "wa_pagi_time": config.ticketing.wa_pagi_time,
            "wa_siang_time": config.ticketing.wa_siang_time,
        },
        "evolution": {
            "enabled": config.evolution.enabled,
            "base_url": config.evolution.base_url,
            "instance_name": config.evolution.instance_name,
            "has_api_key": bool(config.evolution.api_key),
            "timeout_seconds": config.evolution.timeout_seconds,
            "verify_ssl": config.evolution.verify_ssl,
            "state_db_path": config.evolution.state_db_path,
        },
        "telegram": {
            "enabled": config.telegram.enabled,
            "has_bot_token": bool(config.telegram.bot_token),
            "chat_id": config.telegram.chat_id,
            "thread_id": config.telegram.thread_id,
            "timeout_seconds": config.telegram.timeout_seconds,
            "bot_enabled": config.telegram.bot_enabled,
            "allowed_user_ids": config.telegram.allowed_user_ids,
        },
        "uptime": asdict(config.uptime),
        "auth": {
            "enabled": config.auth.enabled,
            "session_ttl_hours": config.auth.session_ttl_hours,
            "session_idle_hours": config.auth.session_idle_hours,
            "audit_retention_days": config.auth.audit_retention_days,
        },
        "agent": {
            "enabled": config.agent.enabled,
            "has_enrollment_key": bool(config.agent.enrollment_key),
            "has_admin_token": bool(config.agent.admin_token),
            "metrics_retention_days": config.agent.metrics_retention_days,
            "offline_alert_minutes": config.agent.offline_alert_minutes,
            "disk_alert_enabled": config.agent.disk_alert_enabled,
            "disk_alert_percent": config.agent.disk_alert_percent,
        },
        "sync": asdict(config.sync),
        "ui": asdict(config.ui),
    }
