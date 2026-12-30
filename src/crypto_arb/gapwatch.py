"""Pairs left out ONLY because the option expires up to a week before the bet ("almost full cover").

Kalshi's weekly bets close on Friday 23:59 ET, the options expire that Friday 08:00 UTC: 21 h without a
hedge. The full-cover rule (engine.option_matches) drops them before pricing, so nobody saw why a deal known
from elsewhere was missing (29.12, a "+$92 either way" signal). Quarterly bets have the same hole, only
wider: they end on the 1st, the quarterly options on the last Friday before (5.8 days earlier for
01.07.2027), and the next expiry costs three more months of premium (30.12). Such pairs are priced at market
and shown on the page with the risk of the gap, for information: never posted, never simulated, not counted
as deals."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime

from .config import Filters
from .engine import option_matches, option_sane, price_pair, sync_contract, sync_option, top_edge
from .models import Contract, OptionQuote

log = logging.getLogger(__name__)
MAX_GAP_DAYS = 1.0
LONG_GAP_DAYS = 7.0      # for bets that live ten times longer (MIN_COVER)
# The lognormal chance of a FIRST touch inside the gap is too low: measured on daily BTC candles since 2018, a
# level as far away as 100k was first touched in the last 6 of 182 days in 0.5 % of cases, by model 0.26 %
FAT_TAIL = 3.0
MIN_LONG_PROB = 0.005
MIN_COVER = 0.90         # the option lives for at least this share of the bet's remaining time
PER_BET = 2
TOP = 24                 # order books are read for this many pairs a scan


def find(c: Contract, options: list[OptionQuote], f: Filters,
         now: datetime) -> list[tuple[float, OptionQuote]]:
    """Per option venue, the best (edge, option) among those that only the full-cover rule rejects."""
    if not f.full_cover_only:
        return []
    loose = replace(f, full_cover_only=False, max_uncovered_days=LONG_GAP_DAYS, max_uncovered_frac=0.0,
                    min_cover_frac=MIN_COVER)
    best: dict[str, tuple[float, OptionQuote]] = {}
    for o in options:
        if o.expiry >= c.window_end or not option_matches(c, o, loose, now) or option_matches(c, o, f, now):
            continue
        e = top_edge(c, o)
        if e is not None and e > 0 and (o.venue not in best or e > best[o.venue][0]):
            best[o.venue] = (e, o)
    return list(best.values())


def price(found: list[tuple[float, Contract, OptionQuote, float]], venues, f: Filters,
          now: datetime) -> list[dict]:
    """found: (edge, contract, option, spot). Rows for the page, the best result with the risk first."""
    out = []
    seen: dict[str, int] = {}
    pick = []
    for row in sorted(found, key=lambda x: -x[0]):      # two options a bet: every bet gets its turn
        k = row[1].key
        if seen.setdefault(k, 0) < PER_BET:
            seen[k] += 1
            pick.append(row)
    for _, c, o, spot in pick[:TOP]:
        try:
            no_book, yes_book = venues.book(c)
            c = sync_contract(c, no_book, yes_book)
            asks = venues.opt_asks(o)
            o = sync_option(o, asks)
            p = price_pair(c, o, no_book, asks, spot, f, now, "taker")[0] if option_sane(o) else None
        except Exception as e:  # noqa: BLE001 - information only: must not stop the scan
            log.warning("gap pair %s %s: %s", c.key, o.key, e)
            continue
        if p is None:
            continue
        prob = p.uncovered_prob * FAT_TAIL
        if p.uncovered_days > MAX_GAP_DAYS:
            prob = max(prob, MIN_LONG_PROB)
        worst = min(p.profit_not_touched, p.profit_touched)
        result = worst - prob * (worst + p.capital)
        out.append({"coin": c.coin, "kind": c.kind, "level": c.level, "venue": c.venue, "url": c.url,
                    "end": c.window_end.isoformat(), "opt_venue": o.venue, "opt": o.instrument, "ask": o.ask,
                    "ask_size": asks[0].size if asks else o.ask_size, "n": p.n_contracts, "q": p.option_qty,
                    "no": p.cost_bet / p.n_contracts, "capital": p.capital, "quiet": p.profit_not_touched,
                    "touched": p.profit_touched, "gap_h": p.uncovered_days * 24.0, "prob": prob,
                    "result": result, "days": p.days})
    rows: dict[tuple, dict] = {}
    for r in sorted(out, key=lambda r: -r["result"] / r["capital"]):
        if r["gap_h"] > MAX_GAP_DAYS * 24 and r["result"] <= 0:
            continue                                        # a long gap that does not even pay on average
        key = (r["url"], r["level"], r["end"], r["gap_h"] > MAX_GAP_DAYS * 24 or r["opt_venue"])
        rows.setdefault(key, r)                             # long gaps: the best option of each bet
    return list(rows.values())
