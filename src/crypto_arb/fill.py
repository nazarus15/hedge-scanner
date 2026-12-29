"""How likely a resting bet limit is to fill within 24 h: high / mid / low.

Calibrated 29.12.2026 on 21 days of hourly Kalshi quotes (99 crypto markets, 67 usable, 9,636 samples of a
limit one tick above the bid in books up to 3 cents wide; "filled" = the other side came to the limit price):
    high ~80 % of samples, 71 % averaged by market      mid ~62 % / 52 %      low ~32 % / 37 %
The order of the levels held in both halves of a split by market. It is an estimate, not a promise: no queue
and no order size in it, and Polymarket (no quote history available) uses the same rule unverified."""

from __future__ import annotations

HIGH, MID, LOW = "high", "mid", "low"
UA = {HIGH: "високий", MID: "середній", LOW: "низький"}
PCT = {HIGH: "≈ 70–80 %", MID: "≈ 50–60 %", LOW: "≈ 35 %"}      # filled within a day in the calibration
FAR, WIDE, NEAR, CLOSE = 0.60, 0.30, 0.15, 0.06            # gap to the ask / the cheaper side's price


def rel_gap(price: float, ask: float) -> float:
    """Distance from the limit to the seller, as a share of the cheaper side's price: 2 cents are little at
    0.50 and a doubling at 0.02 (a NO at 0.98 is the same market as a YES at 0.02)."""
    side = min(price, 1.0 - price)
    return (ask - price) / side if side > 0 else float("inf")


def level(price: float, ask: float | None, contracts_24h: float) -> str:
    if ask is None:
        return LOW
    r = round(rel_gap(price, ask), 9)
    if contracts_24h < 1 or r >= FAR or (r >= WIDE and contracts_24h < 1000):
        return LOW
    if r < CLOSE or (r < NEAR and contracts_24h >= 100):
        return HIGH
    return MID


def of_limit(c, price: float, ask: float | None) -> str:
    """Level for a limit at `price` on contract `c` (its YES or NO side, whose best ask is `ask`)."""
    vol = c.volume_24h_usd or 0.0
    if c.venue == "kalshi" and c.yes_bid and c.yes_ask:      # stored as contracts x mid price
        vol /= (c.yes_bid + c.yes_ask) / 2.0
    return level(price, ask, vol)                            # Polymarket: USD, at least that many shares
