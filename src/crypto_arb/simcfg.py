"""Settings of the simulation: which deals the scanner opens by itself, and at what size.

Defaults come from config/arb.yaml. The owner changes them in the settings window of sim.html: the page
writes a `sim_settings` action (manage.apply), the next scan stores it here (meta key) and follows it.
They decide what is OPENED from then on; open positions keep running (only the early close applies to all).
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime

from . import storage

KEY = "sim_settings"
TYPES = ("reverse_hedge", "cross_venue", "ladder", "digital_spread", "mirror_hedge", "futures_hedge")
RISKY = ("mirror_hedge", "futures_hedge")     # no guaranteed profit: the profit filters do not apply
BETS = ("polymarket", "kalshi")
OPTIONS = ("deribit", "okx", "bybit", "binance")
MAX_DAYS = 400.0
# field: (lowest, highest) accepted from the page
LIMITS = {"days_min": (0, MAX_DAYS), "days_max": (0.25, MAX_DAYS), "size": (0, 1e6), "cap_min": (0, 1e7),
          "cap_max": (0, 1e7), "profit_min": (0, 1e6), "roi_min": (0, 1000), "apr_min": (0, 100000),
          "loss_max": (0, 1e6), "dist_min": (0, 90), "max_open": (0, 1000), "max_total": (0, 1e8),
          "max_level": (1, 20), "early_gain": (0, 1e6)}
WHOLE = ("max_open", "max_level")


@dataclass
class Settings:
    on: bool = True
    types: list[str] = field(default_factory=lambda: list(TYPES))
    coins: list[str] = field(default_factory=list)          # empty: every coin
    bets: list[str] = field(default_factory=lambda: list(BETS))
    options: list[str] = field(default_factory=lambda: list(OPTIONS))
    days_min: float = 0.0
    days_max: float = MAX_DAYS
    size: float = 0.0            # $ put into each deal; 0 = the whole signal
    cap_min: float = 0.0         # capital the signal needs: skip smaller ...
    cap_max: float = 0.0         # ... or larger ones (0: no limit)
    profit_min: float = 0.0      # guaranteed profit at the size opened, $
    roi_min: float = 0.0         # ... in % of the capital
    apr_min: float = 0.0         # ... in % a year
    loss_max: float = 0.0        # non-arbitrage types: worst case at most this many $ (0: no limit)
    dist_min: float = 2.0        # spot at least this many % away from the level
    max_open: int = 0            # positions open at once (0: no limit)
    max_total: float = 0.0       # $ in all open positions (0: no limit)
    max_level: int = 2           # positions on one coin / direction / level / deadline day
    early_close: bool = True
    early_gain: float = 0.0


def config():
    """config/arb.yaml, else an empty config (a page rendered outside the repo)."""
    from .config import Config  # noqa: PLC0415 - `load` here reads the settings
    from .config import load as read

    try:
        return read()
    except OSError:
        return Config(coins={}, venues={})


def defaults(cfg) -> Settings:
    types = [t for t in TYPES if (t != "mirror_hedge" or cfg.mirror_enabled)
             and (t != "futures_hedge" or cfg.futures_enabled)]
    return Settings(on=cfg.sim_auto_open, types=types, days_max=min(cfg.sim_max_days, MAX_DAYS),
                    size=cfg.sim_capital, early_close=cfg.sim_early_close, early_gain=cfg.sim_early_gain)


def parse(raw: dict, base: Settings) -> Settings:
    """Settings sent by the page over `base`; ValueError (in Ukrainian) on anything out of range."""
    if not isinstance(raw, dict):
        raise ValueError("налаштування мають бути об'єктом")
    out = asdict(base)
    for k in ("on", "early_close"):
        if k in raw:
            if not isinstance(raw[k], bool):
                raise ValueError(f"{k}: має бути так / ні")
            out[k] = raw[k]
    for k, allowed in (("types", TYPES), ("bets", BETS), ("options", OPTIONS), ("coins", None)):
        if k not in raw:
            continue
        v = raw[k]
        if not isinstance(v, list) or not all(isinstance(x, str) and x.isalnum() | ("_" in x) for x in v):
            raise ValueError(f"{k}: має бути списком")
        if allowed and not set(v) <= set(allowed):
            raise ValueError(f"{k}: невідомо {', '.join(sorted(set(v) - set(allowed)))}")
        out[k] = [x for x in (allowed or sorted({x.upper()[:10] for x in v})) if allowed is None or x in v]
    for k, (lo, hi) in LIMITS.items():
        if k not in raw:
            continue
        try:
            x = float(raw[k])
        except (TypeError, ValueError):
            raise ValueError(f"{k}: не число") from None
        if not math.isfinite(x) or not lo <= x <= hi:
            raise ValueError(f"{k}: має бути від {lo:g} до {hi:g}")
        out[k] = int(x) if k in WHOLE else x
    if out["days_min"] > out["days_max"]:
        raise ValueError("термін «від» більший за «до»")
    if out["cap_max"] and out["cap_min"] > out["cap_max"]:
        raise ValueError("капітал «від» більший за «до»")
    return Settings(**out)


def load(db, cfg) -> Settings:
    """The owner's settings, else the defaults of the config. A broken record falls back to the defaults."""
    base = defaults(cfg)
    try:
        return parse(json.loads(storage.meta_get(db, KEY) or "{}"), base)
    except ValueError:
        return base


