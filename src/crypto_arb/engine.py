"""R1 reverse hedge: NO on a one-touch contract + an option toward the barrier (spec §1, §4).

Network calls happen only through the `Venues` adapter (collectors); `price_pair` and the filters are
pure functions over already fetched books, so they are tested with fixtures.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from . import fees, fill
from .config import Config, Filters
from .models import TOUCH_DOWN, Contract, ExitRule, Leg, Level, Opportunity, OptionQuote
from .pricing import (
    branches,
    bs_price,
    cost_of,
    cover,
    implied_touch_vol,
    net_cover,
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


def opt_fee_rate(o: OptionQuote, maker: bool = False):
    rate = o.maker_fee_rate if maker and o.maker_fee_rate is not None else o.fee_rate
    return lambda p: min(rate * o.index, o.fee_cap * p)


def bet_maker_fee_rate(c: Contract):
    return (lambda p: fees.KALSHI_MAKER_K * p * (1.0 - p)) if c.venue == "kalshi" else (lambda p: 0.0)


def limit_price(bid: float | None, ask: float | None, tick: float) -> float | None:
    """Best resting BUY price: one tick above the best bid without touching the ask (join the bid when the
    spread is a single tick); with no bid, one tick under the ask. None if the book is empty."""
    if bid is None and ask is None:
        return None
    if bid is None:
        return round(ask - tick, 10) if tick and ask - tick > 0 else ask
    p = bid + tick if tick else bid
    if ask is not None and p >= ask - 1e-12:
        p = bid
    return round(p, 10)


def no_limit(c: Contract) -> float | None:
    return limit_price(c.no_bid, c.no_ask, c.tick)


def opt_limit(o: OptionQuote) -> float | None:
    return limit_price(o.bid, o.ask, o.tick)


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


def bet_spread_ok(bid: float | None, ask: float | None, f: Filters) -> bool:
    """A resting limit one tick over the bid is realistic only in a two-sided, narrow book."""
    return bid is not None and ask is not None and bid > 0 and ask - bid <= f.maker_max_bet_spread + 1e-9


def option_spread_ok(o: OptionQuote, f: Filters) -> bool:
    return bool(o.bid and o.ask and (o.ask - o.bid) / o.ask <= f.maker_max_option_spread + 1e-9)


def limit_cap(c: Contract, price: float, f: Filters) -> float:
    """Most contracts a resting bet limit can expect to catch: a share of the 24 h volume (USD / price).
    14.12: most Kalshi deals sat on markets with no trade in 24 h while the limit was sized at $2-9k."""
    vol = c.volume_24h_usd or 0.0
    return f.maker_volume_share * vol / price if price > 0 else 0.0


def leg_quotes(c: Contract, o: OptionQuote, f: Filters):
    """Per-leg choice: a resting limit where the book is two-sided and narrow, else the best ask at market.
    Returns ((bet price, bet fee fn, bet is limit), (option price, option fee fn, option is limit))."""
    ln = no_limit(c)
    if bet_spread_ok(c.no_bid, c.no_ask, f) and ln is not None and limit_cap(c, ln, f) >= _min_bet(c):
        bet = (no_limit(c), bet_maker_fee_rate(c), True)
    else:
        bet = (c.no_ask, bet_fee_rate(c), False)
    if not f.hedge_first and option_spread_ok(o, f) and opt_limit(o) is not None:
        opt = (opt_limit(o), opt_fee_rate(o, True), True)
    else:
        opt = (o.ask, opt_fee_rate(o), False)
    return bet, opt


def smart_edge(c: Contract, o: OptionQuote, f: Filters) -> float | None:
    """Edge per $1 of payout with each leg bought the cheapest realistic way (limit or market)."""
    (ln, bf, _), (lo, of, _) = leg_quotes(c, o, f)
    cov = cover(o.opt_type, o.strike, c.level)
    if ln is None or lo is None or cov <= 0:
        return None
    return 1.0 - ln - bf(ln) - (lo + of(lo)) / cov


def maker_edge(c: Contract, o: OptionQuote, f: Filters | None = None) -> float | None:
    """Edge per $1 of payout with both legs bought by resting limit orders (maker fees)."""
    if f is not None and not (bet_spread_ok(c.no_bid, c.no_ask, f) and option_spread_ok(o, f)):
        return None
    ln, lo = no_limit(c), opt_limit(o)
    cov = cover(o.opt_type, o.strike, c.level)
    if ln is None or lo is None or cov <= 0:
        return None
    return 1.0 - ln - bet_maker_fee_rate(c)(ln) - (lo + opt_fee_rate(o, True)(lo)) / cov


# ---------- quotes from the books (the listing APIs lag) ----------

def sync_contract(c: Contract, no_asks: list[Level], yes_asks: list[Level]) -> Contract:
    """Top of book from the fetched order book: Gamma / listing quotes can be a minute old (14.12: 11 % of
    Polymarket contracts differed by a tick or more), and limit prices are set one tick over the bid."""
    yes_bid = round(1.0 - no_asks[0].price, 6) if no_asks else None
    yes_ask = yes_asks[0].price if yes_asks else None
    if yes_bid == c.yes_bid and yes_ask == c.yes_ask:
        return c
    return replace(c, yes_bid=yes_bid, yes_ask=yes_ask)


def sync_option(o: OptionQuote, asks: list[Level]) -> OptionQuote:
    """Best ask and its size from the option's book; a bid at or above it (stale ticker) is dropped."""
    if not asks or (asks[0].price == o.ask and asks[0].size == o.ask_size):
        return o
    ask = asks[0].price
    return replace(o, ask=ask, ask_size=asks[0].size, bid=o.bid if o.bid and o.bid < ask else None)


