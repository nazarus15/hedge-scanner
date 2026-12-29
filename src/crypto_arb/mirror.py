"""Mirror hedge (RISKY, simulation only): YES on a one-touch contract + a SOLD option beyond the barrier.

Up barrier H: sell a call with strike K >= H expiring no later than the bet's deadline (down: a put, K <= H).
  not touched  -> YES is lost, the option expires worthless (the price never reached H <= K):
                  A = premium - sell fee - YES cost
  touched      -> YES pays $1 a contract, the sold option is bought back at once:
                  B = N + premium - sell fee - YES cost - Q * (buyback + buy fee)
The buyback is NOT known in advance: it is modelled at its worst — the touch right now (the most time value
left) with the IV raised by `iv_up` (a move to the barrier lifts the IV) plus half the spread. A later touch
costs less, a touch after the option expired costs nothing. So the profit is model-based, not an arbitrage.
Sizing Q = N / (buyback + buy fee) makes A = B; it pays iff
    (bid - sell fee) / (buyback + buy fee) > YES ask + YES fee   per contract.
Capital = YES cost and fees + an estimate of the margin for the short option (returned at the end).
Nothing here places orders: the deals feed the simulation tab only.
"""

from __future__ import annotations

import logging
from datetime import datetime

from .config import Config
from .engine import YEAR_S, bet_fee_rate, bet_fee_total, contract_ok, option_sane, sync_contract
from .fees import option_fee
from .models import TOUCH_DOWN, ExitRule, Leg, Level, Opportunity, OptionQuote
from .pricing import bs_price, round_qty

log = logging.getLogger(__name__)
STRATEGY = "mirror_hedge"
MIN_HOURS = 6.0           # options closer to expiry than this are skipped (no time to manage the short)
CANDIDATES = 3            # option books fetched per contract at most


def side(c) -> str:
    return "put" if c.kind == TOUCH_DOWN else "call"


def matches(c, o: OptionQuote, now: datetime) -> bool:
    """Right type, strike at or beyond the barrier, expiry inside the bet window, a bid and an IV."""
    if o.coin != c.coin or o.opt_type != side(c) or not o.bid or not o.mark_iv or not option_sane(o):
        return False
    beyond = o.strike <= c.level if c.kind == TOUCH_DOWN else o.strike >= c.level
    left_h = (o.expiry - now).total_seconds() / 3600.0
    return beyond and left_h >= MIN_HOURS and o.expiry <= c.window_end


def buyback(c, o: OptionQuote, now: datetime, iv_up: float) -> float:
    """Worst buyback per coin at the touch: Black-Scholes at S = H with all the time left, IV x iv_up,
    plus half today's relative spread."""
    t = max((o.expiry - now).total_seconds() / YEAR_S, 0.0)
    rel = (o.ask - o.bid) / o.ask if o.bid and o.ask else 0.10
    return bs_price(o.opt_type, c.level, o.strike, t, o.mark_iv * iv_up) * (1.0 + rel / 2.0)


def margin(o: OptionQuote, q: float) -> float:
    """Initial margin of a short option, Deribit-style estimate: max(15 % - OTM, 10 %) of the index + mark."""
    otm = max(o.strike - o.index, 0.0) if o.opt_type == "call" else max(o.index - o.strike, 0.0)
    return q * (max(0.15 * o.index - otm, 0.10 * o.index) + o.bid)


def _fee(o: OptionQuote, px: float) -> float:
    return option_fee(px, o.index, 1.0, o.fee_rate, o.fee_cap)


def ratio(c, o: OptionQuote, now: datetime, iv_up: float) -> float:
    """Dollars of premium kept per dollar of payout covered: the most a YES contract may cost."""
    bb = buyback(c, o, now, iv_up)
    return (o.bid - _fee(o, o.bid)) / (bb + _fee(o, bb)) if bb > 0 else 0.0


def implausible(c, o: OptionQuote, now: datetime, iv_up: float) -> str | None:
    """Why the quote cannot be real, or None. The option is beyond the barrier, so at the touch it is worth at
    least what it is worth now: a bid above the worst buyback means broken data (wrong units, a stale or
    crossed book), not an edge. Without the size of the bid the short cannot be sized: skipped too."""
    if not o.bid_size:
        return "no bid size"
    if o.bid >= buyback(c, o, now, iv_up):
        return "bid above the buyback at the barrier"
    if o.ask and o.bid > o.ask:
        return "crossed book"
    return None


def top_edge(c, o: OptionQuote, now: datetime, iv_up: float) -> float | None:
    if not c.yes_ask or implausible(c, o, now, iv_up):
        return None
    return ratio(c, o, now, iv_up) - c.yes_ask - bet_fee_rate(c)(c.yes_ask)


