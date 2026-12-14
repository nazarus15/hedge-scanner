"""R4 cross-venue: the same one-touch level on Polymarket and Kalshi (spec §4, R4).

Buy YES on one venue and NO on the other for less than $1 in total: one of them pays $1 if both settle
the same way. They use different prices (Binance 1m wick vs CF trimmed mean), so the safe direction is
YES on Polymarket + NO on Kalshi: a wick that touches only Binance makes both legs win; the reverse
direction can lose both. The reverse is still shown, marked as risky.
"""

from __future__ import annotations

import logging
from datetime import datetime

from . import fees
from .config import Config
from .engine import bet_fee_rate, bet_fee_total, bet_maker_fee_rate, bet_spread_ok, limit_price
from .models import Contract, ExitRule, Leg, Level, Opportunity
from .pricing import cost_of

log = logging.getLogger(__name__)
MAX_END_GAP_H = 30.0     # deadlines may differ by the time zone convention (ET midnight vs UTC)


def pairs(contracts: list[Contract]) -> list[tuple[Contract, Contract]]:
    pm = [c for c in contracts if c.venue == "polymarket"]
    ks = [c for c in contracts if c.venue == "kalshi"]
    out = []
    for a in pm:
        for b in ks:
            if a.coin != b.coin or a.kind != b.kind or abs(a.level - b.level) > 1e-9 * max(a.level, 1):
                continue
            if abs((a.window_end - b.window_end).total_seconds()) / 3600.0 > MAX_END_GAP_H:
                continue
            out.append((a, b))
    return out


def yes_limit(c: Contract) -> float | None:
    return limit_price(c.yes_bid, c.yes_ask, c.tick)


def no_limit(c: Contract) -> float | None:
    return limit_price(c.no_bid, c.no_ask, c.tick)


def top_profit(yes_c: Contract, no_c: Contract, execution: str = "taker", f=None) -> float | None:
    if execution == "maker":
        if f is not None and not (bet_spread_ok(yes_c.yes_bid, yes_c.yes_ask, f)
                                  and bet_spread_ok(no_c.no_bid, no_c.no_ask, f)):
            return None
        ly, ln = yes_limit(yes_c), no_limit(no_c)
        if ly is None or ln is None:
            return None
        return 1.0 - ly - bet_maker_fee_rate(yes_c)(ly) - ln - bet_maker_fee_rate(no_c)(ln)
    if yes_c.yes_ask is None or no_c.no_ask is None:
        return None
    py, pn = yes_c.yes_ask, no_c.no_ask
    return 1.0 - py - bet_fee_rate(yes_c)(py) - pn - bet_fee_rate(no_c)(pn)


def walk(yes_asks: list[Level], no_asks: list[Level], fy, fn, min_edge: float, max_capital: float) -> float:
    """Contracts that can be bought on both books while each marginal pair keeps >= min_edge."""
    i = j = 0
    n = spent = 0.0
    ly = yes_asks[0].size if yes_asks else 0.0
    ln = no_asks[0].size if no_asks else 0.0
    while i < len(yes_asks) and j < len(no_asks):
        py, pn = yes_asks[i].price, no_asks[j].price
        unit = py + fy(py) + pn + fn(pn)
        if 1.0 - unit < min_edge or spent >= max_capital:
            break
        d = min(ly, ln, (max_capital - spent) / unit)
        n += d
        spent += d * unit
        ly -= d
        ln -= d
        if ly <= 1e-9:
            i += 1
            ly = yes_asks[i].size if i < len(yes_asks) else 0.0
        if ln <= 1e-9:
            j += 1
            ln = no_asks[j].size if j < len(no_asks) else 0.0
        if d <= 1e-9:
            break
    return n