def option_sane(o: OptionQuote) -> bool:
    """Reject broken quotes: crossed book, ask under intrinsic value (stale), absurd IV."""
    if o.bid and o.ask and o.bid > o.ask + 1e-12:
        return False
    if o.index and o.ask:
        intrinsic = max(o.strike - o.index, 0.0) if o.opt_type == "put" else max(o.index - o.strike, 0.0)
        if o.ask < intrinsic * 0.98:
            return False
    return not (o.mark_iv and not 0.05 <= o.mark_iv <= 5.0)


# ---------- candidate selection ----------

def contract_ok(c: Contract, spot: float | None, f: Filters, now: datetime) -> str | None:
    """None if the contract is worth pricing, else the reason it is skipped."""
    if c.no_ask is None or c.no_ask >= 1.0:
        return "no NO ask"
    if (c.yes_bid or 0.0) >= f.max_yes or c.no_ask <= 1.0 - f.max_yes:
        return "the market treats it as already touched"   # e.g. a dip earlier in the window
    days = (c.window_end - now).total_seconds() / 86400.0
    if days < f.min_days_left:
        return "closes too soon"
    if spot:
        dist = (spot - c.level) / c.level if c.kind == TOUCH_DOWN else (c.level - spot) / c.level
        if dist < f.min_barrier_distance:
            return "spot at/through the barrier"
    return None


def max_gap_days(c: Contract, f: Filters, now: datetime | None = None) -> float:
    """How many days before the bet deadline the option may expire: fixed, or a share of the time left
    (a 6-month bet can use the quarterly expiry a few days before the deadline; the gap is priced)."""
    left = (c.window_end - (now or datetime.now(UTC))).total_seconds() / 86400.0
    return max(f.max_uncovered_days, f.max_uncovered_frac * left)


def tail_gap_days(c: Contract, f: Filters, now: datetime | None = None) -> float:
    """Gap allowed under full_cover_only: a day at most and a tiny share of a long bet's time (candidates uses
    such an option only when nothing covers the bet fully)."""
    left = (c.window_end - (now or datetime.now(UTC))).total_seconds() / 86400.0
    return max(0.0, min(f.tail_gap_days, f.tail_gap_frac * left))


