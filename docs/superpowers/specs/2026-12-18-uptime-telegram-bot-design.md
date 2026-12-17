# Design Spec: Uptime Monitor & Telegram Bot Dept IT

**Date:** 2026-12-18
**Project:** `Service_SIMRS_MJKN-Docker`
**Status:** Approved

---

## 1. Overview & Goals

Build an integrated, lightweight **Uptime Monitor** and **Telegram Bot Dept IT** directly inside the existing `Service_SIMRS_MJKN-Docker` Python/FastAPI service:
1. Continuously monitor critical hospital/bridging endpoints (MySQL Khanza, Evolution API, Orthanc, BPJS, SatuSehat, plus custom TCP/HTTP targets) using async probing (`aiohttp` + `asyncio.open_connection`).
2. Provide an interactive **Telegram Bot Dept IT** using **`aiogram` v3** (long-polling) so authorized IT staff can query uptime, service status, WhatsApp connection, and read-only patient/BOR/IGD stats directly from Telegram.
3. Enforce **strict anti-log-bloat guardrails** so log files and SQLite state never grow unbounded in production.
4. Keep **zero new tables** in the Khanza MySQL database; store all monitor targets, state, and incident history in an isolated SQLite database (`/app/data/uptime.db`, WAL mode).

---

## 2. Architecture & Component Design

### 2.1 Configuration (`src/mobilejkn/config.py`)

Add `UptimeConfig` dataclass to `AppConfig`:
- `enabled: bool = False` (`MJKN_UPTIME_ENABLED`)
- `state_db_path: str = "data/uptime.db"` (`MJKN_UPTIME_STATE_DB_PATH`)
- `default_interval_seconds: int = 60` (`MJKN_UPTIME_INTERVAL_SECONDS`, min `10`)
- `default_timeout_seconds: int = 5` (`MJKN_UPTIME_TIMEOUT_SECONDS`, min `1`, max `30`)
- `default_failure_threshold: int = 3` (`MJKN_UPTIME_FAILURE_THRESHOLD`, min `1`, max `20`)
- `retention_days: int = 30` (`MJKN_UPTIME_RETENTION_DAYS`, min `1`, max `365`)

Extend `TelegramConfig`:
- `bot_enabled: bool = False` (`MJKN_TELEGRAM_BOT_ENABLED`)
- `allowed_user_ids: str = ""` (`MJKN_TELEGRAM_ALLOWED_USER_IDS`, comma-separated Telegram user IDs)

