"""Outright arbitrage between Polymarket and Kalshi on the same tournament winner (pure functions).

Two legs that pay $1 in every outcome of "X wins the tournament":
  A: NO on Polymarket + YES on Kalshi     cost = (1 − PM YES bid) + Kalshi YES ask + fee
  B: YES on Polymarket + NO on Kalshi     cost = PM YES ask + (1 − Kalshi YES bid) + fee
profit per $1 = 1 − cost, roi = 1 / cost − 1. Polymarket is entered with a limit order (no fee);
a taker entry on PM sports adds ~5 % fee (pm_fee). The legs are only equivalent when both venues
settle the same way (withdrawals, voids, 50/50): check the rules before entering (rule 6).
Read-only screening: the tool never places orders.
"""

from __future__ import annotations

from dataclasses import dataclass

from .pricing import price_with_fee

MIN_ARB_ROI = 0.01   # below ~1 % fees on exit / rounding eat it


@dataclass
class Arb:
    participant: str
    leg: str            # "NO PM + YES Kalshi" | "YES PM + NO Kalshi"
    pm_price: float     # price paid on Polymarket for the leg's side
    k_price: float      # price paid on Kalshi for the leg's side (before fee)
    cost: float         # per $1 payout, Kalshi fee and pm_fee included
    roi: float


def outright_arbs(participant: str, pm_bid: float | None, pm_ask: float | None,
                  k_bid: float | None, k_ask: float | None, *, pm_fee: float = 0.0,
                  min_roi: float = MIN_ARB_ROI) -> list[Arb]:
    """Arbitrage legs with roi ≥ min_roi for one participant (prices are YES prices of each venue)."""
    out = []
    if pm_bid and k_ask and 0 < pm_bid < 1 and 0 < k_ask < 1:
        pm = 1.0 - pm_bid
        cost = pm * (1 + pm_fee) + price_with_fee(k_ask)
        out.append(Arb(participant, "NO PM + YES Kalshi", pm, k_ask, cost, 1.0 / cost - 1.0))
    if pm_ask and k_bid and 0 < pm_ask < 1 and 0 < k_bid < 1:
        k_no = 1.0 - k_bid
        cost = pm_ask * (1 + pm_fee) + price_with_fee(k_no)
        out.append(Arb(participant, "YES PM + NO Kalshi", pm_ask, k_no, cost, 1.0 / cost - 1.0))
    return [a for a in out if a.roi >= min_roi]


__all__ = ["MIN_ARB_ROI", "Arb", "outright_arbs"]