def option_matches(c: Contract, o: OptionQuote, f: Filters, now: datetime | None = None) -> bool:
    """Right type and side of the barrier, strike not absurdly far, expiry covers (almost) the window."""
    if o.coin != c.coin or o.ask is None or o.ask <= 0 or not option_sane(o):
        return False
    if c.kind == TOUCH_DOWN:
        if o.opt_type != "put" or not (c.level < o.strike <= c.level * (1.0 + f.max_strike_distance)):
            return False
    elif o.opt_type != "call" or not (c.level * (1.0 - f.max_strike_distance) <= o.strike < c.level):
        return False
    gap_days = (c.window_end - o.expiry).total_seconds() / 86400.0
    if gap_days > (tail_gap_days(c, f, now) if f.full_cover_only else max_gap_days(c, f, now)):
        return False
    # an option about to expire covers nothing (15.12, paper #50: it expired 2 min after the entry)
    now = now or datetime.now(UTC)
    life = (o.expiry - now).total_seconds()
    left = (c.window_end - now).total_seconds()
    if life < f.min_option_hours * 3600.0 or (left > 0 and life / left < f.min_cover_frac):
        return False
    return not (o.bid and (o.ask - o.bid) / o.ask > f.max_option_spread)


def candidates(c: Contract, options: list[OptionQuote], f: Filters,
               execution: str = "taker", now: datetime | None = None) -> list[tuple[float, OptionQuote]]:
    """Best options for a contract by top-of-book edge (positive only), at most f.candidates_per_contract,
    with at most one expiry per strike (the earliest covering one is usually the cheapest)."""
    scored = []
    fit = [o for o in options if option_matches(c, o, f, now)]
    if f.full_cover_only and any(o.expiry >= c.window_end for o in options if o.coin == c.coin):
        fit = [o for o in fit if o.expiry >= c.window_end]      # full cover is listed: no gap then
    for o in fit:
        if execution == "maker":    # limits where realistic, market otherwise; or both legs at market
            es = [x for x in (smart_edge(c, o, f), top_edge(c, o)) if x is not None]
            e = max(es) if es else None
        else:
            e = top_edge(c, o)
        if e is not None and e > 0:
            scored.append((e, o))
    scored.sort(key=lambda x: -x[0])
    return scored[: f.candidates_per_contract]


# ---------- pricing one pair ----------

def net_cover_of(c: Contract, o: OptionQuote, f: Filters) -> float:
    cov = cover(o.opt_type, o.strike, c.level)
    return net_cover(cov, f.touch_exit_haircut, option_sell_fee(o.fee_rate, o.fee_cap, cov, c.level, 1.0))


def _min_bet(c: Contract) -> float:
    return PM_MIN_SHARES if c.venue == "polymarket" else 1.0


def _pm_round(n: float) -> float:
    return math.floor(n * 100.0 + 1e-9) / 100.0


def _sizes(c: Contract, o: OptionQuote, q_raw: float, cov: float) -> tuple[float, float, str]:
    """Round the option to its lot, then size the bet to it (Q = N / cover): (n, q, reason if zero).
    Below the minimal lot the option is bought at the minimal lot (over-hedge: more cover than the bet
    needs; the extra premium is in the capital, so the filters decide whether it still pays)."""
    q = round_qty(q_raw, o.qty_step, o.min_qty)
    n = q * cov
    if q <= 0:
        if not o.min_qty or q_raw <= 0:
            return 0.0, 0.0, f"option size {q_raw:.4f} below min order {o.min_qty}"
        q, n = o.min_qty, q_raw * cov
    n = math.floor(n + 1e-9) if c.venue == "kalshi" else _pm_round(n)
    if c.venue == "polymarket" and n < PM_MIN_SHARES:
        return 0.0, 0.0, "bet below Polymarket minimum (5 shares)"
    if n <= 0:
        return 0.0, 0.0, "bet rounds to zero"
    return n, q, ""