Both `UptimeConfig` non-secret fields and `TelegramConfig.bot_enabled` / `TelegramConfig.allowed_user_ids` are editable via `09 Diagnostik & Config` (card #9) and `PUT /api/config/services` (persisted in `data/service_overrides.json`). `telegram.bot_token` remains a secret only configurable via `config.json` or `.env`.

### 2.2 Uptime State Store (`src/mobilejkn/services/uptime_state.py`)

SQLite database at `uptime.state_db_path` (`WAL` mode, `busy_timeout=5000`):
1. `uptime_targets`:
   - `id TEXT PRIMARY KEY` (e.g. `sys:mysql`, `sys:evolution`, `sys:orthanc`, `sys:bpjs`, `sys:satusehat`, or `custom:<uuid>`)
   - `name TEXT NOT NULL`
   - `kind TEXT NOT NULL` (`"tcp"` or `"http"`)
   - `target TEXT NOT NULL` (host:port or URL)
   - `interval_seconds INTEGER NOT NULL`
   - `timeout_seconds INTEGER NOT NULL`
   - `failure_threshold INTEGER NOT NULL`
   - `enabled INTEGER NOT NULL DEFAULT 1`
   - `is_system INTEGER NOT NULL DEFAULT 0`
   - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`
2. `uptime_state` (1 row per target, updated in-place — never appended per check):
   - `target_id TEXT PRIMARY KEY`
   - `status TEXT NOT NULL` (`"UNKNOWN"`, `"UP"`, `"DOWN"`)
   - `consecutive_failures INTEGER NOT NULL DEFAULT 0`
   - `last_checked_at TEXT`, `last_latency_ms REAL`, `last_error TEXT`
   - `last_status_change_at TEXT`, `down_since TEXT`
3. `uptime_incidents` (only state transitions `UP -> DOWN` and `DOWN -> RECOVERED`):
   - `id INTEGER PRIMARY KEY AUTOINCREMENT`
   - `target_id TEXT NOT NULL`, `target_name TEXT NOT NULL`
   - `event TEXT NOT NULL` (`"DOWN"` or `"RECOVERED"`)
   - `started_at TEXT NOT NULL`, `resolved_at TEXT`
   - `duration_seconds INTEGER`, `detail TEXT`
   - Auto-pruned: rows older than `retention_days` (default 30) deleted periodically.

System targets auto-imported from `AppConfig` on startup / config reload:
- `sys:mysql` (TCP `db.host:db.port`)
- `sys:evolution` (HTTP `evolution.base_url`, when configured)
- `sys:orthanc` (HTTP `satusehat.orthanc_url`, when configured)
- `sys:bpjs` (HTTP `bpjs.base_url`, when configured)
- `sys:satusehat` (HTTP `satusehat.base_url`, when configured)

### 2.3 Async Uptime Prober (`src/mobilejkn/services/uptime_prober.py`)

- Uses `asyncio.open_connection` for `tcp` targets and a shared `aiohttp.ClientSession` for `http` targets.
- Bounded concurrency via `asyncio.Semaphore(10)`.
- Returns `(ok: bool, latency_ms: float, error: str | None)`.
- On state transitions (`UP -> DOWN` after `failure_threshold` consecutive failures, or `DOWN -> RECOVERED`), logs a single event to `runner.record_sync_event(..., category="uptime")` and sends a Telegram alert via `TelegramAlertClient.send_alert(...)` if `telegram.enabled` is true.
- **Anti-Log-Bloat:** Normal `UP` checks NEVER write to stdout or append rows to `uptime_incidents`.

### 2.4 Telegram Bot Dept IT (`src/mobilejkn/whatsapp/telegram_bot.py`)

- Built with **`aiogram` v3** (`Bot`, `Dispatcher`, `Router`, inline keyboards).
- **Access Control Filter:** Only processes messages/callbacks from:
  - Configured IT group/chat (`telegram.chat_id`, optional `thread_id` check), OR
  - Any user ID listed in `telegram.allowed_user_ids`.
  - Unknown senders are silently ignored without touching Khanza DB.
- **Commands & Inline Menu:**
  - `/start`, `/menu`, `/help`: Show Dept IT menu with inline keyboard buttons.
  - `/uptime`: Live summary of all monitored targets (UP/DOWN, latency, downtime duration).
  - `/status`: `runner.get_snapshot()` summary (DB connection, worker states, next sync).
  - `/cekwa`: Evolution API connection state + today's WA daily report schedule status.
  - `/pasien`, `/bor`, `/igd`: Read-only Khanza stats via `fetch_daily_patient_summary` executed in `asyncio.to_thread()`.
- **Anti-Log-Bloat:**
  - `aiogram.event` and `aiogram.dispatcher` loggers forced to `WARNING`.
  - Polling exceptions use exponential backoff (up to 60s) and throttled error logging (max 1 log per 5 minutes).

### 2.5 Worker Integration, REST API & Dashboard UI

- **Worker (`src/mobilejkn/runner.py`):** Dedicated daemon thread `uptime-bot-runner` running its own `asyncio` event loop when `uptime.enabled` or `telegram.bot_enabled` is true. Reloads cleanly on `apply_runtime_config()` and stops cleanly in `stop()` / `close_resources()`.
- **REST Routes (`src/mobilejkn/web/uptime_routes.py`):**
  - `GET /api/uptime/status`
  - `POST /api/uptime/targets`, `PUT /api/uptime/targets/{target_id}`, `DELETE /api/uptime/targets/{target_id}`
  - `POST /api/uptime/check-now`
  - `GET /api/uptime/incidents`
- **Dashboard UI (`index.html`, `app.js`, `uptime.js`):**
  - New sidebar tab **`11 Uptime & Bot IT`** with KPI cards, targets table, add/edit custom target form, "Cek Sekarang" button, and recent incidents table.
  - Card #9 in **`09 Diagnostik & Config`** updated with `Bot IT Aktif` toggle and `Allowed User IDs` field.
