"""Ladder (ideas 24-26): monotonicity of one-touch prices on ONE venue.

Contract A is "easier" than B when both are the same coin, direction and venue (same rules and price
source), A's level is reached first (up: A.level <= B.level; down: A.level >= B.level) and A's window
contains B's. Then a touch of B implies a touch of A, so YES(A) + NO(B) pays at least $1 in every case
(both pay $2 when only A is touched). If YES_ask(A) + NO_ask(B) + fees < $1 the pair is an arbitrage.
Display only.
"""

from __future__ import annotations

import logging
from datetime import datetime

from .config import Config
from .cross import price_cross
from .engine import pick_execution, sync_contract
from .models import TOUCH_UP, Contract, Opportunity

log = logging.getLogger(__name__)
STRATEGY = "ladder"
SLACK_S = 3600.0    # window bounds may differ by an hour of listing/close conventions


def easier(a: Contract, b: Contract, now: datetime | None = None) -> bool:
    same = (a.coin, a.kind, a.venue, a.source) == (b.coin, b.kind, b.venue, b.source)
    if a.market_id == b.market_id or not same:
        return False
    lvl = a.level <= b.level if a.kind == TOUCH_UP else a.level >= b.level
    since = max(b.window_start, now) if now else b.window_start    # both open: whichever was first
    return (lvl and (a.window_start - since).total_seconds() <= SLACK_S
            and (b.window_end - a.window_end).total_seconds() <= 0)


def rung(x: Contract, y: Contract) -> str:
    """'↓35,000 до 01.01', with the window's start where y has the same level and deadline (then only the
    starts differ: the year's market vs December's)."""
    arrow = "↑" if x.kind == TOUCH_UP else "↓"
    start = f"з {x.window_start:%d.%m.%Y} " if (x.level, x.window_end) == (y.level, y.window_end) else ""
    return f"{arrow}{x.level:,.6g} {start}до {x.window_end:%d.%m}"


def pairs(contracts: list[Contract], min_edge: float = 0.0,
          now: datetime | None = None) -> list[tuple[Contract, Contract]]:
    """(A, B) with A easier than B and YES_ask(A) < YES_bid(B) - min_edge at the quotes."""
    out = []
    for a in contracts:
        if not a.yes_ask:
            continue
        for b in contracts:
            if b.yes_bid and a.yes_ask < b.yes_bid - min_edge and easier(a, b, now):
                out.append((a, b))
    return out


def ladder(contracts: list[Contract], venues, cfg: Config, now: datetime) -> list[Opportunity]:
    out = []
    for a, b in pairs(contracts, now=now):
        if (a.window_start - max(b.window_start, now)).total_seconds() > 60.0:
            continue    # A's window opens later: a touch before it pays B's YES (our NO loses) but not A's
        try:
            ab, bb = venues.book(a), venues.book(b)
        except Exception as e:  # noqa: BLE001
            log.warning("ladder book: %s", e)
            continue
        a2, b2 = sync_contract(a, *ab), sync_contract(b, *bb)
        opp = price_cross(a2, b2, ab[1], bb[0], cfg, now, cfg.execution)
        if cfg.execution == "maker":
            opp = pick_execution(opp, price_cross(a2, b2, ab[1], bb[0], cfg, now, "taker"), cfg.filters)
        if not opp:
            continue
        opp.strategy = STRATEGY
        opp.notes[0] = (f"торкання {rung(b, a)} неможливе без торкання {rung(a, b)}: "
                        "YES + NO платять щонайменше $1")
        out.append(opp)
    # one pair per B market (the cheapest A)
    best: dict[str, Opportunity] = {}
    for o in out:
        k = o.other_contract.key
        if k not in best or o.min_profit > best[k].min_profit:
            best[k] = o
    return sorted(best.values(), key=lambda o: -o.apr)