def _market_size(c: Contract, o: OptionQuote, na: list, oa: list, net: float, f: Filters,
                 now: datetime) -> tuple[tuple[list, float, float] | None, str]:
    """((walk steps, bet size, option size), "") of the market plan, or (None, why not).

    Three sizes are tried: every level that itself earns the APR minimum (30.12: down to a zero edge the thin
    tail spoiled the average and the whole deal was rejected), the next whole option lot after it, and every
    level with any edge. The one that passes the filters with the most guaranteed dollars wins; if none
    passes, the one with the most dollars (the page then shows how far it is)."""
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    prices = bet_fee_rate(c), opt_fee_rate(o), f.max_capital_usd
    full = walk_books(na, oa, net, *prices)
    if full.n <= 0:
        return None, "no edge in the books"
    part = walk_books(na, oa, net, *prices, return_needed(c, f, now))
    lot = o.qty_step or o.min_qty
    tries = [(full, full.q)]
    if 0 < part.n < full.n:
        tries.append((part, part.q))
        if lot:
            tries.append((full, (math.floor(part.q / lot + 1e-9) + 1) * lot))
    best, why = None, ""
    for w, raw in tries:
        n, q, no = _sizes(c, o, raw, net)
        if not n:
            why = why or no
            continue
        cb, co = cost_of(na, n)[0], cost_of(oa, q)[0]
        if math.isinf(cb) or math.isinf(co):
            why = why or "book too thin after rounding"
            continue
        cap = cb + bet_fee_total(c, n, cb / n) + co
        cap += fees.option_fee(co / q, o.index, q, o.fee_rate, o.fee_cap)
        gain = min(n, q * net) - cap
        ok = (cap >= f.min_capital_usd and gain >= f.min_profit_usd
              and gain / cap * 365.0 / days >= apr_needed(days, f))
        if best is None or (ok, gain) > best[0]:
            best = ((ok, gain), (w.steps, n, q))
    return (best[1], "") if best else (None, why)


def price_pair(c: Contract, o: OptionQuote, no_asks: list[Level], opt_asks: list[Level], spot: float,
               f: Filters, now: datetime, execution: str = "taker") -> tuple[Opportunity | None, str]:
    """Size and price one NO + option pair, then both branches and the risk extras.

    taker: walk both ask books while the marginal pair is profitable (every profitable level).
    maker: both legs as resting limit orders one tick above the best bid (limit_price), maker fees; the size
           is the volume offered at the best ask of each leg (a proxy of the flow that can fill a limit).
    """
    cov = cover(o.opt_type, o.strike, c.level)
    net = net_cover_of(c, o, f)            # sizes: N = Q x net, so both branches end equal
    if cov <= 0 or net <= 0:
        return None, "no cover"
    na = [(x.price, x.size) for x in no_asks]
    oa = [(x.price, x.size) for x in opt_asks]
    steps: list = []
    leg_exec, chance = None, ""
    if execution == "maker":
        (ln, bf, bet_lim), (lo, of, opt_lim) = leg_quotes(c, o, f)
        if not (bet_lim or opt_lim):
            return None, "no leg suits a limit order (spreads too wide): market only"
        if ln is None or lo is None:
            return None, "no quote for a limit order"
        unit = ln + bf(ln) + (lo + of(lo)) / net
        if unit >= 1.0:
            return None, "no edge at limit prices"
        # size: what sellers show at the best ask (flow that can hit a limit / what a market order takes)
        flow_no = na[0][1] if na else 0.0
        flow_opt = (oa[0][1] if oa else (o.ask_size or 0.0)) * net
        n_raw = min(flow_no, flow_opt, f.max_capital_usd / unit)
        if bet_lim:
            n_raw = min(n_raw, limit_cap(c, ln, f))
        if n_raw <= 0:
            return None, "no visible flow to fill a limit"
        n, q, why = _sizes(c, o, n_raw / net, net)
        if not n:
            return None, why
        if not opt_lim and q > (oa[0][1] if oa else (o.ask_size or 0.0)) + 1e-12:
            return None, "option lot above the best ask size"
        cost_bet, worst_no = n * ln, ln
        cost_opt, worst_opt = q * lo, lo
        fee_bet = fees.bet_fee_maker(c.venue, n, ln) if bet_lim else bet_fee_total(c, n, ln)
        rate = o.maker_fee_rate if (opt_lim and o.maker_fee_rate is not None) else o.fee_rate
        fee_opt = fees.option_fee(lo, o.index, q, rate, o.fee_cap)
        leg_exec = {"bet": "limit" if bet_lim else "market", "opt": "limit" if opt_lim else "market"}
        chance = fill.of_limit(c, ln, c.no_ask) if bet_lim else ""
    else:
        if not na or not oa:
            return None, "empty book"
        plan, why = _market_size(c, o, na, oa, net, f, now)
        if plan is None:
            return None, why
        steps, n, q = plan
        cost_bet, worst_no = cost_of(na, n)
        cost_opt, worst_opt = cost_of(oa, q)
        fee_bet = bet_fee_total(c, n, cost_bet / n)
        fee_opt = fees.option_fee(cost_opt / q, o.index, q, o.fee_rate, o.fee_cap)
    sell_fee = option_sell_fee(o.fee_rate, o.fee_cap, cov, c.level, q)
    exit_v, timed = touch_exit_value(c, o, cov, f)
    a, b = branches(n, cost_bet, fee_bet, q, cost_opt, fee_opt, cov, sell_fee, f.touch_exit_haircut,
                    exit_v)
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
    if leg_exec:
        how = {"limit": "ліміт", "market": "маркет"}
        notes.append(f"NO {worst_no:.3f} ({how[leg_exec['bet']]}), опціон ${worst_opt:,.2f}/монета "
                     f"({how[leg_exec['opt']]}) — ліміт виконується не гарантовано; спершу лімітна нога, "
                     "маркетна — одразу після її виконання")
    if timed:
        notes.append(f"при торканні опціон продається з часовою вартістю: ≥ ${exit_v:,.2f}/монета "
                     f"(внутрішня ${cov:,.2f}; IV ×{f.exit_iv_factor:g}, час після дедлайну, − пів-спреду)")
    if q * net > n * 1.02:
        notes.append(f"перехедж: мін. лот опціону {o.min_qty:g} покриває {q * net:,.0f} контрактів, "
                     f"ставка — {n:,.0f}; зайва премія врахована в капіталі")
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
        ladder=ladder_of(steps), execution=execution, leg_exec=leg_exec, fill=chance,
    )
    return opp, "ok"


