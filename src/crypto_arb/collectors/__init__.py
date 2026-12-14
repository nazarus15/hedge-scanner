"""Network access lives only here; everything else is pure functions over the parsed data."""

from __future__ import annotations

from datetime import UTC, datetime


def ts_ms(x) -> datetime:
    return datetime.fromtimestamp(int(x) / 1000.0, tz=UTC)


def iso(x: str | None) -> datetime | None:
    if not x:
        return None
    x = x.replace("Z", "+00:00").replace(" ", "T")
    d = datetime.fromisoformat(x)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def fnum(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v