def price_cross(yes_c: Contract, no_c: Contract, yes_asks: list[Level], no_asks: list[Level], cfg: Config,
                now: datetime, execution: str = "taker") -> Opportunity | None:
    """taker: walk both ask books; maker: two resting limits one tick above the bids, sized by the volume
    offered at the best asks (the flow that can fill them)."""
    if execution == "maker":
        f = cfg.filters
        if not (bet_spread_ok(yes_c.yes_bid, yes_c.yes_ask, f)
                and bet_spread_ok(no_c.no_bid, no_c.no_ask, f)):
            return None
        ly, ln = yes_limit(yes_c), no_limit(no_c)
        if ly is None or ln is None:
            return None
        unit = ly + bet_maker_fee_rate(yes_c)(ly) + ln + bet_maker_fee_rate(no_c)(ln)
        if 1.0 - unit < cfg.cross_min_profit:
            return None
        flow = min(yes_asks[0].size if yes_asks else 0.0, no_asks[0].size if no_asks else 0.0)
        n = float(int(min(flow, cfg.filters.max_capital_usd / unit)))
        if n < 5:
            return None
        cy, wy, cn, wn = n * ly, ly, n * ln, ln
        fy, fn = fees.bet_fee_maker(yes_c.venue, n, ly), fees.bet_fee_maker(no_c.venue, n, ln)
    else:
        n = walk(yes_asks, no_asks, bet_fee_rate(yes_c), bet_fee_rate(no_c), cfg.cross_min_profit,
                 cfg.filters.max_capital_usd)
        n = float(int(n))      # whole contracts (Kalshi)
        if n < 5:
            return None
        cy, wy = cost_of([(x.price, x.size) for x in yes_asks], n)
        cn, wn = cost_of([(x.price, x.size) for x in no_asks], n)
        fy, fn = bet_fee_total(yes_c, n, cy / n), bet_fee_total(no_c, n, cn / n)
    profit = n - cy - cn - fy - fn
    if profit <= 0:
        return None
    safe = yes_c.venue == "polymarket"
    days = max((max(yes_c.window_end, no_c.window_end) - now).total_seconds() / 86400.0, 1e-6)
    notes = ["безпечний напрям: шпилька лише на Binance виграє обидві ноги" if safe else
             "РИЗИК: різні джерела ціни — торкання лише на Binance програє обидві ноги"]
    if execution == "maker":
        notes.append(f"лімітні ордери: YES {wy:.3f} і NO {wn:.3f} — виконання не гарантоване, друга нога "
                     "після виконання першої")
    if yes_c.window_end != no_c.window_end:
        notes.append(f"дедлайни різні: {yes_c.window_end:%Y-%m-%d %H:%M} "
                     f"vs {no_c.window_end:%Y-%m-%d %H:%M} UTC")
    return Opportunity(
        strategy="cross_venue", coin=yes_c.coin, contract=yes_c, option=None, n_contracts=n, option_qty=0.0,
        cost_bet=cy, fee_bet=fy, cost_option=cn, fee_option=fn, profit_not_touched=profit,
        profit_touched=profit, days=days, spot=0.0, other_contract=no_c,
        legs=[Leg(yes_c.venue, yes_c.no_token or yes_c.market_id, "buy", "YES", n, wy, cy, fy),
              Leg(no_c.venue, no_c.no_token or no_c.market_id, "buy", "NO", n, wn, cn, fn)],
        exits=[ExitRule("on_resolution", "hold both to settlement", "одна з ніг платить $1")],
        notes=notes,
        book_bet=[[x.price, x.size] for x in yes_asks[:15]],
        book_opt=[[x.price, x.size] for x in no_asks[:15]], execution=execution,
    )


def cross_venue(contracts: list[Contract], venues, cfg: Config, now: datetime) -> list[Opportunity]:
    out = []
    for pm, ks in pairs(contracts):
        for yes_c, no_c in ((pm, ks), (ks, pm)):
            t = top_profit(yes_c, no_c, cfg.execution, cfg.filters)
            if t is None or t < cfg.cross_min_profit:
                continue
            try:
                ya = venues.book(yes_c)[1]
                na = venues.book(no_c)[0]
            except Exception as e:  # noqa: BLE001
                log.warning("cross book: %s", e)
                continue
            opp = price_cross(yes_c, no_c, ya, na, cfg, now, cfg.execution)
            if opp and cfg.execution == "maker":
                tk = price_cross(yes_c, no_c, ya, na, cfg, now, "taker")
                opp.taker_ref = tk and {"n": tk.n_contracts, "capital": tk.capital,
                                        "min_profit": tk.min_profit, "apr": tk.apr}
            if opp:
                out.append(opp)
    # relisted Polymarket duplicates of one level: keep the best pair per Kalshi market and direction
    best: dict[tuple, Opportunity] = {}
    for o in out:
        k = (ks_key(o), o.contract.venue)
        if k not in best or o.apr > best[k].apr:
            best[k] = o
    return sorted(best.values(), key=lambda o: -o.apr)


def ks_key(o: Opportunity) -> str:
    return o.contract.key if o.contract.venue == "kalshi" else o.other_contract.key
