"""R2: "above X at T" digital (Kalshi KX<COIN>D) against an option vertical spread expiring at the same T.

Static arbitrage, no path:
  A) NO(X) + bull call spread long K1 / short K2, K1 < K2 <= X·(1 - buffer). Q coins of the spread pay
     Q·(K2 - K1) >= N whenever the price ends above X (then NO loses), NO pays N otherwise.
  B) YES(X) + bear put spread long K2 / short K1, X·(1 + buffer) <= K1 < K2. Puts pay >= N below X.
Guaranteed = N - cost (both outcomes; between the strikes both legs can pay: a bonus, not counted).
The buffer covers the settlement-source basis: Kalshi BRTI 60-s average vs the option venue's index.
Display only: nothing here places orders.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from .fees import kalshi_fee, option_fee
from .models import Contract, Leg, Level, Opportunity, OptionQuote

STRATEGY = "digital_spread"
TOL_S = 60.0


@dataclass
class Pair:
    side: str              # "NO" (arb A, call spread) | "YES" (arb B, put spread)
    long: OptionQuote
    short: OptionQuote
    edge: float            # $ per $1 of payout at top-of-book quotes, before fees


def same_time(c: Contract, o: OptionQuote) -> bool:
    return abs((c.window_end - o.expiry).total_seconds()) <= TOL_S


def pairs(c: Contract, options: list[OptionQuote], buffer: float) -> list[Pair]:
    """Every vertical spread that covers the digital, ranked by top-of-book edge (best first)."""
    x = c.level
    opts = [o for o in options if same_time(c, o) and o.bid and o.ask and o.bid < o.ask]
    out = []
    no_px = 1.0 - c.yes_bid if c.yes_bid else None
    if no_px is not None:
        calls = sorted((o for o in opts if o.opt_type == "call" and o.strike <= x * (1 - buffer)),
                       key=lambda o: o.strike)
        for i, lo in enumerate(calls):
            for hi in calls[i + 1:]:
                if hi.venue == lo.venue:
                    w = hi.strike - lo.strike
                    out.append(Pair("NO", lo, hi, 1.0 - no_px - (lo.ask - hi.bid) / w))
    if c.yes_ask:
        puts = sorted((o for o in opts if o.opt_type == "put" and o.strike >= x * (1 + buffer)),
                      key=lambda o: o.strike)
        for i, lo in enumerate(puts):
            for hi in puts[i + 1:]:
                if hi.venue == lo.venue:
                    w = hi.strike - lo.strike
                    out.append(Pair("YES", hi, lo, 1.0 - c.yes_ask - (hi.ask - lo.bid) / w))
    return sorted(out, key=lambda p: -p.edge)


def _walk(levels: list[Level], n: float) -> tuple[float, float, float]:
    """(filled, cost, worst price) taking up to n from asks best first."""
    got = cost = worst = 0.0
    for lv in levels:
        take = min(lv.size, n - got)
        if take <= 0:
            break
        got += take
        cost += take * lv.price
        worst = lv.price
    return got, cost, worst


def _floor(q: float, step: float) -> float:
    return math.floor(q / step + 1e-9) * step if step > 0 else q


def price(c: Contract, p: Pair, bet_asks: list[Level], long_asks: list[Level], short_bids: list[Level],
          now: datetime) -> Opportunity | None:
    """Size by the top levels of both option books and the bet book; taker on every leg."""
    if not (bet_asks and long_asks and short_bids):
        return None
    lo_a, sh_b = long_asks[0], short_bids[0]
    w = abs(p.long.strike - p.short.strike)
    step = max(p.long.qty_step, p.short.qty_step)
    q = _floor(min(lo_a.size, sh_b.size, sum(lv.size for lv in bet_asks) / w), step)
    if q < max(p.long.min_qty, p.short.min_qty):
        return None
    n = math.floor(q * w + 1e-9)            # Kalshi: whole contracts; the spread pays q·w >= n
    got, cost_bet, worst = _walk(bet_asks, n)
    if n <= 0 or got < n:
        return None
    fee_bet = kalshi_fee(n, cost_bet / n)
    cost_opt = q * (lo_a.price - sh_b.price)
    fee_long = option_fee(lo_a.price, p.long.index, q, p.long.fee_rate, p.long.fee_cap)
    fee_short = option_fee(sh_b.price, p.short.index, q, p.short.fee_rate, p.short.fee_cap)
    fee_opt = fee_long + fee_short
    profit = n - cost_bet - fee_bet - cost_opt - fee_opt
    days = max((c.window_end - now).total_seconds() / 86400.0, 1 / 1440)
    kind = "кол" if p.side == "NO" else "пут"
    notes = [
        f"{kind}-спред: купити {p.long.instrument}, продати {p.short.instrument} — коротка нога потребує "
        "маржі (не в капіталі)",
        f"запас між X={c.level:,.6g} і страйком {p.short.strike:,.6g} "
        "покриває різницю індексів: Kalshi — середнє BRTI за 60 с, опціон — індекс біржі",
    ]
    if p.long.settlement == "inverse":
        notes.append("опціони Deribit/OKX розраховуються в монеті: виплату одразу конвертувати в USD")
    return Opportunity(
        strategy=STRATEGY, coin=c.coin, contract=c, option=p.long, n_contracts=n, option_qty=q,
        cost_bet=cost_bet, fee_bet=fee_bet, cost_option=cost_opt, fee_option=fee_opt,
        profit_not_touched=profit, profit_touched=profit, days=days, spot=p.long.index,
        legs=[Leg("kalshi", c.market_id, "buy", p.side, n, worst, cost_bet, fee_bet),
              Leg(p.long.venue, p.long.instrument, "buy", p.long.opt_type, q, lo_a.price, q * lo_a.price,
                  fee_long),
              Leg(p.short.venue, p.short.instrument, "sell", p.short.opt_type, q, sh_b.price,
                  -q * sh_b.price, fee_short)],
        notes=notes, short_option=p.short, book_bet=[[lv.price, lv.size] for lv in bet_asks[:10]],
        book_opt=[[lv.price, lv.size] for lv in long_asks[:10]],
        book_bet_bids=[[lv.price, lv.size] for lv in short_bids[:10]],
    )


def scan_coin(contracts: list[Contract], options: list[OptionQuote], venues, buffer: float, now: datetime,
              top: int = 3) -> list[Opportunity]:
    """Price the `top` best pairs of each digital with real books; best result per digital."""
    out = []
    for c in contracts:
        best = None
        for p in [p for p in pairs(c, options, buffer) if p.edge > 0][:top]:
            no_asks, yes_asks = venues.book(c)
            long_asks, _ = venues.opt_book(p.long)
            _, short_bids = venues.opt_book(p.short)
            o = price(c, p, no_asks if p.side == "NO" else yes_asks, long_asks, short_bids, now)
            if o and (best is None or o.min_profit > best.min_profit):
                best = o
        if best:
            out.append(best)
    return out
