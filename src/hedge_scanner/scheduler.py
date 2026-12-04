"""Job scheduling: daily full scan + frequent price snapshots (ROADMAP 1.6).

APScheduler is an optional extra (`pip install -e .[sched]`) and imported lazily.
Jobs are plain callables so the coordinator (cli/scan) wires the real work in;
`tournaments_in_window` is a pure helper the snapshot job uses to pick tournaments.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from datetime import UTC, date, datetime, timedelta

log = logging.getLogger(__name__)


def _to_date(x) -> date | None:
    """Config dates may be ISO strings, YAML-parsed date/datetime objects or missing."""
    if x is None or x == "":
        return None
    if isinstance(x, datetime):
        return (x.astimezone(UTC) if x.tzinfo else x).date()
    if isinstance(x, date):
        return x
    s = str(x)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return _to_date(datetime.fromisoformat(s))


def tournaments_in_window(
    config: list[dict],
    now: datetime,
    days: int = 7,
    open_position_tournaments: Collection[str] = frozenset(),
) -> list[dict]:
    """Tournaments that need frequent snapshots, in config order.

    Included: any tournament with an open position (by name, regardless of dates/enabled), plus
    enabled tournaments that start within `days` or are running now (start ≤ today ≤ end, inclusive).
    Uses optional config fields `starts_at` / `ends_at`; with neither date (and no open position)
    the tournament is skipped — the daily full scan still covers it.
    """
    today = _to_date(now)
    out = []
    for t in config:
        if t.get("name") in open_position_tournaments:
            out.append(t)
            continue
        if not t.get("enabled", True):
            continue
        start, end = _to_date(t.get("starts_at")), _to_date(t.get("ends_at"))
        if start is None and end is None:
            continue
        if end is not None and today > end:
            continue
        if start is not None and today < start - timedelta(days=days):
            continue
        out.append(t)
    return out


def _safe(name: str, fn: Callable[[], object]) -> Callable[[], None]:
    """Wrap a job so one failure (e.g. network) is logged and the scheduler keeps running."""

    def job() -> None:
        try:
            fn()
        except Exception:
            log.exception("job %s failed", name)

    job.__name__ = name
    return job


def build_scheduler(
    scan_fn: Callable[[], object],
    snapshot_fn: Callable[[], object],
    *,
    scan_hour: int = 6,
    scan_minute: int = 0,
    snapshot_minutes: int = 15,
    timezone: str = "UTC",
):
    """BlockingScheduler with `daily_scan` (cron, once a day) and `snapshots` (every N minutes).

    Not started; call `.start()` (blocks) or use `run_scheduler`.
    """
    from apscheduler.schedulers.blocking import BlockingScheduler  # noqa: PLC0415
    from apscheduler.triggers.cron import CronTrigger  # noqa: PLC0415
    from apscheduler.triggers.interval import IntervalTrigger  # noqa: PLC0415

    sched = BlockingScheduler(timezone=timezone)
    common = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 600, "replace_existing": True}
    sched.add_job(_safe("daily_scan", scan_fn), CronTrigger(hour=scan_hour, minute=scan_minute,
                                                            timezone=timezone),
                  id="daily_scan", **common)
    sched.add_job(_safe("snapshots", snapshot_fn), IntervalTrigger(minutes=snapshot_minutes,
                                                                   timezone=timezone),
                  id="snapshots", **common)
    return sched


def run_scheduler(scan_fn: Callable[[], object], snapshot_fn: Callable[[], object], **kwargs) -> None:
    """Build and start the scheduler (blocks until Ctrl+C / SIGTERM)."""
    sched = build_scheduler(scan_fn, snapshot_fn, **kwargs)
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        sched.shutdown(wait=False)
