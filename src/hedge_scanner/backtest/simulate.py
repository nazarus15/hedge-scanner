"""Entry simulation without look-ahead + realized P&L (ROADMAP 3.2, 3.3).

Decision walk: for every tournament and every grid timestamp t_i, the decision function sees a
*view* truncated to indices <= i (``view_at``), i.e. only as-of values that were observable at t_i.
p = Kalshi outright mid / sum of mids of the whole Kalshi field (devig) at t_i.
Selection = strategy.evaluate (knockout, p >= MIN_P, 1 <= n <= MAX_MATCHES) + ROI_win > threshold
+ n <= max_n. The first signal per (tournament, participant) opens one position of budget B.

Realized P&L (pricing.plan_position math, closed form):
  participant eliminated  -> 0  (NO pays B; the PM fee only shrinks the match bank)
  participant won title   -> B * ((1 - q*(1+fee)) / prod(ask_i + 0.07*ask_i*(1-ask_i)) - 1),
                             q = 1 - YES, ask_i = real Kalshi YES ask of each remaining match before start.
Missing match quotes: their combined fair price = p_entry / prod(mid of the known remaining matches)
(p_title ~ product of the fair prices of all remaining matches), cost = fair * (1+v)^k; flagged.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import product
from math import prod

from ..pricing import KALSHI_FEE_K, bet_cost, price_with_fee
from ..strategy import DEFAULT_V, GREEN_ROI, MAX_MATCHES, Candidate, evaluate
from .history import DAY, HOUR

ELIMINATED_P = 0.01


@dataclass(frozen=True)
class Params:
    threshold: float = GREEN_ROI
    v: float = DEFAULT_V
    max_n: int = MAX_MATCHES
    budget: float = 1000.0
    pm_fee: float = 0.0          # PM taker fee on the NO stake; 0 = limit orders
    k: float = KALSHI_FEE_K
    field_key: str = "field_sum"  # devig denominator; "field_sum_all_mids" counts one-sided long shots too
    pm_half_spread: float = 0.005  # PM history is last/mid price: YES_bid ~ history - half spread
    blackout_before: int = 6 * HOUR  # no entries from 6h before ...
    blackout_after: int = 8 * HOUR   # ... to 8h after a scheduled match of the round
    execution: str = "taker"         # maker: match bets filled at the recorded bid + maker fee (optimistic)


@dataclass
class Trade:
    tournament: str
    participant: str
    entry_ts: int
    yes: float
    p: float
    n: int
    roi_pred: float
    won: bool = False
    pnl: float = 0.0
    exit_ts: int = 0
    match_asks: list[float] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    path_mid: float | None = None   # winners: product of the realized matches' mids (vs p at entry)

    @property
    def ev_pred(self) -> float:
        return self.p * self.roi_pred


# ------------------------------------------------------------------ no-look-ahead view

def view_at(ds: dict, i: int, field_key: str = "field_sum") -> dict:
    """Everything observable at ds['ts'][i]: series truncated to <= i, matches started by then."""
    t = ds["ts"][i]
    return {
        "t": t,
        "format": ds.get("format", "knockout"),
        "expected_matches": ds["expected_matches"],
        "field_sum": (ds.get(field_key) or ds["field_sum"])[: i + 1],
        "participants": {name: {"pm_yes": p["pm_yes"][: i + 1], "k_mid": p["k_mid"][: i + 1]}
                         for name, p in ds["participants"].items()},
        # the schedule (start times) is public in advance; results are not exposed here
        "match_starts": [m["start_ts"] for m in ds["winner_matches"]],
        "opening_round": ds.get("opening_round") or {"names": [], "until": None},
    }


def matches_left(view: dict, name: str | None = None) -> int:
    """n = matches the (still alive) participant must win; approximated by the winner's schedule
    (+1 before the opening round for teams without a bye, e.g. CFP seeds 5-12)."""
    started = sum(1 for s in view["match_starts"] if s <= view["t"])
    n = view["expected_matches"] - started
    op = view["opening_round"]
    if name in op["names"] and op["until"] and view["t"] < op["until"]:
        n += 1
    return n


def decide(view: dict, name: str, params: Params) -> tuple[float, float, int, float] | None:
    """(yes, p, n, roi_pred) if `name` passes the rules at view['t'], else None."""
    t = view["t"]
    if any(st - params.blackout_before <= t < st + params.blackout_after for st in view["match_starts"]):
        return None   # around a scheduled match the two venues' hourly as-of prices can be in-play / stale
    s = view["field_sum"][-1]
    pp = view["participants"][name]
    yes, mid = pp["pm_yes"][-1], pp["k_mid"][-1]
    if yes is not None:
        yes -= params.pm_half_spread      # history is last/mid; selling YES / buying NO hits the bid
    if not s or yes is None or mid is None or not 0.0 < yes < 1.0:
        return None
    p = mid / s
    if not 0.0 < p < 1.0:
        return None
    n = matches_left(view, name)
    if n < 1 or n > params.max_n:
        return None
    sig = evaluate(Candidate("", name, view["format"], n, yes, p_kalshi=p), v=params.v)
    if sig.notes or sig.roi_if_wins is None or sig.roi_if_wins <= params.threshold:
        return None
    return yes, p, n, sig.roi_if_wins


def signals(ds: dict, params: Params) -> list[Trade]:
    """First signal per participant, walking the grid forward with truncated views."""
    out: dict[str, Trade] = {}
    for i in range(len(ds["ts"])):
        view = view_at(ds, i, params.field_key)
        for name in ds["participants"]:
            if name in out:
                continue
            d = decide(view, name, params)
            if d:
                yes, p, n, roi = d
                out[name] = Trade(ds["key"], name, view["t"], yes, p, n, roi)
    return sorted(out.values(), key=lambda tr: (tr.entry_ts, tr.participant))


# ------------------------------------------------------------------ outcomes

def win_pnl(yes: float, costs: list[float], budget: float, pm_fee: float = 0.0) -> float:
    """P&L of the winning branch: costs = price+fee of each remaining match (rolled bank)."""
    q = 1.0 - yes
    first_bet = budget - budget * q * (1.0 + pm_fee)
    return first_bet / prod(costs) - budget


def settle(tr: Trade, ds: dict, params: Params) -> Trade:
    winner = ds["winner"]["kalshi"]
    final_ts = ds["ts"][-1]   # window end (~ a day after the final)
    if tr.participant != winner:
        tr.won, tr.pnl = False, 0.0
        tr.exit_ts = _elimination_ts(ds, tr.participant, tr.entry_ts) or final_ts
        return tr
    tr.won = True
    tr.exit_ts = final_ts
    rem = [m for m in ds["winner_matches"] if m["start_ts"] > tr.entry_ts]
    known = [m for m in rem if m.get("ask") is not None]
    costs = [price_with_fee(m["ask"], params.k) if params.execution == "taker"
             else bet_cost(m.get("bid"), m["ask"], "maker") for m in known]
    tr.match_asks = [m["ask"] for m in known]
    k_missing = tr.n - len(known)
    mids = [((m["bid"] or m["ask"]) + m["ask"]) / 2.0 for m in known]
    tr.path_mid = prod(mids) if k_missing == 0 else None
    if k_missing > 0:
        fair = min(tr.p / prod(mids), 0.999) if mids else tr.p
        costs.append(fair * (1.0 + params.v) ** k_missing)
        tr.flags.append(f"fallback overhead for {k_missing} match(es)")
    elif k_missing < 0:
        tr.flags.append(f"{-k_missing} more winner matches than n")
    tr.pnl = win_pnl(tr.yes, costs, params.budget, params.pm_fee)
    return tr


def _elimination_ts(ds: dict, name: str, after: int) -> int | None:
    p = ds["participants"][name]
    for t, mid, s in zip(ds["ts"], p["k_mid"], ds["field_sum"], strict=True):
        if t > after and mid is not None and s and mid / s < ELIMINATED_P:
            return t
    return None


def run(datasets: list[dict], params: Params = Params()) -> list[Trade]:
    trades = []
    for ds in datasets:
        if not ds.get("winner", {}).get("kalshi"):
            continue
        trades += [settle(tr, ds, params) for tr in signals(ds, params)]
    return trades


# ------------------------------------------------------------------ report

def max_drawdown(pnls_in_order: list[float]) -> float:
    peak = cum = dd = 0.0
    for x in pnls_in_order:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def summary(trades: list[Trade], params: Params = Params()) -> dict:
    n = len(trades)
    wins = [t for t in trades if t.won]
    ordered = sorted(trades, key=lambda t: t.exit_ts)
    cap_days = sum(params.budget * max(t.exit_ts - t.entry_ts, 0) / DAY for t in trades)
    total = sum(t.pnl for t in trades)
    return {
        "signals": n,
        "hits": len(wins),
        "hit_rate": len(wins) / n if n else None,
        "expected_hits": sum(t.p for t in trades),
        "mean_roi": total / (n * params.budget) if n else None,
        "mean_ev_pred": sum(t.ev_pred for t in trades) / n if n else None,
        "winners_roi_real": [t.pnl / params.budget for t in wins],
        "winners_roi_pred": [t.roi_pred for t in wins],
        "total_pnl": total,
        "max_drawdown": max_drawdown([t.pnl for t in ordered]),
        "capital_days": cap_days,
        "pnl_per_1000_capital_days": 1000.0 * total / cap_days if cap_days else None,
        "flagged": sum(1 for t in trades if t.flags),
    }


THRESHOLDS = (0.0, 0.025, 0.05, 0.075, 0.10)
VS = (0.015, 0.026, 0.04)
MAX_NS = (3, 4, 5, 7)


def sensitivity_grid(datasets: list[dict], thresholds=THRESHOLDS, vs=VS, max_ns=MAX_NS,
                     base: Params = Params()) -> list[dict]:
    rows = []
    for th, v, mn in product(thresholds, vs, max_ns):
        prm = replace(base, threshold=th, v=v, max_n=mn)
        s = summary(run(datasets, prm), prm)
        rows.append({"threshold": th, "v": v, "max_n": mn, **{k: s[k] for k in
                     ("signals", "hits", "expected_hits", "mean_roi", "total_pnl", "max_drawdown")}})
    return rows
