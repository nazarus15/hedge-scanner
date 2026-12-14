"""Trading fees of every venue, in USD. Constants marked UNVERIFIED come from public fee pages, not from a
real fill; check them on the first real trade and update the tests (see spec §2)."""

from __future__ import annotations

import math

KALSHI_MAKER_K = 0.0175    # maker (resting limit) fee on Kalshi markets that charge one: conservative here
KALSHI_K = 0.07            # taker fee per contract = ceil(0.07 * C * P * (1 - P)), rounded up to the cent

# Options: taker fee = rate * index per coin unit, capped at cap * option price
OPTION_FEES = {
    "deribit": (0.0003, 0.125),   # from get_instruments taker_commission; cap per Deribit fee page
    "okx": (0.0003, 0.125),       # UNVERIFIED
    "bybit": (0.0003, 0.07),      # UNVERIFIED
    "binance": (0.0003, 0.10),    # UNVERIFIED
}


def kalshi_fee(contracts: float, price: float, k: float = KALSHI_K) -> float:
    """Kalshi taker fee of one order: ceil(k * C * P * (1 - P)) to the cent."""
    if contracts <= 0:
        return 0.0
    return math.ceil(k * contracts * price * (1.0 - price) * 100.0 - 1e-9) / 100.0


def polymarket_fee(shares: float, price: float, rate: float, exponent: float = 1.0) -> float:
    """Polymarket taker fee for markets with a `feeSchedule` (crypto price markets: rate 0.01, exponent 1).

    Conservative form shares * rate * (p * (1 - p)) ** exponent — an upper bound of the documented
    shares * p * rate * (p * (1 - p)) ** exponent. UNVERIFIED on a real fill. Makers pay nothing.
    """
    if shares <= 0 or rate <= 0:
        return 0.0
    return shares * rate * (price * (1.0 - price)) ** exponent


def bet_fee_maker(venue: str, contracts: float, price: float) -> float:
    """Fee of a resting limit order that gets filled: Kalshi maker fee, Polymarket nothing (takerOnly)."""
    if venue == "kalshi":
        return kalshi_fee(contracts, price, KALSHI_MAKER_K)
    if venue == "polymarket":
        return 0.0
    raise ValueError(f"unknown prediction venue {venue!r}")


def bet_fee(venue: str, contracts: float, price: float, rate: float = 0.0, exponent: float = 1.0) -> float:
    if venue == "kalshi":
        return kalshi_fee(contracts, price)
    if venue == "polymarket":
        return polymarket_fee(contracts, price, rate, exponent)
    raise ValueError(f"unknown prediction venue {venue!r}")


def option_fee(price_usd: float, index_usd: float, qty: float, rate: float, cap: float) -> float:
    """Taker fee of buying/selling `qty` coin units of an option priced `price_usd` per unit."""
    if qty <= 0:
        return 0.0
    return qty * min(rate * index_usd, cap * price_usd)
