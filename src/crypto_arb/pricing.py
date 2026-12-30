"""Math of the reverse hedge: NO on a one-touch contract + a vanilla option toward the barrier.

Down barrier H, put strike K > H (up barrier: call, K < H); cover = |K - H| = option intrinsic value at H.
  A (not touched) = N - cost_NO - fee_NO - cost_opt - fee_opt                  (option expires worthless)
  B (touched)     = Q * cover * (1 - haircut) - sell_fee - cost_NO - fee_NO - cost_opt - fee_opt
Best size: N* = Q * net_cover (A = B), net_cover = cover * (1 - haircut) - sell fee per coin: what one option
really brings at the touch. (Until 30.12.2026 N = Q * cover: B was short by the haircut, ~1 % of the payout,
which is most of the edge of a far barrier with NO at 0.95+.) The hedge exists iff
  (P + fee) / net_cover < 1 - NO_ask - fee_NO.
Pure functions, stdlib only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .fees import option_fee


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def cover(opt_type: str, strike: float, level: float) -> float:
    """Intrinsic value per coin unit of the option with the price exactly at the barrier (0: wrong side)."""
    return max(strike - level, 0.0) if opt_type == "put" else max(level - strike, 0.0)


def net_cover(cov: float, haircut: float, sell_fee_per_unit: float) -> float:
    """Cash one coin of the option brings at the touch in the worst accepted sale (no time value counted)."""
    return max(cov * (1.0 - haircut) - sell_fee_per_unit, 0.0)


def touch_prob(spot: float, level: float, years: float, vol: float) -> float:
    """Probability that a driftless lognormal price touches `level` within `years` (reflection principle)."""
    if spot <= 0 or level <= 0 or vol <= 0 or years <= 0:
        return 0.0
    d = abs(math.log(level / spot)) / (vol * math.sqrt(years))
    return min(1.0, 2.0 * norm_cdf(-d))


def implied_touch_vol(prob: float, spot: float, level: float, years: float) -> float | None:
    """Volatility at which touch_prob equals `prob` (bisection); None outside the solvable range."""
    if not 0.0 < prob < 1.0 or years <= 0 or spot <= 0 or level <= 0 or spot == level:
        return None
    lo, hi = 1e-4, 20.0
    if touch_prob(spot, level, years, hi) < prob:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if touch_prob(spot, level, years, mid) < prob:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def bs_price(opt_type: str, spot: float, strike: float, years: float, vol: float) -> float:
    """Black–Scholes price with zero rates (crypto options quote against the forward; good enough here)."""
    if years <= 0 or vol <= 0:
        return max(strike - spot, 0.0) if opt_type == "put" else max(spot - strike, 0.0)
    sd = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if opt_type == "call":
        return spot * norm_cdf(d1) - strike * norm_cdf(d2)
    return strike * norm_cdf(-d2) - spot * norm_cdf(-d1)


def recovery_level(opt_type: str, strike: float, qty: float, capital: float) -> float | None:
    """Price at which selling the option still returns the whole capital (branch B break-even)."""
    if qty <= 0:
        return None
    return strike - capital / qty if opt_type == "put" else strike + capital / qty


@dataclass
class Walk:
    """Result of walking two order books together."""

    n: float = 0.0             # NO contracts bought
    cost_bet: float = 0.0
    q: float = 0.0             # option coin units bought
    cost_opt: float = 0.0
    worst_no: float = 0.0
    worst_opt: float = 0.0
    steps: list = field(default_factory=list)   # (NO price, option price, NO contracts, edge per contract)


def walk_books(no_asks: list[tuple[float, float]], opt_asks: list[tuple[float, float]], cov: float,
               bet_fee_per_contract, opt_fee_per_unit, max_capital: float,
               min_return: float = 0.0) -> Walk:
    """Buy NO and options in the ratio Q = N / cov while the marginal pair still has an edge.

    no_asks: [(price $/contract, contracts)], opt_asks: [(price $/coin, coin units)], best first.
    bet_fee_per_contract(price) and opt_fee_per_unit(price) give marginal fees. Stops at max_capital
    and where a further pair returns less than min_return of its own cost.
    """
    w = Walk()
    i = j = 0
    no_left = no_asks[0][1] if no_asks else 0.0
    opt_left = opt_asks[0][1] if opt_asks else 0.0
    while i < len(no_asks) and j < len(opt_asks) and cov > 0:
        p_no, p_opt = no_asks[i][0], opt_asks[j][0]
        edge = (1.0 - p_no - bet_fee_per_contract(p_no)) - (p_opt + opt_fee_per_unit(p_opt)) / cov
        unit_capital = 1.0 - edge
        if edge <= 0 or edge < min_return * unit_capital:
            break
        dn = min(no_left, opt_left * cov)
        room = max_capital - (w.cost_bet + w.cost_opt)
        if room <= 0:
            break
        dn = min(dn, room / unit_capital)
        w.n += dn
        w.cost_bet += dn * p_no
        w.q += dn / cov
        w.cost_opt += dn / cov * p_opt
        w.worst_no, w.worst_opt = p_no, p_opt
        w.steps.append((p_no, p_opt, dn, edge))
        no_left -= dn
        opt_left -= dn / cov
        if no_left <= 1e-9:
            i += 1
            no_left = no_asks[i][1] if i < len(no_asks) else 0.0
        if opt_left <= 1e-12:
            j += 1
            opt_left = opt_asks[j][1] if j < len(opt_asks) else 0.0
        if dn < 1e-9:
            break
    return w


@dataclass
class PoolWalk:
    """NO bought against several options at once: each slice is balanced with its own option."""

    n: float = 0.0
    cost_bet: float = 0.0
    q: dict = field(default_factory=dict)          # option id -> coin units
    cost_opt: dict = field(default_factory=dict)   # option id -> USD
    steps: list = field(default_factory=list)      # (NO price, option id, option price, NO contracts, edge)


def walk_pool(no_asks: list[tuple[float, float]], options: list[tuple], bet_fee_per_contract,
              max_capital: float, min_return: float = 0.0) -> PoolWalk:
    """All profitable levels of all candidate options for one bet.

    options: [(id, cover, [(price $/coin, coin units)], opt_fee_per_unit)]. Option levels are pooled and
    taken cheapest per $1 of cover first, so the walk ends exactly where no option level is profitable
    against the next NO level. A slice of dn NO contracts takes dn / cover coins of its option:
    A = B per slice.
    """
    pool = []
    for oid, cov, asks, fee in options:
        if cov <= 0:
            continue
        for p, size in asks:
            pool.append(((p + fee(p)) / cov, oid, cov, p, size * cov))   # capacity in NO contracts
    pool.sort(key=lambda x: x[0])
    w = PoolWalk()
    i = j = 0
    no_left = no_asks[0][1] if no_asks else 0.0
    cap_left = pool[0][4] if pool else 0.0
    while i < len(no_asks) and j < len(pool):
        p_no = no_asks[i][0]
        unit, oid, cov, p_opt, _ = pool[j]
        edge = 1.0 - p_no - bet_fee_per_contract(p_no) - unit
        if edge <= 0 or edge < min_return * (1.0 - edge):
            break
        room = max_capital - (w.cost_bet + sum(w.cost_opt.values()))
        if room <= 0:
            break
        dn = min(no_left, cap_left, room / (p_no + bet_fee_per_contract(p_no) + unit))
        w.n += dn
        w.cost_bet += dn * p_no
        w.q[oid] = w.q.get(oid, 0.0) + dn / cov
        w.cost_opt[oid] = w.cost_opt.get(oid, 0.0) + dn / cov * p_opt
        w.steps.append((p_no, oid, p_opt, dn, edge))
        no_left -= dn
        cap_left -= dn
        if no_left <= 1e-9:
            i += 1
            no_left = no_asks[i][1] if i < len(no_asks) else 0.0
        if cap_left <= 1e-9:
            j += 1
            cap_left = pool[j][4] if j < len(pool) else 0.0
        if dn < 1e-9:
            break
    return w


def round_qty(q: float, step: float, min_qty: float) -> float:
    """Round down to the venue step; 0 if below the minimal order."""
    if step <= 0:
        return q if q >= min_qty else 0.0
    r = math.floor(q / step + 1e-9) * step
    return round(r, 10) if r >= min_qty - 1e-12 else 0.0


def cost_of(levels: list[tuple[float, float]], qty: float) -> tuple[float, float]:
    """(total cost, worst price) of buying qty through levels; inf if the book is too thin."""
    left, total, worst = qty, 0.0, 0.0
    for price, size in levels:
        take = min(left, size)
        total += take * price
        worst = price
        left -= take
        if left <= 1e-12:
            return total, worst
    return math.inf, worst


def branches(n: float, cost_bet: float, fee_bet: float, q: float, cost_opt: float, fee_opt: float,
             cov: float, sell_fee: float, haircut: float,
             exit_value: float | None = None) -> tuple[float, float]:
    """(A not touched, B touched) P&L in USD. exit_value: what one option sells for at the touch
    (default: intrinsic value `cov` minus the haircut)."""
    capital = cost_bet + fee_bet + cost_opt + fee_opt
    a = n - capital
    b = q * (exit_value if exit_value is not None else cov * (1.0 - haircut)) - sell_fee - capital
    return a, b


def option_sell_fee(venue_rate: float, venue_cap: float, intrinsic: float, index: float, qty: float) -> float:
    return option_fee(intrinsic, index, qty, venue_rate, venue_cap)