def pick_execution(mk: Opportunity | None, tk: Opportunity | None, f: Filters) -> Opportunity | None:
    """Maker mode: the limit (or limit + market) trade, unless buying both legs at market makes more
    guaranteed dollars (deeper books) or the limits are not possible at all. Keeps the other as reference."""
    if mk is None:
        if tk is not None:
            tk.notes.insert(0, "лімітом тут не вийде (широкі спреди / мало обсягу) — обидві ноги маркетом")
        return tk
    if tk is not None:
        mk.taker_ref = {"n": tk.n_contracts, "capital": tk.capital, "min_profit": tk.min_profit,
                        "apr": tk.apr}
        mk.ladder = tk.ladder
        if passes(tk, f) is None and (passes(mk, f) is not None or tk.min_profit > mk.min_profit):
            tk.notes.insert(0, f"маркетом вигідніше: мін. ${tk.min_profit:,.2f} проти "
                               f"${mk.min_profit:,.2f} лімітом (глибший стакан)")
            return tk
        if passes(tk, f) is None and mk.fill == fill.LOW:
            tk.notes.insert(0, f"лімітка навряд чи виконається (дала б ${mk.min_profit:,.2f}) — обидві "
                               "ноги маркетом")
            return tk
        if passes(mk, f) is not None and tk.min_profit > max(mk.min_profit, 0.0):
            return tk        # neither passes: show the one that earns more (30.12: a -$2.60 limit hid +$87)
    return mk


def rank(o: Opportunity) -> tuple[bool, float]:
    """Best APR first, but a trade that can be had beats a limit that will hardly fill."""
    return o.fill != fill.LOW and o.min_profit > 0, o.apr


