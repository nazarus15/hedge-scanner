"""Plain data models shared across collectors, strategy and storage."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class Venue(StrEnum):
    POLYMARKET = "polymarket"
    POLYMARKET_US = "polymarket_us"
    KALSHI = "kalshi"
    BOOKMAKER = "bookmaker"


@dataclass
class Quote:
    """Best bid/ask for the YES side of a binary market, as probabilities."""

    bid: float | None
    ask: float | None
    last: float | None = None
    liquidity_usd: float | None = None

    @property
    def mid(self) -> float | None:
        if self.bid is not None and self.ask is not None:
            return (self.bid + self.ask) / 2
        return self.last


@dataclass
class OutrightMarket:
    """'Will <participant> win <tournament>?'"""

    venue: Venue
    tournament: str
    participant: str
    quote: Quote
    market_id: str
    url: str | None = None
    closes_at: datetime | None = None
    token_yes: str | None = None      # Polymarket CLOB token ids (for /book, /prices-history)
    token_no: str | None = None
    taker_fee_rate: float = 0.0       # Polymarket sports: 0.05 taker-only (makers pay 0)


@dataclass
class MatchMarket:
    """Moneyline of one match. `participant` is the side the YES contract refers to."""

    venue: Venue
    event_id: str
    market_id: str
    participant: str
    opponent: str | None
    quote: Quote
    starts_at: datetime | None = None
    title: str | None = None


@dataclass
class Signal:
    tournament: str
    participant: str
    matches_left: int
    yes_pm_bid: float
    p_title: float | None
    p_source: str
    overvaluation: float | None
    required: float
    roi_if_wins: float | None
    ev: float | None
    verdict: str
    notes: list[str] = field(default_factory=list)
    max_budget: float | None = None   # NO shares fillable within 1¢ slippage
    days_locked: float | None = None
    ev_per_day: float | None = None
    url: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
