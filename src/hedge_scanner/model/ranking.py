"""Rank signals by EV per day of locked capital (ROADMAP 2.5).

Capital is locked from entry (`now`) until the winner market settles (`closes_at`).
A position with lower EV that frees money sooner can beat a higher EV that ties it up
for months.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

SECONDS_PER_DAY = 86_400.0
MIN_DAYS = 1.0   # floor so a market closing in hours does not get an infinite EV/day


def days_locked(now: datetime, closes_at: datetime) -> float:
    """Days between `now` and settlement (>= 0). Both datetimes must be tz-aware or both naive."""
    return max((closes_at - now).total_seconds() / SECONDS_PER_DAY, 0.0)


def ev_per_day(ev: float | None, days: float | None, min_days: float = MIN_DAYS) -> float | None:
    """EV / max(days, min_days); None if EV or lock-up is unknown or already over."""
    if ev is None or days is None or days <= 0:
        return None
    return ev / max(days, min_days)


def rank_key(signal: Any) -> tuple[int, float, float]:
    """Sort key: EV/day descending, signals without EV/day last (then by EV desc).

    Usage: sorted(signals, key=rank_key). Works with models.Signal or any object
    exposing `ev_per_day` and `ev`.
    """
    epd = getattr(signal, "ev_per_day", None)
    ev = getattr(signal, "ev", None)
    return (
        1 if epd is None else 0,
        0.0 if epd is None else -epd,
        float("inf") if ev is None else -ev,
    )
