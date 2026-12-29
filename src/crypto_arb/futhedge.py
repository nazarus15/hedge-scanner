"""Classic hedge (Crypovo "Тест ціни"; NOT an arbitrage, simulation only): YES on a one-touch contract plus a
perpetual future that loses when the price goes toward the barrier.

Down barrier H < S: YES "dip to H" + LONG Q perp from S.  Up barrier H > S: YES "reach H" + SHORT Q perp.
Sizing: the touch must pay for the futures loss, N - YES cost - Q |S - H| - fees = 0, so
    Q = (N - YES cost - YES fee) / |S - H|.
Branches (at entry prices):
  touched                 -> ~0: the bet pays N, the perp loses Q |S - H|   (B, fees and funding aside)
  the price moves away    -> the perp gains; at RR 1.0 (perp gain = what the bet cost) the perp is closed and
                             the bet sold at its bid: the deal keeps the bet's remaining value  (take profit)
  nothing moves           -> the bet expires at 0: loss = the bet's cost  (A, the worst case)
So it is bought volatility: it pays when the price moves, either way. It is opened only when the bet prices
the movement cheaper than the options do (bet-implied touch vol <= `cheap` x option IV) — the edge.
Funding (OKX 8 h rate, longs pay when > 0) is charged every scan; the perp's margin (notional / leverage) is
counted in the capital. Nothing here places orders.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from .engine import YEAR_S, bet_fee_rate, bet_fee_total, contract_ok
from .models import TOUCH_DOWN, ExitRule, Leg, Level, Opportunity, OptionQuote
from .pricing import cost_of, implied_touch_vol

log = logging.getLogger(__name__)
STRATEGY = "futures_hedge"
PERP_FEE = 0.0005          # OKX USDT-swap taker fee per side
YES_RANGE = (0.20, 0.60)   # the bet must still move: Crypovo enters at ~0.50
MIN_DIST = 0.02            # spot at least 2 % from the barrier
SLIP = 0.02                # walk the YES asks up to 2 cents above the best


def option_iv(c, options: list[OptionQuote], now: datetime) -> float | None:
    """IV of the option nearest to the barrier among the first expiry at or after the bet's deadline - 3 d."""
    near = [o for o in options if o.mark_iv and o.coin == c.coin and o.expiry > now
            and o.expiry >= c.window_end - timedelta(days=3)]
    if not near:
        return None
    exp = min(o.expiry for o in near)
    return min((o for o in near if o.expiry == exp), key=lambda x: abs(x.strike - c.level)).mark_iv


