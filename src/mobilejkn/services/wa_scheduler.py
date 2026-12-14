"""Pure randomized scheduling helpers with anti-clustering and catch-up bounds."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import random


def parse_hhmm(raw_value: str, fallback: time = time(20, 15)) -> time:
    """Parse ``HH:MM`` string into a ``time`` object, returning ``fallback`` on invalid input."""
    text = raw_value.strip()
    try:
        return datetime.strptime(text, "%H:%M").time()
    except ValueError:
        return fallback


def _seconds_since_midnight(dt: datetime) -> int:
    return dt.hour * 3600 + dt.minute * 60 + dt.second


def generate_random_send_time(
    report_date: date,
    window_start: str,
    window_end: str,
    *,
    previous_scheduled_at: datetime | None = None,
    rng: random.Random | None = None,
) -> datetime:
    """Pick a truncated-Gaussian random datetime inside ``[window_start, window_end]``.

    Avoids clustering within 12 minutes of ``previous_scheduled_at``'s time-of-day
    whenever the window span is at least 30 minutes.
    """
    rand = rng or random.SystemRandom()
    start_t = parse_hhmm(window_start, time(20, 15))
    end_t = parse_hhmm(window_end, time(21, 45))

    start_dt = datetime.combine(report_date, start_t)
    end_dt = datetime.combine(report_date, end_t)
    if end_dt <= start_dt:
        return start_dt

    span_sec = int((end_dt - start_dt).total_seconds())
    midpoint = span_sec / 2.0
    sigma = max(60.0, span_sec / 4.0)
    prev_sec = (
        previous_scheduled_at.hour * 3600 + previous_scheduled_at.minute * 60 + previous_scheduled_at.second
        if previous_scheduled_at
        else None
    )
    enforce_anticluster = prev_sec is not None and span_sec >= 1800

    best_offset = 0
    for _ in range(5):
        raw_offset = int(round(rand.gauss(midpoint, sigma)))
        clamped = max(0, min(span_sec, raw_offset))
        best_offset = clamped
        if not enforce_anticluster or prev_sec is None:
            break
        candidate_dt = start_dt + timedelta(seconds=clamped)
        cand_sec = candidate_dt.hour * 3600 + candidate_dt.minute * 60 + candidate_dt.second
        if abs(cand_sec - prev_sec) >= 720:
            break

    return start_dt + timedelta(seconds=best_offset)


def evaluate_schedule_due(
    now: datetime,
    scheduled_at: datetime,
    catchup_cutoff: str,
    *,
    next_retry_at: datetime | None = None,
) -> str:
    """Return ``'wait'``, ``'due'``, or ``'missed'`` for a pending schedule."""
    cutoff_t = parse_hhmm(catchup_cutoff, time(23, 30))
    cutoff_dt = datetime.combine(scheduled_at.date(), cutoff_t)
    if now.date() > scheduled_at.date() or now > cutoff_dt:
        return "missed"
    if next_retry_at is not None:
        return "due" if now >= next_retry_at else "wait"
    return "due" if now >= scheduled_at else "wait"