def touch_exit_value(c: Contract, o: OptionQuote, cov: float, f: Filters) -> tuple[float, bool]:
    """What one option sells for when the barrier is touched: at least intrinsic minus the haircut; if the
    option outlives the bet, its Black-Scholes value at H with the time left after the *deadline* (the
    latest possible touch, so the least time value), IV cut to exit_iv_factor, minus half today's spread.
    Measured 14.12: ITM bids sit 1-20 % above intrinsic (median), 10 % of them 1-4 % under it."""
    base = cov * (1.0 - f.touch_exit_haircut)
    t = (o.expiry - c.window_end).total_seconds() / YEAR_S
    if t <= 0 or not o.mark_iv or f.exit_iv_factor <= 0:
        return base, False
    rel = (o.ask - o.bid) / o.ask if o.bid and o.ask else 0.10
    v = bs_price(o.opt_type, c.level, o.strike, t, o.mark_iv * f.exit_iv_factor) * (1.0 - rel / 2.0)
    return (v, True) if v > base else (base, False)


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
    """Take every level that earns the APR minimum, of every candidate option (estimate before lot rounding).

    Returned only when it uses more than one option, i.e. adds depth beyond the single best option."""
    opts = [(o.key, net_cover_of(c, o, f), [(x.price, x.size) for x in asks],
             opt_fee_rate(o)) for o, asks in books]
    w = walk_pool([(x.price, x.size) for x in no_asks], opts, bet_fee_rate(c), f.max_capital_usd,
                  return_needed(c, f, now))
    used = [o for o, _ in books if w.q.get(o.key, 0) > 0]
    if w.n <= 0 or len(used) < 2:
        return None
    fee_bet = bet_fee_total(c, w.n, w.cost_bet / w.n)
    legs, cost_opt, fee_opt, payout = [], 0.0, 0.0, 0.0
    for o in used:
        q, cost = w.q[o.key], w.cost_opt[o.key]
        fo = fees.option_fee(cost / q, o.index, q, o.fee_rate, o.fee_cap)
        cost_opt += cost
        fee_opt += fo
        payout += q * net_cover_of(c, o, f)
        legs.append({"venue": o.venue, "instrument": o.instrument, "q": q, "cost": cost, "fee": fo,
                     "expiry": o.expiry.isoformat()})
    capital = w.cost_bet + fee_bet + cost_opt + fee_opt
    a = w.n - capital
    b = payout - capital
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    mn = min(a, b)
    return {"n": w.n, "cost_bet": w.cost_bet, "fee_bet": fee_bet, "capital": capital, "a": a, "b": b,
            "min_profit": mn, "apr": mn / capital * 365.0 / days if capital > 0 else 0.0, "legs": legs,
            "steps": [[p_no, oid.split(":", 1)[1], p_opt, dn, edge]
                      for p_no, oid, p_opt, dn, edge in w.steps]}


LONG_DAYS = 60.0         # from here on a bet is "long": its own, lower APR minimum


def apr_needed(days: float, f: Filters) -> float:
    return min(f.min_apr, f.min_apr_long) if days >= LONG_DAYS else f.min_apr


def return_needed(c: Contract, f: Filters, now: datetime) -> float:
    """The APR minimum as a return over the bet's remaining life."""
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    return apr_needed(days, f) * days / 365.0


def passes(opp: Opportunity, f: Filters) -> str | None:
    if opp.capital < f.min_capital_usd:
        return f"капітал менший за ${f.min_capital_usd:,.0f}"
    if opp.min_profit < f.min_profit_usd:
        return f"прибуток менший за ${f.min_profit_usd:,.0f}"
    if opp.capital > 0 and opp.min_profit / opp.capital < f.min_profit_frac:
        return f"прибуток менший за {f.min_profit_frac:.1%} капіталу"
    need = apr_needed(opp.days, f)
    if opp.apr < need:
        return f"APR менший за {need:.0%}"
    return None


# ---------- the whole scan ----------

@dataclass
class ScanResult:
    started: datetime
    opportunities: list[Opportunity] = field(default_factory=list)
    rejected: list[Opportunity] = field(default_factory=list)   # priced but below thresholds (top by APR)
    digital: list[Opportunity] = field(default_factory=list)    # R2: digital vs option spread (display only)
    ladder: list[Opportunity] = field(default_factory=list)     # one venue: YES easier + NO harder level
    cross: list[Opportunity] = field(default_factory=list)
    mirror: list[Opportunity] = field(default_factory=list)     # YES + sold option: risky, simulation only
    futures: list[Opportunity] = field(default_factory=list)    # YES + perpetual (classic hedge): sim only
    health: dict[str, dict] = field(default_factory=dict)  # venue -> {"ok", "n", "error"}
    spots: dict[str, float] = field(default_factory=dict)
    contracts: list[Contract] = field(default_factory=list)
    options: list[OptionQuote] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