def save(db, raw: dict | None) -> str:
    """Store what the page sent (None: back to the defaults). Returns the line shown to the owner."""
    if raw is None:
        storage.meta_set(db, KEY, "{}")
        return "налаштування симуляції скинуто до стандартних"
    s = parse(raw, Settings())
    storage.meta_set(db, KEY, json.dumps(asdict(s)))
    return "налаштування симуляції збережено: " + describe(s)


def describe(s: Settings) -> str:
    if not s.on:
        return "автовідкриття вимкнено"
    return (f"{len(s.types)} типів, термін {s.days_min:g}–{s.days_max:g} дн, "
            + (f"${s.size:,.0f} на угоду" if s.size else "на весь обсяг сигналу"))


def _distance(o) -> float | None:
    c = o.contract
    if o.strategy == "digital_spread" or not o.spot or not c.level:
        return None
    return abs(o.spot - c.level) / c.level * 100.0


def refuse(s: Settings, o, now: datetime) -> str | None:
    """None if the simulation may open deal `o`, else why not. Position counts are checked by `room`."""
    if not s.on:
        return "автовідкриття вимкнено"
    if o.strategy not in s.types:
        return "тип вимкнено"
    if s.coins and o.coin not in s.coins:
        return "монета вимкнена"
    venues = {c.venue for c in (o.contract, o.other_contract) if c is not None}
    if not venues <= set(s.bets):
        return "майданчик ставки вимкнено"
    if any(lg.venue in OPTIONS and lg.outcome != "perp" and lg.venue not in s.options for lg in o.legs):
        return "біржа опціону вимкнена"
    days = (o.contract.window_end - now).total_seconds() / 86400.0
    if days <= 0 or not s.days_min <= days <= s.days_max:
        return "термін поза межами"
    if o.capital < s.cap_min or (s.cap_max and o.capital > s.cap_max):
        return "капітал сигналу поза межами"
    d = _distance(o)
    if d is not None and d < s.dist_min:
        return "ціна надто близько до рівня"
    k = min(1.0, s.size / o.capital) if s.size and o.capital > 0 else 1.0
    profit = o.min_profit * k
    if o.strategy in RISKY:
        return "гірший випадок більший за ліміт" if s.loss_max and -profit > s.loss_max else None
    if profit < s.profit_min:
        return "прибуток менший за мінімум"
    if o.capital > 0 and o.min_profit / o.capital * 100.0 < s.roi_min:
        return "прибутковість менша за мінімум"
    if o.apr * 100.0 < s.apr_min:
        return "APR менший за мінімум"
    return None


def room(db, s: Settings, capital: float) -> bool:
    """Is there room for one more open simulation of `capital` $?"""
    n, total = db.execute(
        "SELECT count(*), coalesce(sum(json_extract(plan, '$.capital')), 0) FROM paper_positions "
        "WHERE source = 'sim' AND status IN ('open', 'pending')").fetchone()
    return not (s.max_open and n >= s.max_open) and not (s.max_total and total + capital > s.max_total + 1e-9)
