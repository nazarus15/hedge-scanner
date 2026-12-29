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
    min_apr_long: float = 0.05              # 29.12 (owner): bets of 60+ days (engine.LONG_DAYS)
    min_capital_usd: float = 50.0
    max_capital_usd: float = 100000.0
    # 15.12: daily bets hedged by an option expiring 21 h before the deadline lost the whole capital when the
    # touch came after the expiry (#38-#50, -$2,328). No fixed gap: only up to 7 % of the time left.
    max_uncovered_days: float = 0.0
    max_uncovered_frac: float = 0.07        # long bets: the gap may be up to 7 % of the time left
    # 25.12 (owner): only options that live to the bet's deadline. The week's worst losses (#188, #189:
    # -$499) were touches after a shorter option had expired. Off: the 7 % gap above applies.
    full_cover_only: bool = True
    # 29.12 (owner): the one exception, shown with a mark. Bets to 31.12.2027 have no option that lives to
    # the deadline (the longest expires ~21 h earlier). Allowed: up to a day AND up to 0.5 % of the
    # time left, only while no listed option covers the whole window. 0 days: no exception.
    tail_gap_days: float = 1.0
    tail_gap_frac: float = 0.005
    min_days_left: float = 0.25
    max_days_left: float = 400.0            # bets with a deadline further away are not searched
    min_option_hours: float = 6.0           # the hedge option must live at least this long after the entry
    min_cover_frac: float = 0.93            # ... and cover at least this share of the bet's remaining window
    max_option_spread: float = 0.35
    min_barrier_distance: float = 0.005
    max_strike_distance: float = 0.6
    touch_exit_haircut: float = 0.01
    exit_iv_factor: float = 0.7             # touch exit: time value at 70 % of today's IV (0: intrinsic)
    candidates_per_contract: int = 5
    maker_volume_share: float = 0.5         # a bet limit catches at most this share of the 24 h volume
    maker_max_bet_spread: float = 0.03      # maker: NO/YES ask - bid at most 3c, else a limit rarely fills
    maker_max_option_spread: float = 0.15   # maker: option (ask - bid) / ask at most 15 %
    min_profit_frac: float = 0.003          # guaranteed at least 0.3 % of the capital (worth the manual work)
    max_yes: float = 0.97                   # YES at/above this: touched already (the touch branch is gone)
    # maker: the option is bought at market FIRST, only the bet rests as a limit. 18 of 30 touched paper
    # positions (-$4,717) had the bet filled and the option not: a naked bet at the touch.
    hedge_first: bool = True
    r2_buffer: float = 0.01                 # R2: short strike at least 1 % away from X (index basis)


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
    sim_auto_open: bool = True         # open every profitable deal with a near deadline as a simulation
    sim_max_days: float = 400.0        # ... whose bet window ends within this many days
    sim_capital: float = 0.0           # size of each simulated deal; 0 = the whole signal
    sim_early_close: bool = True       # close a simulation early when closing now beats its plan
    sim_early_gain: float = 0.0        # ... by more than this many USD
    mirror_enabled: bool = True        # mirror hedge (YES + sold option): priced for the simulation only
    mirror_iv_up: float = 1.25         # buyback at the touch is priced with the IV raised by this factor
    futures_enabled: bool = True       # classic hedge (YES + perpetual toward the barrier): simulation only
    futures_max_days: float = 400.0    # bet windows up to this long
    futures_cheap: float = 0.85        # open when bet-implied vol <= this x option IV
    futures_leverage: float = 5.0      # margin of the perpetual = notional / leverage (in the capital)
    futures_capital: float = 1000.0    # capital of one simulated futures hedge, USD
    channel_id: str | None = None      # Telegram channel (@name or -100...); else env / auto-discovery
    channel_digest_min: float = 60.0   # digest of all openable deals every N minutes
    channel_gone_after_min: float = 15.0   # "no longer passes" once a deal is missing for N minutes
    execution: str = "maker"           # maker: resting limit orders on both legs; taker: walk the asks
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
        sim_auto_open=bool((raw.get("sim") or {}).get("auto_open", True)),
        sim_max_days=float((raw.get("sim") or {}).get("max_days", 400)),
        sim_capital=float((raw.get("sim") or {}).get("capital_usd", 0)),
        sim_early_close=bool((raw.get("sim") or {}).get("early_close", True)),
        sim_early_gain=float((raw.get("sim") or {}).get("early_min_gain_usd", 0)),
        mirror_enabled=bool((raw.get("mirror") or {}).get("enabled", True)),
        mirror_iv_up=float((raw.get("mirror") or {}).get("iv_up", 1.25)),
        futures_enabled=bool((raw.get("futures_hedge") or {}).get("enabled", True)),
        futures_max_days=float((raw.get("futures_hedge") or {}).get("max_days", 400)),
        futures_cheap=float((raw.get("futures_hedge") or {}).get("cheap", 0.85)),
        futures_leverage=float((raw.get("futures_hedge") or {}).get("leverage", 5)),
        futures_capital=float((raw.get("futures_hedge") or {}).get("capital_usd", 1000)),
        execution=str(raw.get("execution", "maker")),
        channel_id=(raw.get("channel") or {}).get("id"),
        channel_digest_min=float((raw.get("channel") or {}).get("digest_every_min", 60)),
        channel_gone_after_min=float((raw.get("channel") or {}).get("gone_after_min", 15)),
        feed_max_age_min=float((raw.get("feed") or {}).get("max_age_min", 25.0)),
    )