def price(c, o: OptionQuote, yes_asks: list[Level], spot: float, now: datetime, iv_up: float,
          max_capital: float) -> Opportunity | None:
    """Walk the YES asks while a contract costs less than the premium kept per $1; size the short to them."""
    bb = buyback(c, o, now, iv_up)
    fb = _fee(o, bb)
    fs = _fee(o, o.bid)
    r = (o.bid - fs) / (bb + fb) if bb > 0 else 0.0
    if r <= 0 or implausible(c, o, now, iv_up):
        return None
    fee = bet_fee_rate(c)
    n_cap = o.bid_size * (bb + fb)          # the short is no larger than the bid it is sold into
    n = 0.0
    for lv in yes_asks:
        if lv.price + fee(lv.price) >= r:
            break
        n += lv.size
    n = min(n, n_cap)
    if n <= 0:
        return None
    q = round_qty(n / (bb + fb), o.qty_step, o.min_qty)
    if q <= 0:
        return None
    n = min(n, q * (bb + fb))
    n = float(int(n)) if c.venue == "kalshi" else round(int(n * 100) / 100.0, 2)
    if n < (5.0 if c.venue == "polymarket" else 1.0):
        return None
    cost, worst = 0.0, 0.0
    left = n
    for lv in yes_asks:
        take = min(left, lv.size)
        cost += take * lv.price
        worst = lv.price
        left -= take
        if left <= 1e-9:
            break
    if left > 1e-9:
        return None
    fee_bet = bet_fee_total(c, n, cost / n)
    premium, fee_opt, mg = q * o.bid, q * fs, margin(o, q)
    if mg + cost + fee_bet + fee_opt > max_capital:
        return None
    a = premium - fee_opt - cost - fee_bet
    b = n + premium - fee_opt - cost - fee_bet - q * (bb + fb)
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    gap = (c.window_end - o.expiry).total_seconds() / 86400.0
    side_ua = "вище" if c.kind != TOUCH_DOWN else "нижче"
    notes = [
        f"РИЗИКОВА: при торканні проданий {o.instrument} треба одразу викупити. План B рахує найгірший викуп "
        f"(торкання зараз, IV ×{iv_up:g}): ${bb:,.2f}/монета; пізніше торкання — дешевше",
        f"маржа під проданий опціон (оцінка) ${mg:,.2f} у капіталі; не викупиш — збиток без межі",
        "PM рахує торкання за Binance 1m, опціон — за індексом біржі: якщо індекс на експірації "
        f"{side_ua} страйку без торкання ставки — збиток на різницю",
    ]
    if gap > 0:
        notes.append(f"опціон спливає на {gap:.1f} дн раніше за ставку: торкання після цього — без викупу")
    return Opportunity(
        strategy=STRATEGY, coin=c.coin, contract=c, option=o, n_contracts=n, option_qty=q,
        cost_bet=cost, fee_bet=fee_bet, cost_option=mg, fee_option=fee_opt,
        profit_not_touched=a, profit_touched=b, days=days, spot=spot, option_iv=o.mark_iv,
        premium=premium, buyback=bb, margin=mg,
        legs=[Leg(c.venue, c.market_id, "buy", "YES", n, worst, cost, fee_bet),
              Leg(o.venue, o.instrument, "sell", o.opt_type, q,
                  o.bid / (o.index if o.settlement == "inverse" else 1.0), -premium, fee_opt)],
        exits=[ExitRule("on_touch", f"buy back {o.instrument} at market",
                        "торкнулось: YES виграв, проданий опціон викупити одразу"),
               ExitRule("on_resolution", "let the option expire",
                        "не торкнулось: YES програв, опціон згорає — премія лишається")],
        notes=notes, book_bet=[[lv.price, lv.size] for lv in yes_asks[:15]], execution="taker",
    )


def scan(cfg: Config, venues, contracts: list, options: list[OptionQuote], spots: dict,
         now: datetime) -> list[Opportunity]:
    """Best mirror per contract among the options with a positive top-of-book edge."""
    f, iv_up = cfg.filters, cfg.mirror_iv_up
    out = []
    for c in contracts:
        spot = spots.get(c.coin)
        if not c.yes_ask or not c.yes_is_touch or contract_ok(c, spot, f, now):
            continue
        cands = sorted(((e, o) for o in options if matches(c, o, now)
                        and (e := top_edge(c, o, now, iv_up)) is not None and e > 0), key=lambda x: -x[0])
        if not cands:
            continue
        try:
            no_book, yes_book = venues.book(c)
        except Exception as e:  # noqa: BLE001 - a broken book must not stop the scan
            log.warning("mirror book %s: %s", c.key, e)
            continue
        c2 = sync_contract(c, no_book, yes_book)
        best = None
        for _, o in cands[:CANDIDATES]:
            opp = price(c2, o, yes_book, spot or o.index, now, iv_up, f.max_capital_usd)
            if opp and opp.min_profit > 0 and (best is None or opp.apr > best.apr):
                best = opp
        if best:
            out.append(best)
    return sorted(out, key=lambda o: -o.apr)
