"""Core math of the strategy: NO on the tournament winner + compounding match bets.

All prices are probabilities in [0, 1] (Polymarket/Kalshi cents / 100).
Pure functions, stdlib only, so they can be unit-tested without network.

Strategy recap
--------------
Budget B = number of NO shares (each pays $1 if the favourite does NOT win).
  stake_no   = B * q            (q = NO ask on Polymarket = 1 - YES bid)
  first_bet  = B - stake_no     (rolled through every match of the favourite)
Favourite loses anywhere -> NO pays B, match bank lost -> P&L = 0 (minus fees).
Favourite wins title      -> NO lost, bank = first_bet * prod(odds_i).

With fair match prices: ROI_win = YES_pm / (p * prod(1 + v_i)) - 1,
where p = true title probability and v_i = cost of match i (fee + half spread).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import prod

KALSHI_FEE_K = 0.07  # taker fee per contract = k * P * (1 - P)
KALSHI_MAKER_FEE_K = 0.0175  # maker fee (resting limit order) on markets that charge one; else 0
EXECUTIONS = ("taker", "maker")


def kalshi_fee(price: float, k: float = KALSHI_FEE_K) -> float:
    """Kalshi taker fee per $1 contract bought at `price` (no cent rounding)."""
    _check_price(price)
    return k * price * (1.0 - price)


def price_with_fee(price: float, k: float = KALSHI_FEE_K) -> float:
    """Effective cost of a $1-payout YES contract including the Kalshi fee."""
    return price + kalshi_fee(price, k)


def decimal_odds(price: float, k: float = KALSHI_FEE_K) -> float:
    """Decimal odds you actually get when buying YES at `price` (fee included)."""
    return 1.0 / price_with_fee(price, k)


def match_overhead(fair_p: float, half_spread: float = 0.005, k: float = KALSHI_FEE_K) -> float:
    """Relative cost v of one match bet vs fair price: (ask + fee) / fair - 1.

    ask = fair_p + half_spread. Depends strongly on price:
    ~0.9% at 0.95, ~2.8% at 0.70, ~4.5% at 0.50.
    """
    _check_price(fair_p)
    # cap the ask below 1 but never below the fair price (was min(.., 0.99): v < 0 for fair > 0.985)
    ask = max(fair_p, min(fair_p + half_spread, 0.999))
    return price_with_fee(ask, k) / fair_p - 1.0


def required_overvaluation(overheads: list[float]) -> float:
    """Break-even ratio YES_pm / p for given per-match overheads: prod(1 + v_i)."""
    return prod(1.0 + v for v in overheads)


def roi_if_favourite_wins(yes_pm: float, p_title: float, overheads: list[float]) -> float:
    """ROI of the whole budget in the branch where the favourite wins the title."""
    _check_price(yes_pm)
    _check_price(p_title)
    return yes_pm / (p_title * required_overvaluation(overheads)) - 1.0


def expected_value(yes_pm: float, p_title: float, overheads: list[float]) -> float:
    """EV of the budget: losing branch is 0, so EV = p * ROI_win."""
    return p_title * roi_if_favourite_wins(yes_pm, p_title, overheads)


@dataclass
class RoundResult:
    round_no: int
    price: float          # YES ask of the favourite on Kalshi
    price_with_fee: float
    odds: float
    stake: float
    bank_after_win: float


@dataclass
class PositionPlan:
    budget: float
    no_price: float
    stake_no: float
    first_bet: float
    rounds: list[RoundResult] = field(default_factory=list)

    @property
    def odds_product(self) -> float:
        return prod(r.odds for r in self.rounds)

    @property
    def breakeven_odds_product(self) -> float:
        return self.budget / self.first_bet

    @property
    def final_bank(self) -> float:
        return self.rounds[-1].bank_after_win if self.rounds else self.first_bet

    @property
    def pnl_if_wins(self) -> float:
        return self.final_bank - self.budget

    @property
    def roi_if_wins(self) -> float:
        return self.pnl_if_wins / self.budget

    @property
    def pnl_if_loses(self) -> float:
        return self.budget - self.budget  # NO pays `budget`, everything else is lost

    @property
    def p_win_all_by_prices(self) -> float:
        return prod(r.price for r in self.rounds)

    @property
    def overvaluation(self) -> float:
        """YES_pm / prod(price_with_fee). > 1 means the plan is profitable."""
        return (1.0 - self.no_price) / prod(r.price_with_fee for r in self.rounds)

    @property
    def ev_if_prices_fair(self) -> float:
        return self.p_win_all_by_prices * self.roi_if_wins

    def pnl_close_now(self, matches_won: int, no_bid_now: float) -> float:
        """Close everything after `matches_won` wins: keep current bank, sell NO at bid."""
        if matches_won < 0 or matches_won > len(self.rounds):
            raise ValueError("matches_won out of range")
        bank = self.first_bet if matches_won == 0 else self.rounds[matches_won - 1].bank_after_win
        return bank + self.budget * no_bid_now - self.budget


def plan_position(
    budget: float,
    no_price: float,
    match_prices: list[float],
    pm_entry_fee: float = 0.0,
    k: float = KALSHI_FEE_K,
) -> PositionPlan:
    """Build the full roll-over plan. Mirrors the 'Калькулятор' sheet."""
    if budget <= 0:
        raise ValueError("budget must be positive")
    _check_price(no_price)
    stake_no = budget * no_price * (1.0 + pm_entry_fee)
    first_bet = budget - stake_no
    if first_bet <= 0:
        raise ValueError("NO price too high: nothing left for match bets")
    plan = PositionPlan(budget=budget, no_price=no_price, stake_no=stake_no, first_bet=first_bet)
    stake = first_bet
    for i, price in enumerate(match_prices, start=1):
        pf = price_with_fee(price, k)
        odds = 1.0 / pf
        bank = stake * odds
        plan.rounds.append(RoundResult(i, price, pf, odds, stake, bank))
        stake = bank
    return plan


def devig(prices: dict[str, float]) -> dict[str, float]:
    """Normalize outright prices so they sum to 1 (removes overround)."""
    total = sum(prices.values())
    if total <= 0:
        raise ValueError("empty or zero prices")
    return {k: v / total for k, v in prices.items()}


def _check_price(x: float) -> None:
    if not 0.0 < x < 1.0:
        raise ValueError(f"price must be in (0, 1), got {x}")


# ---- per-match overhead from real quotes (ROADMAP 2.4) ---------------------

def match_overhead_from_quote(bid: float, ask: float, k: float = KALSHI_FEE_K) -> float:
    """Relative cost v of one match bet from a real Kalshi quote: (ask + fee(ask)) / mid - 1.

    mid = (bid + ask) / 2 is the fair-price proxy; replaces the constant DEFAULT_V.
    """
    _check_price(bid)
    _check_price(ask)
    if bid > ask:
        raise ValueError(f"bid {bid} > ask {ask}")
    mid = (bid + ask) / 2.0
    return price_with_fee(ask, k) / mid - 1.0


def path_overheads(
    fair_probs: list[float],
    quotes: list[tuple[float, float] | None],
    default_half_spread: float = 0.005,
    k: float = KALSHI_FEE_K,
) -> list[float]:
    """v_i for every remaining match: real (bid, ask) where listed, else model price.

    quotes[i] is the (bid, ask) of match i or None; it may be shorter than fair_probs
    (later matches are usually not listed yet) -> match_overhead(fair_probs[i]).
    """
    out = []
    for i, fair in enumerate(fair_probs):
        q = quotes[i] if i < len(quotes) else None
        if q is not None:
            out.append(match_overhead_from_quote(q[0], q[1], k))
        else:
            out.append(match_overhead(fair, default_half_spread, k))
    return out


# ---- execution mode: taker (cross the spread) or maker (limit order at the bid) -------------

def check_execution(execution: str) -> str:
    if execution not in EXECUTIONS:
        raise ValueError(f"execution must be one of {EXECUTIONS}, got {execution!r}")
    return execution


def bet_cost(bid: float | None, ask: float, execution: str = "taker") -> float:
    """Cost of a $1-payout YES contract on Kalshi.

    taker: ask + taker fee. maker: a resting limit order at the bid + maker fee (fill not guaranteed
    before the match; without a bid the order would sit at the ask -> taker cost).
    """
    if check_execution(execution) == "maker" and bid is not None and 0.0 < bid <= ask:
        return price_with_fee(bid, KALSHI_MAKER_FEE_K)
    return price_with_fee(ask)


def match_overhead_for(fair_p: float, execution: str = "taker", half_spread: float = 0.005) -> float:
    """Model overhead v of a match without a quote. maker: order at the fair price + maker fee
    (conservatively no half-spread gain: the bid is below fair, but the fill is uncertain)."""
    if check_execution(execution) == "maker":
        _check_price(fair_p)
        return kalshi_fee(fair_p, KALSHI_MAKER_FEE_K) / fair_p
    return match_overhead(fair_p, half_spread)


def quote_overhead(bid: float | None, ask: float, fair_p: float, execution: str = "taker") -> float:
    """v of a quoted match against its fair (devigged) price; maker v is floored at 0 (a fill below
    fair is a bonus, not something to plan with)."""
    v = bet_cost(bid, ask, execution) / fair_p - 1.0
    return max(v, 0.0) if execution == "maker" else v

