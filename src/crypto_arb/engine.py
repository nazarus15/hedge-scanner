"""R1 reverse hedge: NO on a one-touch contract + an option toward the barrier (spec §1, §4).

Network calls happen only through the `Venues` adapter (collectors); `price_pair` and the filters are
pure functions over already fetched books, so they are tested with fixtures.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime

from . import fees
from .config import Config, Filters
from .models import TOUCH_DOWN, Contract, ExitRule, Leg, Level, Opportunity, OptionQuote
from .pricing import (
    branches,
    cost_of,
    cover,
    implied_touch_vol,
    option_sell_fee,
    recovery_level,
    round_qty,
    touch_prob,
    walk_books,
    walk_pool,
)

log = logging.getLogger(__name__)
YEAR_S = 365.0 * 86400.0
PM_MIN_SHARES = 5.0
BOOK_LEVELS = 15           # order book levels kept on each opportunity for the page


# ---------- fees as marginal functions ----------

def bet_fee_rate(c: Contract):
    """Marginal fee per contract at price p (Kalshi rounding is applied later on the whole order)."""
    if c.venue == "kalshi":
        return lambda p: fees.KALSHI_K * p * (1.0 - p)
    return lambda p: c.fee_rate * (p * (1.0 - p)) ** c.fee_exponent


def bet_fee_total(c: Contract, n: float, avg_price: float) -> float:
    return fees.bet_fee(c.venue, n, avg_price, c.fee_rate, c.fee_exponent)


def opt_fee_rate(o: OptionQuote):
    return lambda p: min(o.fee_rate * o.index, o.fee_cap * p)


def yes_equiv(c: Contract) -> float | None:
    """What the hedge must beat: 1 - NO ask - fee per contract (YES price net of the NO fee)."""
    if c.no_ask is None:
        return None
    return 1.0 - c.no_ask - bet_fee_rate(c)(c.no_ask)


def top_edge(c: Contract, o: OptionQuote) -> float | None:
    """Edge per $1 of payout at the top of both books: YES-equivalent minus option cost per $1 of cover."""
    y = yes_equiv(c)
    cov = cover(o.opt_type, o.strike, c.level)
    if y is None or o.ask is None or cov <= 0:
        return None
    return y - (o.ask + opt_fee_rate(o)(o.ask)) / cov


# ---------- candidate selection ----------

def contract_ok(c: Contract, spot: float | None, f: Filters, now: datetime) -> str | None:
    """None if the contract is worth pricing, else the reason it is skipped."""
    if c.no_ask is None or c.no_ask >= 1.0:
        return "no NO ask"
    days = (c.window_end - now).total_seconds() / 86400.0
    if days < f.min_days_left:
        return "closes too soon"
    if spot:
        dist = (spot - c.level) / c.level if c.kind == TOUCH_DOWN else (c.level - spot) / c.level
        if dist < f.min_barrier_distance:
            return "spot at/through the barrier"
    return None


def option_matches(c: Contract, o: OptionQuote, f: Filters) -> bool:
    """Right type and side of the barrier, strike not absurdly far, expiry covers (almost) the window."""
    if o.coin != c.coin or o.ask is None or o.ask <= 0:
        return False
    if c.kind == TOUCH_DOWN:
        if o.opt_type != "put" or not (c.level < o.strike <= c.level * (1.0 + f.max_strike_distance)):
            return False
    elif o.opt_type != "call" or not (c.level * (1.0 - f.max_strike_distance) <= o.strike < c.level):
        return False
    gap_days = (c.window_end - o.expiry).total_seconds() / 86400.0
    if gap_days > f.max_uncovered_days:
        return False
    return not (o.bid and (o.ask - o.bid) / o.ask > f.max_option_spread)


def candidates(c: Contract, options: list[OptionQuote], f: Filters) -> list[tuple[float, OptionQuote]]:
    """Best options for a contract by top-of-book edge (positive only), at most f.candidates_per_contract,
    with at most one expiry per strike (the earliest covering one is usually the cheapest)."""
    scored = []
    for o in options:
        if not option_matches(c, o, f):
            continue
        e = top_edge(c, o)
        if e is not None and e > 0:
            scored.append((e, o))
    scored.sort(key=lambda x: -x[0])
    return scored[: f.candidates_per_contract]


# ---------- pricing one pair ----------

def _pm_round(n: float) -> float:
    return math.floor(n * 100.0 + 1e-9) / 100.0


def price_pair(c: Contract, o: OptionQuote, no_asks: list[Level], opt_asks: list[Level], spot: float,
               f: Filters, now: datetime) -> tuple[Opportunity | None, str]:
    """Walk both books, round to venue lots, compute both branches and the risk extras."""
    cov = cover(o.opt_type, o.strike, c.level)
    if cov <= 0 or not no_asks or not opt_asks:
        return None, "empty book"
    na = [(x.price, x.size) for x in no_asks]
    oa = [(x.price, x.size) for x in opt_asks]
    w = walk_books(na, oa, cov, bet_fee_rate(c), opt_fee_rate(o), f.max_capital_usd)
    if w.n <= 0:
        return None, "no edge in the books"

    # Round the option to its lot, then size the bet to it (Q = N / cover)
    q = round_qty(w.q, o.qty_step, o.min_qty)
    if q <= 0:
        return None, f"option size {w.q:.4f} below min order {o.min_qty}"
    n = q * cov
    n = math.floor(n + 1e-9) if c.venue == "kalshi" else _pm_round(n)
    if c.venue == "polymarket" and n < PM_MIN_SHARES:
        return None, "bet below Polymarket minimum (5 shares)"
    if n <= 0:
        return None, "bet rounds to zero"
    cost_bet, worst_no = cost_of(na, n)
    cost_opt, worst_opt = cost_of(oa, q)
    if math.isinf(cost_bet) or math.isinf(cost_opt):
        return None, "book too thin after rounding"
    fee_bet = bet_fee_total(c, n, cost_bet / n)
    fee_opt = fees.option_fee(cost_opt / q, o.index, q, o.fee_rate, o.fee_cap)
    sell_fee = option_sell_fee(o.fee_rate, o.fee_cap, cov, c.level, q)
    a, b = branches(n, cost_bet, fee_bet, q, cost_opt, fee_opt, cov, sell_fee, f.touch_exit_haircut)
    capital = cost_bet + fee_bet + cost_opt + fee_opt
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)

    # Bet-implied volatility vs the option's IV (which side is mispriced)
    yes_price = 1.0 - cost_bet / n
    bet_vol = implied_touch_vol(yes_price, spot, c.level, days * 86400.0 / YEAR_S)
    vol = o.mark_iv or bet_vol or 0.6

    # Uncovered window: option expires before the bet deadline
    unc_days = max((c.window_end - o.expiry).total_seconds() / 86400.0, 0.0)
    unc_prob = unc_loss = 0.0
    if unc_days > 0:
        t_all = (c.window_end - now).total_seconds() / YEAR_S
        t_opt = max((o.expiry - now).total_seconds() / YEAR_S, 0.0)
        unc_prob = max(touch_prob(spot, c.level, t_all, vol) - touch_prob(spot, c.level, t_opt, vol), 0.0)
        # touched only after the option expired: NO lost, option gone -> lose the capital instead of min(A, B)
        unc_loss = unc_prob * (min(a, b) + capital)

    h_star = recovery_level(o.opt_type, o.strike, q, capital)
    buf = None
    if h_star is not None:
        buf = (h_star - c.level) / c.level if c.kind == TOUCH_DOWN else (c.level - h_star) / c.level

    no_instr = c.no_token or c.market_id
    unit_px = worst_opt / (o.index if o.settlement == "inverse" else 1.0)
    legs = [
        Leg(c.venue, no_instr, "buy", "NO", n, worst_no, cost_bet, fee_bet),
        Leg(o.venue, o.instrument, "buy", o.opt_type, q, unit_px, cost_opt, fee_opt),
    ]
    side = "нижче" if c.kind == TOUCH_DOWN else "вище"
    exits = [
        ExitRule("on_touch", f"sell {o.instrument} at market",
                 f"ціна торкнулась {c.level:g}: NO програно, опціон продати одразу (поки ціна {side} H*)"),
        ExitRule("on_resolution", "hold NO to settlement",
                 "не торкнулось до дедлайну: NO = $1, опціон згорає"),
    ]
    if unc_days > 0:
        exits.append(ExitRule("before_expiry", f"roll {o.instrument}",
                              f"опціон спливає на {unc_days:.1f} дн. раніше за ставку: "
                              "перекласти або закрити"))
    notes = []
    if c.venue == "polymarket":
        notes.append("PM рахує вік свічки Binance 1m: торкання може бути шпилькою, опціон продавати одразу")
    if o.settlement == "inverse":
        notes.append("інверсний опціон: премія і виплата в монеті")
    if bet_vol and o.mark_iv:
        notes.append(f"σ ставки {bet_vol:.0%} vs IV опціону {o.mark_iv:.0%}")

    opp = Opportunity(
        strategy="reverse_hedge", coin=c.coin, contract=c, option=o, n_contracts=n, option_qty=q,
        cost_bet=cost_bet, fee_bet=fee_bet, cost_option=cost_opt, fee_option=fee_opt,
        profit_not_touched=a, profit_touched=b, days=days, spot=spot, recovery_level=h_star,
        recovery_buffer=buf, uncovered_days=unc_days, uncovered_prob=unc_prob, uncovered_loss=unc_loss,
        bet_vol=bet_vol, option_iv=o.mark_iv, legs=legs, exits=exits, notes=notes,
        book_bet=[list(x) for x in na[:BOOK_LEVELS]], book_opt=[list(x) for x in oa[:BOOK_LEVELS]],
        ladder=ladder_of(w.steps),
    )
    return opp, "ok"


def ladder_of(steps) -> list[list[float]]:
    """Walk steps with running totals; profit = edge x contracts (before rounding, sell fee and haircut)."""
    out, cum_n, cum_p = [], 0.0, 0.0
    for p_no, p_opt, dn, edge in steps:
        cum_n += dn
        cum_p += dn * edge
        out.append([p_no, p_opt, dn, edge, cum_n, cum_p])
    return out


def alternatives_of(best: Opportunity, others: list[Opportunity]) -> list[dict]:
    return [{"venue": o.option.venue, "instrument": o.option.instrument, "n": o.n_contracts,
             "q": o.option_qty, "capital": o.capital, "min_profit": o.min_profit, "apr": o.apr,
             "uncovered_days": o.uncovered_days}
            for o in sorted(others, key=lambda x: -x.apr) if o is not best and o.min_profit > 0]


def combine(c: Contract, books: list[tuple[OptionQuote, list[Level]]], no_asks: list[Level],
            f: Filters, now: datetime) -> dict | None:
    """Take every profitable level of every candidate option for this bet (estimate before lot rounding).

    Returned only when it uses more than one option, i.e. adds depth beyond the single best option."""
    opts = [(o.key, cover(o.opt_type, o.strike, c.level), [(x.price, x.size) for x in asks],
             opt_fee_rate(o)) for o, asks in books]
    w = walk_pool([(x.price, x.size) for x in no_asks], opts, bet_fee_rate(c), f.max_capital_usd)
    used = [o for o, _ in books if w.q.get(o.key, 0) > 0]
    if w.n <= 0 or len(used) < 2:
        return None
    fee_bet = bet_fee_total(c, w.n, w.cost_bet / w.n)
    legs, cost_opt, fee_opt, payout, sell = [], 0.0, 0.0, 0.0, 0.0
    for o in used:
        q, cost = w.q[o.key], w.cost_opt[o.key]
        cov = cover(o.opt_type, o.strike, c.level)
        fo = fees.option_fee(cost / q, o.index, q, o.fee_rate, o.fee_cap)
        cost_opt += cost
        fee_opt += fo
        payout += q * cov
        sell += option_sell_fee(o.fee_rate, o.fee_cap, cov, c.level, q)
        legs.append({"venue": o.venue, "instrument": o.instrument, "q": q, "cost": cost, "fee": fo,
                     "expiry": o.expiry.isoformat()})
    capital = w.cost_bet + fee_bet + cost_opt + fee_opt
    a = w.n - capital
    b = payout * (1.0 - f.touch_exit_haircut) - sell - capital
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    mn = min(a, b)
    return {"n": w.n, "cost_bet": w.cost_bet, "fee_bet": fee_bet, "capital": capital, "a": a, "b": b,
            "min_profit": mn, "apr": mn / capital * 365.0 / days if capital > 0 else 0.0, "legs": legs,
            "steps": [[p_no, oid.split(":", 1)[1], p_opt, dn, edge]
                      for p_no, oid, p_opt, dn, edge in w.steps]}


def passes(opp: Opportunity, f: Filters) -> str | None:
    if opp.capital < f.min_capital_usd:
        return "capital below minimum"
    if opp.min_profit < f.min_profit_usd:
        return "min profit below threshold"
    if opp.apr < f.min_apr:
        return "APR below threshold"
    return None


# ---------- the whole scan ----------

@dataclass
class ScanResult:
    started: datetime
    opportunities: list[Opportunity] = field(default_factory=list)
    rejected: list[Opportunity] = field(default_factory=list)   # priced but below thresholds (top by APR)
    cross: list[Opportunity] = field(default_factory=list)
    health: dict[str, dict] = field(default_factory=dict)  # venue -> {"ok", "n", "error"}
    spots: dict[str, float] = field(default_factory=dict)
    contracts: list[Contract] = field(default_factory=list)
    options: list[OptionQuote] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


def best_per_contract(opps: list[Opportunity]) -> list[Opportunity]:
    best: dict[str, Opportunity] = {}
    for o in opps:
        k = o.contract.key
        if k not in best or o.apr > best[k].apr:
            best[k] = o
    return sorted(best.values(), key=lambda x: -x.apr)


def scan(cfg: Config, venues, now: datetime | None = None) -> ScanResult:
    """venues: an adapter with contracts(coin, spec), options(coin, spec), spots(coins), book(contract),
    opt_asks(option); exceptions are recorded per venue in result.health and never stop the scan."""
    from .cross import cross_venue

    now = now or datetime.now(UTC)
    res = ScanResult(started=now)
    f = cfg.filters
    res.spots = venues.spots(list(cfg.coins))
    priced: list[Opportunity] = []
    st = {"contracts": 0, "options": 0, "pairs_checked": 0, "pairs_priced": 0}
    for coin, spec in cfg.coins.items():
        contracts = venues.contracts(coin, spec, res.health)
        options = venues.options(coin, spec, res.health)
        res.contracts += contracts
        res.options += options
        st["contracts"] += len(contracts)
        st["options"] += len(options)
        spot = res.spots.get(coin) or next((o.index for o in options if o.index), None)
        if not spot:
            continue
        res.spots.setdefault(coin, spot)
        for c in contracts:
            if contract_ok(c, spot, f, now):
                continue
            cands = candidates(c, options, f)
            st["pairs_checked"] += 1
            if not cands:
                continue
            try:
                no_book, yes_book = venues.book(c)
                # NO bids are the complement of YES asks (the exit side of the bet)
                no_bids = [[round(1.0 - x.price, 6), x.size] for x in yes_book][:BOOK_LEVELS]
            except Exception as e:  # noqa: BLE001 - a broken book must not stop the scan
                log.warning("book %s: %s", c.key, e)
                continue
            mine: list[Opportunity] = []
            books: list[tuple[OptionQuote, list[Level]]] = []
            for _, o in cands:
                try:
                    oa = venues.opt_asks(o)
                except Exception as e:  # noqa: BLE001
                    log.warning("option book %s: %s", o.key, e)
                    continue
                books.append((o, oa))
                opp, _why = price_pair(c, o, no_book, oa, spot, f, now)
                if opp:
                    mine.append(opp)
                    opp.book_bet_bids = no_bids
                    note = getattr(venues, "quote_note", lambda _o: None)(o)
                    if note:
                        opp.notes.append(note)
                    st["pairs_priced"] += 1
                    priced.append(opp)
            if mine:
                top = max(mine, key=lambda x: x.apr)
                top.alternatives = alternatives_of(top, mine)
                top.combined = combine(c, books, no_book, f, now)
    best = best_per_contract(priced)
    res.opportunities = [o for o in best if passes(o, f) is None]
    res.rejected = [o for o in best if passes(o, f) is not None][:30]
    res.cross = cross_venue(res.contracts, venues, cfg, now)
    st["cross"] = len(res.cross)
    res.stats = st
    return res
