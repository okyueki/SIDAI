"""Orchestrator for daily randomized WA patient reporting, anti-ban checks, and alerts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
import hashlib
import random
import time
from typing import Any

from mobilejkn.db.connection import DatabaseManager
from mobilejkn.services.wa_queries import fetch_daily_patient_summary
from mobilejkn.services.wa_scheduler import evaluate_schedule_due, generate_random_send_time
from mobilejkn.services.wa_state import WaStateStore
from mobilejkn.services.wa_template import build_template_context, render_with_similarity_guard
from mobilejkn.whatsapp.evolution_client import EvolutionApiError, EvolutionClient
from mobilejkn.whatsapp.telegram_alert import TelegramAlertClient


def compute_typing_delay_ms(text: str, rng: random.Random | None = None) -> int:
    """Compute proportional human-like composing delay in milliseconds (4-14s + jitter)."""
    rand = rng or random.SystemRandom()
    base = max(4000, min(14000, len(text) * 40))
    jitter = rand.randint(-1000, 1500)
    return max(3000, base + jitter)


def _metrics_snapshot(summaries: dict[str, Any]) -> dict[str, Any]:
    ralan = summaries.get("ralan") or {}
    ranap = summaries.get("ranap") or {}
    igd = summaries.get("igd") or {}
    return {
        "ralan_total": int(ralan.get("total") or 0),
        "ranap_tt": int(ranap.get("tt_aktif") or 0),
        "ranap_dirawat": int(ranap.get("pasien_dirawat") or 0),
        "ranap_bor": float(ranap.get("bor") or 0.0),
        "ranap_masuk": int(ranap.get("masuk") or 0),
        "ranap_pulang": int(ranap.get("pulang") or 0),
        "igd_total": int(igd.get("total") or 0),
    }


class WaReportEngine:
    """Coordinates Khanza queries, anti-ban pre-flight guards, Evolution API, and Telegram alerts."""

    def __init__(
        self,
        db: DatabaseManager,
        state: WaStateStore,
        evolution: EvolutionClient,
        alert_client: TelegramAlertClient,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._db = db
        self._state = state
        self._evolution = evolution
        self._alert = alert_client
        self._sleep = sleep_fn
        self._rng = rng or random.SystemRandom()

    def ensure_today_schedule(self, now: datetime) -> dict[str, Any] | None:
        """Create today's randomized pending schedule if active and not yet scheduled."""
        settings = self._state.get_settings()
        if not settings["enabled"] or not self._evolution.is_configured:
            return None
        if now.weekday() not in set(settings["active_days"]):
            return None

        today_str = now.date().isoformat()
        self._state.recover_stale_sending(today_str)
        existing = self._state.get_schedule(today_str)
        if existing is not None:
            return existing

        yesterday_str = (now.date() - timedelta(days=1)).isoformat()
        prev = self._state.get_schedule(yesterday_str)
        prev_dt = datetime.fromisoformat(prev["scheduled_at"]) if prev and prev.get("scheduled_at") else None

        target_dt = generate_random_send_time(
            now.date(),
            settings["window_start"],
            settings["window_end"],
            previous_scheduled_at=prev_dt,
            rng=self._rng,
        )
        return self._state.upsert_pending_schedule(today_str, target_dt.isoformat(timespec="seconds"))

    def reroll_today_schedule(self, now: datetime) -> dict[str, Any]:
        """Re-randomize today's target send time while status is still pending."""
        settings = self._state.get_settings()
        today_str = now.date().isoformat()
        self._state.recover_stale_sending(today_str)
        existing = self._state.get_schedule(today_str)
        if existing is not None and existing["status"] != "pending":
            raise ValueError(f"Jadwal hari ini berstatus '{existing['status']}', tidak bisa diacak ulang.")

        yesterday_str = (now.date() - timedelta(days=1)).isoformat()
        prev = self._state.get_schedule(yesterday_str)
        prev_dt = datetime.fromisoformat(prev["scheduled_at"]) if prev and prev.get("scheduled_at") else None
        target_dt = generate_random_send_time(
            now.date(),
            settings["window_start"],
            settings["window_end"],
            previous_scheduled_at=prev_dt,
            rng=self._rng,
        )
        iso_val = target_dt.isoformat(timespec="seconds")
        if existing is None:
            return self._state.upsert_pending_schedule(today_str, iso_val)
        self._state.update_pending_scheduled_at(today_str, iso_val)
        updated = self._state.get_schedule(today_str)
        assert updated is not None
        return updated

    def _build_rendered_messages(
        self,
        report_date: date,
        now: datetime,
        settings: dict[str, Any],
    ) -> tuple[dict[str, Any], list[tuple[str, str, float]]]:
        filters = settings["khanza_filters"]
        summaries = fetch_daily_patient_summary(self._db, report_date, filters)
        context = build_template_context(report_date, now, summaries, filters)
        templates = self._state.get_template_map()
        threshold = float(settings.get("similarity_threshold") or 0.85)

        if settings["delivery_mode"] == "split":
            sections = [s for s in settings.get("split_sections", []) if s in {"ralan", "ranap", "igd"}]
            if not sections:
                sections = ["ralan", "ranap", "igd"]
        else:
            sections = ["combined"]

        messages: list[tuple[str, str, float]] = []
        for sec in sections:
            tpl = templates.get(sec) or templates["combined"]
            recent_previews = self._state.get_recent_sent_texts_for_section(sec, limit=7)
            text, sim_score = render_with_similarity_guard(
                tpl["body_template"],
                tpl["greetings"],
                tpl["closings"],
                context,
                recent_previews,
                threshold=threshold,
                rng=self._rng,
            )
            messages.append((sec, text, sim_score))
        return summaries, messages

    def preview_report(self, report_date: date, now: datetime | None = None) -> dict[str, Any]:
        """Query Khanza and render preview text + similarity score without sending."""
        current = now or datetime.now()
        settings = self._state.get_settings()
        summaries, messages = self._build_rendered_messages(report_date, current, settings)
        return {
            "report_date": report_date.isoformat(),
            "delivery_mode": settings["delivery_mode"],
            "messages": [
                {"section": sec, "text": txt, "similarity_score": sim}
                for sec, txt, sim in messages
            ],
            "metrics": _metrics_snapshot(summaries),
        }

    def _send_fallback_alert(self, title: str, detail: str) -> bool:
        res = self._alert.send_alert(title, detail)
        return bool(res.get("ok"))

    def _record_blocked_telemetry(
        self,
        *,
        report_date_str: str,
        delivery_mode: str,
        scheduled_at_iso: str,
        now: datetime,
        connection_state: str,
        status: str,
        error_message: str,
        alert_ok: bool,
        metrics_snapshot: dict[str, Any] | None = None,
    ) -> None:
        self._state.record_telemetry(
            {
                "report_date": report_date_str,
                "trigger_type": "auto",
                "delivery_mode": delivery_mode,
                "section_key": "combined",
                "scheduled_at": scheduled_at_iso,
                "actual_sent_at": now.isoformat(timespec="seconds"),
                "connection_state": connection_state,
                "status": status,
                "error_message": error_message,
                "fallback_alert_sent": alert_ok,
                "metrics_snapshot": metrics_snapshot or {},
            }
        )

    def _deliver_messages(
        self,
        *,
        target_jid: str,
        report_date_str: str,
        trigger_type: str,
        delivery_mode: str,
        scheduled_at_iso: str | None,
        messages: list[tuple[str, str, float]],
        snapshot: dict[str, Any],
        connection_state: str,
        now: datetime,
    ) -> tuple[bool, str]:
        combined_texts: list[str] = []
        for idx, (sec, text, sim_score) in enumerate(messages):
            inter_delay_ms = 0
            if idx > 0:
                inter_sec = self._rng.randint(25, 60)
                inter_delay_ms = inter_sec * 1000
                self._sleep(float(inter_sec))

            typing_ms = compute_typing_delay_ms(text, rng=self._rng)
            try:
                self._evolution.send_presence(target_jid, typing_ms, "composing")
                self._sleep(typing_ms / 1000.0)
                self._evolution.send_text(target_jid, text, delay_ms=0, link_preview=False)
            except EvolutionApiError as exc:
                alert_ok = bool(
                    self._alert.send_alert(
                        f"[Laporan WA Gagal] {report_date_str}",
                        f"Trigger: {trigger_type} | Bagian: {sec}\nError: {exc}",
                    ).get("ok")
                )
                self._state.record_telemetry(
                    {
                        "report_date": report_date_str,
                        "trigger_type": trigger_type,
                        "delivery_mode": delivery_mode,
                        "section_key": sec,
                        "scheduled_at": scheduled_at_iso,
                        "actual_sent_at": now.isoformat(timespec="seconds"),
                        "typing_delay_ms": typing_ms,
                        "inter_message_delay_ms": inter_delay_ms,
                        "similarity_score": sim_score,
                        "connection_state": connection_state,
                        "http_status": exc.http_status,
                        "status": "failed",
                        "error_message": str(exc),
                        "fallback_alert_sent": alert_ok,
                        "metrics_snapshot": snapshot,
                    }
                )
                return False, str(exc)

            combined_texts.append(text)
            self._state.record_telemetry(
                {
                    "report_date": report_date_str,
                    "trigger_type": trigger_type,
                    "delivery_mode": delivery_mode,
                    "section_key": sec,
                    "scheduled_at": scheduled_at_iso,
                    "actual_sent_at": datetime.now().isoformat(timespec="seconds"),
                    "typing_delay_ms": typing_ms,
                    "inter_message_delay_ms": inter_delay_ms,
                    "similarity_score": sim_score,
                    "connection_state": connection_state,
                    "http_status": 200,
                    "status": "sent",
                    "fallback_alert_sent": False,
                    "metrics_snapshot": snapshot,
                    "rendered_text": text,
                }
            )
        return True, "\n\n---\n\n".join(combined_texts)

    def run_scheduled_tick(self, now: datetime) -> dict[str, Any]:
        """Evaluate today's schedule and execute anti-ban guarded delivery when due."""
        schedule = self.ensure_today_schedule(now)
        if schedule is None or schedule["status"] != "pending":
            return {"action": "noop"}

        settings = self._state.get_settings()
        report_date_str = schedule["report_date"]
        scheduled_dt = datetime.fromisoformat(schedule["scheduled_at"])
        next_retry_dt = (
            datetime.fromisoformat(schedule["next_retry_at"])
            if schedule.get("next_retry_at")
            else None
        )

        due_state = evaluate_schedule_due(
            now,
            scheduled_dt,
            settings["catchup_cutoff"],
            next_retry_at=next_retry_dt,
        )
        if due_state == "wait":
            return {"action": "wait", "scheduled_at": schedule["scheduled_at"]}
        if due_state == "missed":
            reason = f"Melewati batas jam malam ({settings['catchup_cutoff']})."
            self._state.mark_terminal_status(report_date_str, "missed", reason)
            self._alert.send_alert(
                f"[Laporan WA Terlewat] {report_date_str}",
                f"Jadwal target {schedule['scheduled_at']} melewati batas {settings['catchup_cutoff']}.",
            )
            return {"action": "missed", "reason": reason}

        if not settings["target_group_jid"].strip():
            return {"action": "blocked", "reason": "target_group_jid kosong"}

        if not self._state.claim_pending_schedule(report_date_str):
            return {"action": "noop"}

        claimed = self._state.get_schedule(report_date_str)
        attempt = int(claimed["attempt_count"]) if claimed else 1

        # 1. Auth cooldown guard
        if self._state.has_recent_auth_error(within_minutes=15):
            msg = "Cooldown 15 menit aktif akibat error autentikasi Evolution API (401/403)."
            self._state.mark_terminal_status(report_date_str, "failed", msg)
            alert_ok = bool(self._alert.send_alert(f"[Laporan WA Ditahan] {report_date_str}", msg).get("ok"))
            self._record_blocked_telemetry(
                report_date_str=report_date_str,
                delivery_mode=settings["delivery_mode"],
                scheduled_at_iso=schedule["scheduled_at"],
                now=now,
                connection_state="cooldown",
                status="blocked_preflight",
                error_message=msg,
                alert_ok=alert_ok,
            )
            return {"action": "blocked_preflight", "reason": msg}

        # 2. Evolution connectionState guard (retry up to 3x)
        conn_state = "unknown"
        try:
            conn_state = self._evolution.get_connection_state()
        except EvolutionApiError as exc:
            conn_state = f"error:{exc.http_status or 'net'}"

        if conn_state != "open":
            err = f"Instance Evolution belum siap (state={conn_state})."
            if attempt < 3:
                retry_at = (now + timedelta(minutes=5)).isoformat(timespec="seconds")
                self._state.mark_retry_pending(report_date_str, retry_at, err)
                return {"action": "retry_scheduled", "next_retry_at": retry_at, "state": conn_state}
            self._state.mark_terminal_status(report_date_str, "failed", err)
            alert_ok = bool(
                self._alert.send_alert(
                    f"[WA Disconnected] {report_date_str}",
                    f"Gagal kirim otomatis setelah {attempt}x cek koneksi: {err}",
                ).get("ok")
            )
            self._record_blocked_telemetry(
                report_date_str=report_date_str,
                delivery_mode=settings["delivery_mode"],
                scheduled_at_iso=schedule["scheduled_at"],
                now=now,
                connection_state=conn_state,
                status="blocked_preflight",
                error_message=err,
                alert_ok=alert_ok,
            )
            return {"action": "failed", "reason": err}

        # 3. Query Khanza & data sanity guard
        report_d = date.fromisoformat(report_date_str)
        try:
            summaries, messages = self._build_rendered_messages(report_d, now, settings)
        except Exception as exc:
            err = f"Gagal query DB Khanza: {exc}"
            self._state.mark_terminal_status(report_date_str, "failed", err)
            alert_ok = bool(self._alert.send_alert(f"[Query Laporan Error] {report_date_str}", err).get("ok"))
            self._record_blocked_telemetry(
                report_date_str=report_date_str,
                delivery_mode=settings["delivery_mode"],
                scheduled_at_iso=schedule["scheduled_at"],
                now=now,
                connection_state=conn_state,
                status="blocked_data",
                error_message=err,
                alert_ok=alert_ok,
            )
            return {"action": "blocked_data", "reason": err}

        snap = _metrics_snapshot(summaries)
        all_zero = snap["ralan_total"] == 0 and snap["ranap_dirawat"] == 0 and snap["igd_total"] == 0
        if all_zero and self._state.has_recent_nonzero_metrics(days=7):
            err = "Seluruh metrik pasien bernilai 0 padahal 7 hari terakhir aktif (anomali data)."
            self._state.mark_terminal_status(report_date_str, "failed", err)
            alert_ok = bool(self._alert.send_alert(f"[Anomali Data Pasien] {report_date_str}", err).get("ok"))
            self._record_blocked_telemetry(
                report_date_str=report_date_str,
                delivery_mode=settings["delivery_mode"],
                scheduled_at_iso=schedule["scheduled_at"],
                now=now,
                connection_state=conn_state,
                status="blocked_data",
                error_message=err,
                alert_ok=alert_ok,
                metrics_snapshot=snap,
            )
            return {"action": "blocked_data", "reason": err}

        # 4. Deliver via Evolution API
        ok, payload_or_err = self._deliver_messages(
            target_jid=settings["target_group_jid"],
            report_date_str=report_date_str,
            trigger_type="auto",
            delivery_mode=settings["delivery_mode"],
            scheduled_at_iso=schedule["scheduled_at"],
            messages=messages,
            snapshot=snap,
            connection_state=conn_state,
            now=now,
        )
        if not ok:
            self._state.mark_terminal_status(report_date_str, "failed", payload_or_err)
            return {"action": "failed", "reason": payload_or_err}

        sent_at_iso = datetime.now().isoformat(timespec="seconds")
        self._state.mark_sent(
            report_date_str,
            rendered_hash=hashlib.sha256(payload_or_err.encode("utf-8")).hexdigest(),
            rendered_preview=payload_or_err,
            sent_at_iso=sent_at_iso,
            scheduled_at_iso=schedule["scheduled_at"],
        )
        return {"action": "sent", "report_date": report_date_str, "sent_at": sent_at_iso}

    def send_manual(
        self,
        report_date: date,
        *,
        target_override: str | None = None,
        mark_daily_done: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Manually send a report to a target WA group or phone number with pre-flight checks."""
        current = now or datetime.now()
        settings = self._state.get_settings()
        target_jid = (target_override or settings["target_group_jid"]).strip()
        if not target_jid:
            raise ValueError("Target WA belum diisi (isi Target Pengaturan atau Target Kustom Kirim Manual).")
        if not self._evolution.is_configured:
            raise ValueError("Evolution API belum diaktifkan/dikonfigurasi.")

        conn_state = self._evolution.get_connection_state()
        if conn_state != "open":
            raise ValueError(f"Instance Evolution API tidak terhubung (state={conn_state}).")

        summaries, messages = self._build_rendered_messages(report_date, current, settings)
        snap = _metrics_snapshot(summaries)
        report_date_str = report_date.isoformat()

        ok, payload_or_err = self._deliver_messages(
            target_jid=target_jid,
            report_date_str=report_date_str,
            trigger_type="manual",
            delivery_mode=settings["delivery_mode"],
            scheduled_at_iso=None,
            messages=messages,
            snapshot=snap,
            connection_state=conn_state,
            now=current,
        )
        if not ok:
            raise EvolutionApiError(payload_or_err)

        if mark_daily_done:
            existing = self._state.get_schedule(report_date_str)
            if existing is None or existing["status"] != "sent":
                self._state.mark_sent(
                    report_date_str,
                    rendered_hash=hashlib.sha256(payload_or_err.encode("utf-8")).hexdigest(),
                    rendered_preview=payload_or_err,
                    sent_at_iso=current.isoformat(timespec="seconds"),
                    scheduled_at_iso=existing["scheduled_at"] if existing else None,
                )

        return {
            "success": True,
            "target": target_jid,
            "report_date": report_date_str,
            "sections_sent": len(messages),
            "marked_daily_done": mark_daily_done,
        }
