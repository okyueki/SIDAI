"""Interactive Telegram Bot Dept IT built on aiogram v3 with strict allowlist & anti-log-bloat."""

from __future__ import annotations

import asyncio
from datetime import date
import logging
import time
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from mobilejkn.config import TelegramConfig
from mobilejkn.services.wa_queries import fetch_daily_patient_summary


def configure_quiet_aiogram_logging() -> None:
    """Suppress verbose per-update aiogram INFO logs to prevent log bloat."""
    for logger_name in ("aiogram", "aiogram.event", "aiogram.dispatcher", "aiogram.middlewares"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)


def parse_allowed_user_ids(raw: str) -> set[str]:
    """Parse comma/whitespace-separated Telegram user IDs."""
    return {
        tok.strip()
        for tok in str(raw or "").replace(";", ",").replace(" ", ",").split(",")
        if tok.strip()
    }


def is_authorized_sender(
    *,
    chat_id: int | str | None,
    user_id: int | str | None,
    thread_id: int | str | None,
    config: TelegramConfig,
) -> bool:
    """Allow messages from configured IT group (with optional thread) or explicit user IDs."""
    allowed_users = parse_allowed_user_ids(config.allowed_user_ids)
    if user_id is not None and str(user_id) in allowed_users:
        return True

    configured_chat = config.chat_id.strip()
    if configured_chat and chat_id is not None and str(chat_id) == configured_chat:
        configured_thread = config.thread_id.strip()
        if configured_thread:
            return thread_id is not None and str(thread_id) == configured_thread
        return True

    return False


