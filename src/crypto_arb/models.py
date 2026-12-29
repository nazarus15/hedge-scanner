"""Normalized data model shared by collectors, the pricing engine, storage and the executor layer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

# Contract kinds (what pays YES)
TOUCH_DOWN = "touch_down"   # any price <= level during the window
TOUCH_UP = "touch_up"       # any price >= level during the window

# Price sources used for settlement (they differ: see spec §3.6)
SRC_BINANCE_1M = "binance_usdt_1m"      # Polymarket: Binance {COIN}/USDT 1-minute candle high/low
SRC_CF_TRIMMED = "cf_rti_trimmed"       # Kalshi one-touch: per-minute trimmed mean of CF Benchmarks RTI


@dataclass
class Level:
    """One order book level: price per unit and size in units (contracts or base coin)."""

    price: float
    size: float


@dataclass
class Contract:
    """A binary one-touch contract on a prediction market, normalized."""

    venue: str                 # polymarket | kalshi
    coin: str                  # BTC, ETH, ...
    kind: str                  # TOUCH_DOWN | TOUCH_UP
    level: float               # barrier H in USD
    window_start: datetime     # touches before this moment do not count (market creation / open_time)
    window_end: datetime       # deadline T (UTC)
    source: str                # SRC_*
    market_id: str             # PM condition id / Kalshi ticker
    title: str
    url: str
    yes_bid: float | None
    yes_ask: float | None
    no_token: str | None = None        # Polymarket CLOB token of NO
    family: str = ""                   # daily | weekly | monthly | yearly
    fee_rate: float = 0.0              # venue fee parameters (fees.py)
    fee_exponent: float = 1.0
    liquidity: float | None = None
    volume_24h_usd: float | None = None   # traded in the last 24 h, USD (Kalshi: contracts x mid price)
    tick: float = 0.01                 # price step of a limit order ($ per contract)
    rules: str = ""                    # the venue's resolution text (kept out of stored opportunities)
    # "which first" markets (family "first"): one synthetic NO = `mult` shares of the outcome `outcome`
    mult: float = 1.0
    outcome: str = ""

    # "L before H" market: its YES is not "touch L" (H first ends it), only its NO is a one-touch leg
    no_only: bool = False

    @property
    def yes_is_touch(self) -> bool:
        """The YES of this contract can be bought as "the level is touched"."""
        return self.mult == 1.0 and not self.no_only

    @property
    def no_ask(self) -> float | None:
        return None if self.yes_bid is None else round(1.0 - self.yes_bid, 6)

    @property
    def no_bid(self) -> float | None:
        return None if self.yes_ask is None else round(1.0 - self.yes_ask, 6)

    @property
    def key(self) -> str:
        return f"{self.venue}:{self.market_id}"


@dataclass
class OptionQuote:
    """A listed vanilla option, prices converted to USD per 1 unit of the underlying coin."""

    venue: str                 # deribit | okx | bybit | binance
    coin: str
    instrument: str
    opt_type: str              # "put" | "call"
    strike: float
    expiry: datetime           # UTC
    bid: float | None          # USD per 1 coin
    ask: float | None
    bid_size: float | None     # coin units
    ask_size: float | None
    mark_iv: float | None      # decimal, e.g. 0.55
    index: float               # USD price of the coin used for conversions
    min_qty: float             # minimal order in coin units
    qty_step: float            # order step in coin units
    settlement: str            # "linear" (USD/USDC/USDT) | "inverse" (paid in the coin)
    fee_rate: float            # taker fee per coin unit as a fraction of the index
    fee_cap: float             # fee cap as a fraction of the option price
    contract_unit: float = 1.0 # coin units per size unit of the venue's order book (OKX BTC: 0.01)
    tick: float = 0.0          # limit price step in USD per coin (0 = unknown: join the bid)
    maker_fee_rate: float | None = None   # maker fee as a fraction of the index (None: same as taker)

    @property
    def key(self) -> str:
        return f"{self.venue}:{self.instrument}"


@dataclass
class Leg:
    """One order of a trade plan. This is what a future executor would send to a venue."""

    venue: str
    instrument: str
    side: str                  # buy | sell
    outcome: str               # "NO" / "YES" for prediction markets, "put"/"call" for options
    qty: float                 # contracts (prediction) or coin units (option)
    limit_price: float         # worst price walked in the book (prediction: $/contract, option: venue units)
    est_cost_usd: float
    est_fee_usd: float


@dataclass
class ExitRule:
    trigger: str               # on_touch | before_expiry | on_resolution | take_profit
    action: str
    detail: str = ""


@dataclass
class Opportunity:
    """A priced reverse hedge (NO one-touch + vanilla option) or a cross-venue prediction pair."""

    strategy: str              # reverse_hedge | cross_venue
    coin: str
    contract: Contract
    option: OptionQuote | None
    n_contracts: float
    option_qty: float
    cost_bet: float
    fee_bet: float
    cost_option: float
    fee_option: float
    profit_not_touched: float  # branch A (option expires worthless)
    profit_touched: float      # branch B (option sold at intrinsic at the touch, haircut)
    days: float
    spot: float
    recovery_level: float | None = None   # H*: price the market may bounce to before selling the option
    recovery_buffer: float | None = None  # (H* - H) / H for down barriers (sign-adjusted for up)
    uncovered_days: float = 0.0
    uncovered_prob: float = 0.0
    uncovered_loss: float = 0.0           # expected loss from the uncovered window
    bet_vol: float | None = None          # volatility implied by the YES price (touch formula)
    option_iv: float | None = None
    legs: list[Leg] = field(default_factory=list)
    exits: list[ExitRule] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    other_contract: Contract | None = None  # cross_venue: the second prediction market
    # Order books at scan time, [[price, size], ...] best first (shown on the page; not used in math).
    # reverse_hedge: book_bet = NO asks, book_bet_bids = NO bids, book_opt = option asks ($/coin, coins)
    # cross_venue:   book_bet = YES asks of `contract`, book_opt = NO asks of `other_contract`
    book_bet: list = field(default_factory=list)
    book_bet_bids: list = field(default_factory=list)
    book_opt: list = field(default_factory=list)
    # Every profitable step of the book walk (before lot rounding), for the page:
    # [NO price, option price $/coin, NO contracts, edge $/contract, cumulative contracts, cumulative profit]
    ladder: list = field(default_factory=list)
    alternatives: list = field(default_factory=list)   # other profitable options for the same contract
    combined: dict | None = None    # all profitable levels of all candidate options together (see walk_pool)
    execution: str = "taker"        # maker: both legs as resting limit orders; taker: walk the asks
    taker_ref: dict | None = None   # maker mode: the same trade done at market, for comparison
    leg_exec: dict | None = None    # maker mode: {"bet": "limit"|"market", "opt": ...} chosen per leg
    fill: str = ""                  # chance the limit fills in a day (fill.py): high | mid | low; "" = none
    short_option: OptionQuote | None = None   # digital_spread: the sold leg of the vertical spread
    reject: str = ""               # why it failed the filters (rejected list only)
    since: str | None = None        # ISO time of the first scan in the current unbroken run of scans
    # mirror_hedge (mirror.py): premium received for the sold option, its worst buyback $/coin, margin est.
    premium: float = 0.0
    buyback: float = 0.0
    margin: float = 0.0

    @property
    def capital(self) -> float:
        return self.cost_bet + self.fee_bet + self.cost_option + self.fee_option

    @property
    def min_profit(self) -> float:
        return min(self.profit_not_touched, self.profit_touched) - self.uncovered_loss

    @property
    def apr(self) -> float:
        if self.capital <= 0 or self.days <= 0:
            return 0.0
        return self.min_profit / self.capital * 365.0 / self.days

    @property
    def key(self) -> str:
        second = self.option.key if self.option else (self.other_contract.key if self.other_contract else "")
        if self.short_option:
            second += "/" + self.short_option.key
        return f"{self.strategy}|{self.contract.key}|{second}"

    @property
    def anchor(self) -> str:
        """Stable short id of the deal for page links (#d-xxxxxxxx)."""
        import hashlib

        return "d-" + hashlib.sha1(self.key.encode()).hexdigest()[:8]

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("contract", "other_contract"):      # rules text lives in the `rules` table, not per run
            if d.get(k):
                d[k].pop("rules", None)
        d.update(capital=self.capital, min_profit=self.min_profit, apr=self.apr, key=self.key,
                 anchor=self.anchor)
        return d


def _dt(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.fromisoformat(x)


def contract_from_dict(d: dict) -> Contract:
    d = dict(d)
    d["window_start"], d["window_end"] = _dt(d["window_start"]), _dt(d["window_end"])
    return Contract(**{k: v for k, v in d.items() if k in Contract.__dataclass_fields__})


def option_from_dict(d: dict) -> OptionQuote:
    d = dict(d)
    d["expiry"] = _dt(d["expiry"])
    return OptionQuote(**{k: v for k, v in d.items() if k in OptionQuote.__dataclass_fields__})


def safe_url(url: object) -> str:
    """A link from outside data goes into an href only if it is http(s): no javascript: or data: URLs."""
    u = str(url or "").strip()
    return u if u.lower().startswith(("https://", "http://")) else ""


def _end(c) -> datetime | None:
    v = c.get("window_end") if isinstance(c, dict) else getattr(c, "window_end", None)
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return None
    return v if isinstance(v, datetime) else None


def safe_cross(yes, no=None) -> bool:
    """A cross pair (YES on `yes`, NO on `no`; Contract objects or dicts) is safe only as YES Polymarket +
    NO Kalshi (a Binance-only wick pays both legs, see cross.py) AND with the YES window ending no earlier
    than the NO window: a touch after YES has closed but before NO closes loses both legs."""
    venue = yes.get("venue") if isinstance(yes, dict) else getattr(yes, "venue", "")
    if venue != "polymarket":
        return False
    ye, ne = _end(yes), _end(no) if no is not None else None
    return ye is None or ne is None or (ne - ye).total_seconds() <= 60.0


def option_url(venue: str, instrument: str, coin: str) -> str:
    """Web page of an option (or its chain, where the venue has no page per instrument)."""
    base = instrument.split("-", maxsplit=1)[0]
    if venue == "deribit":
        cur = "USDC" if base.endswith("_USDC") else coin.upper()
        return f"https://www.deribit.com/options/{cur}/{instrument}"
    if venue == "okx":
        return f"https://www.okx.com/trade-option/{'-'.join(instrument.split('-')[:2]).lower()}"
    if venue == "bybit":
        quote = "usdt" if instrument.endswith("-USDT") else "usdc"
        return f"https://www.bybit.com/trade/option/{quote}/{coin.upper()}"
    if venue == "binance":
        return f"https://www.binance.com/en/eoptions/{coin.upper()}USDT"
    return ""
