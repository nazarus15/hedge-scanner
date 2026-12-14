"""Load config/arb.yaml with defaults (so a partial config still works)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CONFIG = "config/arb.yaml"


@dataclass
class Filters:
    min_profit_usd: float = 5.0
    min_apr: float = 0.10
    min_capital_usd: float = 50.0
    max_capital_usd: float = 100000.0
    max_uncovered_days: float = 3.0
    min_days_left: float = 0.25
    max_option_spread: float = 0.35
    min_barrier_distance: float = 0.005
    max_strike_distance: float = 0.6
    touch_exit_haircut: float = 0.01
    candidates_per_contract: int = 5


@dataclass
class Config:
    coins: dict[str, dict]
    venues: dict[str, bool]
    filters: Filters = field(default_factory=Filters)
    cross_min_profit: float = 0.01
    alert_min_apr: float = 0.15
    alert_min_profit: float = 10.0
    alert_repeat_hours: float = 12.0
    paper_auto_open: bool = True
    paper_capital: float = 1000.0
    feed_max_age_min: float = 25.0     # Bybit/Binance quotes from the owner's PC older than this are ignored

    def enabled(self, venue: str) -> bool:
        return bool(self.venues.get(venue, True))


def load(path: str | Path = DEFAULT_CONFIG) -> Config:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    flt = Filters(**(raw.get("filters") or {}))
    al, pa = raw.get("alerts") or {}, raw.get("paper") or {}
    return Config(
        coins=raw.get("coins") or {},
        venues=raw.get("venues") or {},
        filters=flt,
        cross_min_profit=float((raw.get("cross_venue") or {}).get("min_profit_per_contract", 0.01)),
        alert_min_apr=float(al.get("min_apr", 0.15)),
        alert_min_profit=float(al.get("min_profit_usd", 10.0)),
        alert_repeat_hours=float(al.get("repeat_hours", 12.0)),
        paper_auto_open=bool(pa.get("auto_open", True)),
        paper_capital=float(pa.get("capital_usd", 1000.0)),
        feed_max_age_min=float((raw.get("feed") or {}).get("max_age_min", 25.0)),
    )