def build_main_menu_keyboard() -> InlineKeyboardMarkup:
    """Build inline keyboard menu for Dept IT quick actions."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📡 Uptime Target", callback_data="cb:uptime"),
                InlineKeyboardButton(text="⚙️ Status Service", callback_data="cb:status"),
            ],
            [
                InlineKeyboardButton(text="💬 Cek WA", callback_data="cb:cekwa"),
                InlineKeyboardButton(text="🏥 Pasien Hari Ini", callback_data="cb:pasien"),
            ],
            [
                InlineKeyboardButton(text="🛏️ BOR Ranap", callback_data="cb:bor"),
                InlineKeyboardButton(text="🚑 Zona IGD", callback_data="cb:igd"),
            ],
        ]
    )


def format_uptime_text(snapshot: dict[str, Any]) -> str:
    summary = snapshot.get("summary", {})
    targets = snapshot.get("targets", [])
    lines = [
        "<b>📡 Monitor Uptime Dept IT</b>",
        (
            f"Total: <b>{summary.get('total', 0)}</b> | "
            f"UP: <b>{summary.get('up', 0)}</b> | "
            f"DOWN: <b>{summary.get('down', 0)}</b> | "
            f"Nonaktif: <b>{summary.get('disabled', 0)}</b>"
        ),
        "",
    ]
    if not targets:
        lines.append("Belum ada target monitor terdaftar.")
        return "\n".join(lines)

    for item in targets:
        if not item.get("enabled"):
            icon = "⏸️"
            detail = "Nonaktif"
        elif item.get("status") == "UP":
            icon = "🟢"
            ms = item.get("last_latency_ms")
            detail = f"UP ({ms:.0f} ms)" if isinstance(ms, (int, float)) else "UP"
        elif item.get("status") == "DOWN":
            icon = "🔴"
            err = item.get("last_error") or "Unreachable"
            detail = f"DOWN ({err})"
        else:
            icon = "⚪"
            detail = "Belum dicek"
        lines.append(f"{icon} <b>{item.get('name')}</b> — {detail}")
    return "\n".join(lines)


def format_service_status_text(snapshot: dict[str, Any]) -> str:
    db_ok = snapshot.get("db_connected")
    db_badge = "🟢 Terhubung" if db_ok else "🔴 Terputus"
    workers = [
        ("Antrean MJKN", snapshot.get("worker_running")),
        ("Aplicares Bed", snapshot.get("aplicares_running")),
        ("SatuSehat", snapshot.get("satusehat_running")),
        ("Orthanc / MWL", snapshot.get("orthanc_running") or snapshot.get("mwl_running")),
        ("WA Report", snapshot.get("wa_running")),
        ("Uptime & Bot", snapshot.get("uptime_running")),
    ]
    lines = [
        "<b>⚙️ Status Service SIMRS-MJKN</b>",
        f"Database Khanza: {db_badge}",
        f"Mode: <code>{snapshot.get('environment', '-')}</code> | Versi: <code>{snapshot.get('version', '-')}</code>",
        "",
    ]
    for label, active in workers:
        lines.append(f"{'🟢' if active else '⚪'} {label}: {'Aktif' if active else 'Nonaktif'}")
    return "\n".join(lines)


def format_cekwa_text(conn_state: str, schedule: dict[str, Any] | None) -> str:
    state_norm = str(conn_state or "unknown").lower()
    icon = "🟢" if state_norm == "open" else "🟡" if state_norm in {"connecting", "syncing"} else "🔴"
    sched_text = "Belum dijadwalkan hari ini"
    if schedule:
        sched_text = (
            f"Status: <b>{schedule.get('status', '-')}</b> | "
            f"Target jam: <code>{schedule.get('planned_send_at', '-')}</code>"
        )
    return "\n".join(
        [
            "<b>💬 Status Evolution WhatsApp</b>",
            f"Koneksi Instance: {icon} <code>{conn_state}</code>",
            f"Jadwal Laporan Hari Ini: {sched_text}",
        ]
    )


def format_pasien_text(summary: dict[str, Any], focus: str = "all") -> str:
    ralan = summary.get("ralan", {})
    ranap = summary.get("ranap", {})
    igd = summary.get("igd", {})
    tgl = summary.get("report_date", "-")

    if focus == "bor":
        return "\n".join(
            [
                f"<b>🛏️ BOR Rawat Inap ({tgl})</b>",
                f"Tempat Tidur: <b>{ranap.get('total_beds', 0)}</b>",
                f"Dirawat: <b>{ranap.get('occupied', 0)}</b> | Kosong: <b>{ranap.get('vacant', 0)}</b>",
                f"BOR: <b>{ranap.get('bor_pct', 0)}%</b>",
                f"Masuk: {ranap.get('masuk', 0)} | Pulang: {ranap.get('pulang', 0)} | Lama: {ranap.get('lama', 0)}",
            ]
        )

    if focus == "igd":
        triase = igd.get("triase", {})
        triase_line = (
            f"Hijau {triase.get('Hijau', 0)} | "
            f"Kuning {triase.get('Kuning', 0)} | "
            f"Resusitasi {triase.get('Resusitasi', 0)} | "
            f"Kritis {triase.get('Kritis', 0)}"
        )
        return "\n".join(
            [
                f"<b>🚑 Ringkasan IGD ({tgl})</b>",
                f"Total IGD: <b>{igd.get('total', 0)}</b> (Ralan: {igd.get('ralan', 0)} | Ranap: {igd.get('ranap', 0)})",
                f"Zona Triase: {triase_line}",
            ]
        )

    return "\n".join(
        [
            f"<b>🏥 Ringkasan Pasien Hari Ini ({tgl})</b>",
            f"• Rawat Jalan: <b>{ralan.get('total', 0)}</b> pasien",
            f"• Rawat Inap: <b>{ranap.get('occupied', 0)}/{ranap.get('total_beds', 0)}</b> (BOR <b>{ranap.get('bor_pct', 0)}%</b>)",
            f"• IGD: <b>{igd.get('total', 0)}</b> pasien (Ralan {igd.get('ralan', 0)} | Ranap {igd.get('ranap', 0)})",
        ]
    )


def create_bot_router(runner: Any) -> Router:
    """Create aiogram v3 Router bound to ``SyncRunner``."""
    router = Router(name="dept_it_bot")

    def _allowed_message(msg: Message) -> bool:
        return is_authorized_sender(
            chat_id=msg.chat.id if msg.chat else None,
            user_id=msg.from_user.id if msg.from_user else None,
            thread_id=msg.message_thread_id,
            config=runner.config.telegram,
        )

    def _allowed_callback(cb: CallbackQuery) -> bool:
        msg = cb.message
        return is_authorized_sender(
            chat_id=msg.chat.id if msg and msg.chat else None,
            user_id=cb.from_user.id if cb.from_user else None,
            thread_id=getattr(msg, "message_thread_id", None) if msg else None,
            config=runner.config.telegram,
        )

    async def _build_response_for_action(action: str) -> str:
        if action == "uptime":
            if runner.uptime_store is None:
                return "Monitor Uptime belum aktif."
            return format_uptime_text(runner.uptime_store.get_status_snapshot())
        if action == "status":
            return format_service_status_text(runner.get_snapshot())
        if action == "cekwa":
            if not runner.config.evolution.enabled:
                return "Evolution WhatsApp API sedang nonaktif."
            state = await asyncio.to_thread(runner.wa_evolution.get_connection_state)
            sched = (
                runner.wa_state.get_schedule(date.today().isoformat())
                if runner.wa_state is not None
                else None
            )
            return format_cekwa_text(state, sched)
        if action in {"pasien", "bor", "igd"}:
            settings = runner.wa_state.get_settings() if runner.wa_state is not None else {}
            summary = await asyncio.to_thread(
                fetch_daily_patient_summary,
                runner.db,
                date.today(),
                settings,
            )
            return format_pasien_text(summary, focus=action)
        return (
            "<b>🤖 Bot Dept IT SIMRS-MJKN</b>\n"
            "Pilih menu di bawah atau gunakan perintah:\n"
            "/uptime, /status, /cekwa, /pasien, /bor, /igd"
        )

    @router.message(Command("start", "menu", "help", "uptime", "status", "cekwa", "pasien", "bor", "igd"))
    async def cmd_dispatch(message: Message, command: CommandObject) -> None:
        if not _allowed_message(message):
            return
        action = "menu" if command.command in {"start", "menu", "help"} else command.command
        await message.answer(
            await _build_response_for_action(action),
            reply_markup=build_main_menu_keyboard(),
        )

    @router.callback_query(F.data.startswith("cb:"))
    async def handle_menu_callback(callback: CallbackQuery) -> None:
        if not _allowed_callback(callback):
            await callback.answer()
            return
        action = (callback.data or "").split(":", 1)[1]
        text = await _build_response_for_action(action)
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_main_menu_keyboard())
        await callback.answer()

    return router


async def run_telegram_bot_loop(runner: Any, stop_event: asyncio.Event) -> None:
    """Run aiogram v3 long-polling until ``stop_event`` is set, with quiet backoff."""
    configure_quiet_aiogram_logging()
    token = runner.config.telegram.bot_token.strip()
    if not token:
        return

    backoff = 2.0
    last_error_log = 0.0

    while not stop_event.is_set():
        bot = Bot(
            token=token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        dp = Dispatcher()
        dp.include_router(create_bot_router(runner))

        polling_task = asyncio.create_task(
            dp.start_polling(bot, handle_signals=False, polling_timeout=20)
        )
        stop_wait_task = asyncio.create_task(stop_event.wait())
        try:
            done, pending = await asyncio.wait(
                {polling_task, stop_wait_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if stop_wait_task in done:
                await dp.stop_polling()
                break
            # Polling exited unexpectedly; inspect exception if any.
            exc = polling_task.exception()
            if exc is not None:
                raise exc
            backoff = 2.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            now_m = time.monotonic()
            if now_m - last_error_log >= 300.0:
                last_error_log = now_m
                runner._record_uptime_event(
                    "ERROR",
                    f"Telegram Bot polling error (backoff {int(backoff)}s): {exc}",
                )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                backoff = min(60.0, backoff * 2.0)
        finally:
            await bot.session.close()