def vol_gap(c: Contract, options: list[OptionQuote], spot: float, now: datetime) -> dict | None:
    """Bet-implied touch volatility (from the YES mid) vs the option IV nearest to the barrier and deadline.
    ratio > 1: the bet prices more movement than options (NO rich: reverse hedges); < 1: YES cheap."""
    if c.yes_bid is None or c.yes_ask is None:
        return None
    days = (c.window_end - now).total_seconds() / 86400.0
    if days <= 0.5:
        return None
    mid = (c.yes_bid + c.yes_ask) / 2.0
    bv = implied_touch_vol(mid, spot, c.level, days / 365.0)
    near = [o for o in options if o.mark_iv and o.coin == c.coin
            and o.expiry >= c.window_end - timedelta(days=3)]
    if not bv or not near:
        return None
    exp = min(o.expiry for o in near)
    o = min((o for o in near if o.expiry == exp), key=lambda x: abs(x.strike - c.level))
    return {"coin": c.coin, "title": c.title, "url": c.url, "venue": c.venue, "kind": c.kind,
            "level": c.level, "days": days, "yes": mid, "bet_vol": bv, "opt_iv": o.mark_iv,
            "opt": f"{o.venue} {o.instrument}", "ratio": bv / o.mark_iv}


def _r2(coin: str, options: list[OptionQuote], venues, f: Filters, now: datetime, health: dict) -> list:
    """R2 for the option expiries of the next 26 hours that have an exactly matching Kalshi digital."""
    from . import r2

    opts = [o for o in options if o.venue in ("deribit", "okx")]
    out = []
    for exp in sorted({o.expiry for o in opts if now < o.expiry <= now + timedelta(hours=26)}):
        cs = venues.digitals(coin, exp, health)
        try:
            out += r2.scan_coin(cs, opts, venues, f.r2_buffer, now)
        except Exception as e:  # noqa: BLE001 - R2 must not stop the scan
            log.warning("r2 %s %s: %s", coin, exp, e)
    return out


def real_legs(o: Opportunity) -> None:
    """A "which first" synthetic NO is `mult` shares of one outcome: show the order as it is placed."""
    synth = {c.market_id: c for c in (o.contract, o.other_contract) if c is not None and c.mult != 1.0}
    for lg in o.legs:
        c = synth.get(lg.instrument)
        if c and lg.outcome == "NO":
            lg.outcome, lg.qty, lg.limit_price = c.outcome, lg.qty * c.mult, lg.limit_price / c.mult
    if synth and not any("синтетичний NO" in n for n in o.notes):
        c = next(iter(synth.values()))
        o.notes.insert(0, f"синтетичний NO: ринок «що раніше», {c.mult:g} частки «{c.outcome}» на кожен NO. "
                          "Платять 2 (свій рівень першим), 1 (жоден до дедлайну — 50/50) "
                          "або 0 (інший рівень першим): "
                          "не менше за NO у кожному випадку; у плані бонус «свій рівень першим» не рахується")


def is_long(o: Opportunity, f: Filters) -> bool:
    """A long bet that pays the minimum profit and fails only on the yearly rate."""
    return o.days >= LONG_DAYS and passes(o, replace(f, min_apr=0.0)) is None


def best_per_contract(opps: list[Opportunity]) -> list[Opportunity]:
    best: dict[str, Opportunity] = {}
    for o in opps:
        k = o.contract.key
        if k not in best or rank(o) > rank(best[k]):
            best[k] = o
    return sorted(best.values(), key=lambda x: -x.apr)