def price(c, yes_asks: list[Level], spot: float, perp: dict, iv: float, now: datetime, capital: float,
          leverage: float) -> Opportunity | None:
    """Size the bet to `capital` (bet, its fee, perp margin and fee); the perp breaks even at the touch."""
    if not yes_asks or capital <= 0:
        return None
    fee = bet_fee_rate(c)
    top = yes_asks[0].price
    if not YES_RANGE[0] <= top <= YES_RANGE[1]:
        return None
    px = perp["price"]
    gap = abs(px - c.level)
    if gap <= 0:
        return None
    # capital per contract: p + fee + margin of the perp per contract ((1 - p - fee) / gap x px / leverage)
    per = top + fee(top) + (1.0 - top - fee(top)) / gap * px * (1.0 / leverage + PERP_FEE)
    want = capital / per
    usable = [(lv.price, lv.size) for lv in yes_asks if lv.price <= top + SLIP]
    n = min(want, sum(s for _, s in usable))
    n = float(int(n)) if c.venue == "kalshi" else round(int(n * 100) / 100.0, 2)
    if n < (5.0 if c.venue == "polymarket" else 1.0):
        return None
    cost, worst = cost_of(usable, n)
    avg = cost / n
    fee_bet = bet_fee_total(c, n, avg)
    q = (n - cost - fee_bet) / gap
    if q <= 0:
        return None
    margin = q * px / leverage
    fee_perp = q * px * PERP_FEE                       # per side
    down = c.kind == TOUCH_DOWN
    days = max((c.window_end - now).total_seconds() / 86400.0, 1e-6)
    bv = implied_touch_vol(min(avg + fee(avg), 0.999), spot, c.level, days * 86400.0 / YEAR_S)
    a = -(cost + fee_bet) - 2 * fee_perp               # nothing moved: the bet expires at 0
    b = n - cost - fee_bet - q * gap - 2 * fee_perp    # touched: the bet pays, the perp loses
    rr = px + (cost + fee_bet) / q * (1 if down else -1)   # perp gain = the bet's cost (RR 1.0)
    side = "лонг" if down else "шорт"
    notes = [
        f"НЕ АРБІТРАЖ: {side} {q:.6g} {c.coin} від {px:,.6g} + YES — заробляє на русі в будь-який бік, "
        f"програє, коли руху немає (до −${cost + fee_bet:,.2f})",
        f"ставка оцінює рух у {bv:.0%} річних проти IV опціонів {iv:.0%}: рух у ставці дешевший" if bv else
        f"IV опціонів {iv:.0%}",
        f"RR 1.0 при {rr:,.6g}: ф'ючерс закривається, ставка продається за bid",
        f"фандинг OKX зараз {perp['funding']:+.4%} за 8 год "
        f"({'лонги платять' if perp['funding'] > 0 else 'шорти платять'})"
        if perp.get("funding") else "фандинг рахується кожен скан",
        "ставку рахують за спотом Binance 1m, ф'ючерс торгується за своєю ціною: торкання на споті без руху "
        "ф'ючерса (і навпаки) дає відхилення від плану",
    ]
    return Opportunity(
        strategy=STRATEGY, coin=c.coin, contract=c, option=None, n_contracts=n, option_qty=q,
        cost_bet=cost, fee_bet=fee_bet, cost_option=margin, fee_option=fee_perp,
        profit_not_touched=a, profit_touched=b, days=days, spot=spot, recovery_level=rr,
        bet_vol=bv, option_iv=iv, margin=margin,
        legs=[Leg(c.venue, c.market_id, "buy", "YES", n, worst, cost, fee_bet),
              Leg("okx", perp["inst"], "buy" if down else "sell", "perp", q, px, margin, fee_perp)],
        exits=[ExitRule("on_touch", "close the perp at market",
                        "торкнулось: ставка платить, ф'ючерс закрити"),
               ExitRule("take_profit", f"perp at {rr:,.6g}: close it and sell the bet",
                        "RR 1.0: ф'ючерс окупив ставку — закрити його і продати ставку"),
               ExitRule("on_resolution", "close the perp",
                        "дедлайн без торкання: ставка згоріла, ф'ючерс закрити")],
        notes=notes, book_bet=[[lv.price, lv.size] for lv in yes_asks[:15]], execution="taker",
    )


def scan(cfg, venues, contracts: list, options: list[OptionQuote], spots: dict,
         now: datetime) -> list[Opportunity]:
    """Contracts whose YES prices movement cheaper than the options, with a perpetual on OKX."""
    f = cfg.filters
    out = []
    for c in contracts:
        spot = spots.get(c.coin)
        if not spot or not c.yes_ask or not c.yes_is_touch or contract_ok(c, spot, f, now):
            continue
        days = (c.window_end - now).total_seconds() / 86400.0
        if not 1.0 <= days <= cfg.futures_max_days or not YES_RANGE[0] <= c.yes_ask <= YES_RANGE[1]:
            continue
        if abs(spot - c.level) / spot < MIN_DIST:
            continue
        iv = option_iv(c, options, now)
        bv = implied_touch_vol(c.yes_ask, spot, c.level, days * 86400.0 / YEAR_S)
        if not iv or not bv or bv > cfg.futures_cheap * iv:
            continue
        perp = venues.perp(c.coin) if hasattr(venues, "perp") else None
        if not perp:
            continue
        try:
            _, yes_book = venues.book(c)
        except Exception as e:  # noqa: BLE001 - a broken book must not stop the scan
            log.warning("futures hedge book %s: %s", c.key, e)
            continue
        opp = price(c, yes_book, spot, perp, iv, now, cfg.futures_capital, cfg.futures_leverage)
        if opp:
            out.append(opp)
    # cheapest movement first
    return sorted(out, key=lambda o: (o.bet_vol or 9.0) / (o.option_iv or 1.0))