def scan(cfg: Config, venues, now: datetime | None = None) -> ScanResult:
    """venues: an adapter with contracts(coin, spec), options(coin, spec), spots(coins), book(contract),
    opt_asks(option); exceptions are recorded per venue in result.health and never stop the scan."""
    from . import gapwatch
    from .cross import cross_venue

    now = now or datetime.now(UTC)
    res = ScanResult(started=now)
    f = cfg.filters
    res.spots = venues.spots(list(cfg.coins))
    priced: list[Opportunity] = []
    st = {"contracts": 0, "options": 0, "pairs_checked": 0, "pairs_priced": 0}
    gaps: list[dict] = []
    almost: list[tuple] = []
    digital: list[Opportunity] = []
    for coin, spec in cfg.coins.items():
        far = now + timedelta(days=f.max_days_left)
        contracts = [c for c in venues.contracts(coin, spec, res.health) if c.window_end <= far]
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
            g = vol_gap(c, options, spot, now) if c.yes_is_touch else None
            if g and 0.05 <= c.yes_bid <= 0.95:     # 1-tick prices make the implied vol meaningless
                gaps.append(g)
        for c in contracts:
            if contract_ok(c, spot, f, now):
                continue
            almost += [(e, c, o, spot) for e, o in gapwatch.find(c, options, f, now)]
            cands = candidates(c, options, f, cfg.execution, now)
            st["pairs_checked"] += 1
            if not cands:
                continue
            try:
                no_book, yes_book = venues.book(c)
                c = sync_contract(c, no_book, yes_book)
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
                o = sync_option(o, oa)
                if not option_sane(o):
                    continue
                books.append((o, oa))
                opp, _why = price_pair(c, o, no_book, oa, spot, f, now, cfg.execution)
                if cfg.execution == "maker":
                    tk, _ = price_pair(c, o, no_book, oa, spot, f, now, "taker")
                    opp = pick_execution(opp, tk, f)
                if opp:
                    mine.append(opp)
                    opp.book_bet_bids = no_bids
                    note = getattr(venues, "quote_note", lambda _o: None)(o)
                    if note:
                        opp.notes.append(note)
                    st["pairs_priced"] += 1
                    priced.append(opp)
            if mine:
                top = max(mine, key=rank)
                top.alternatives = alternatives_of(top, mine)
                top.combined = combine(c, books, no_book, f, now)
        if spec.get("kalshi") and hasattr(venues, "digitals"):
            digital += _r2(coin, options, venues, f, now, res.health)
    best = best_per_contract(priced)
    res.opportunities = [o for o in best if passes(o, f) is None]
    failed = [o for o in best if passes(o, f) is not None]       # best APR first ...
    res.rejected = failed[:30] + [o for o in failed[30:] if is_long(o, f)]   # ... and the paying long bets
    for o in res.rejected:
        o.reject = passes(o, f) or ""
    res.cross = [o for o in cross_venue(res.contracts, venues, cfg, now) if passes(o, f) is None]
    st["cross"] = len(res.cross)
    res.digital = sorted((o for o in digital if passes(o, f) is None), key=lambda o: -o.min_profit)
    st["digital"] = len(res.digital)
    from .ladder import ladder
    res.ladder = [o for o in ladder(res.contracts, venues, cfg, now) if passes(o, f) is None]
    st["ladder"] = len(res.ladder)
    if getattr(cfg, "mirror_enabled", False):
        from .mirror import scan as mirror_scan
        try:
            res.mirror = [o for o in mirror_scan(cfg, venues, res.contracts, res.options, res.spots, now)
                          if passes(o, f) is None]
        except Exception as e:  # noqa: BLE001 - the risky extra must not stop the scan
            log.warning("mirror: %s", e)
    st["mirror"] = len(res.mirror)
    if getattr(cfg, "futures_enabled", False):
        from .futhedge import scan as futures_scan
        try:
            res.futures = futures_scan(cfg, venues, res.contracts, res.options, res.spots, now)[:20]
        except Exception as e:  # noqa: BLE001 - the extra must not stop the scan
            log.warning("futures hedge: %s", e)
    st["futures"] = len(res.futures)
    for o in [*res.opportunities, *res.rejected, *res.cross, *res.ladder]:
        real_legs(o)
    gaps.sort(key=lambda g: -g["ratio"])
    st["almost_found"], st["almost"] = len(almost), gapwatch.price(almost, venues, f, now)
    st["vol_gaps"] = gaps[:12] + [g for g in gaps[-12:] if g not in gaps[:12]]   # both ends
    res.stats = st
    return res
