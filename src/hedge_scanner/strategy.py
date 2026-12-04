"""Selection rules + verdict. Mirrors the 'Сканер' sheet so numbers match 1:1.

Verdict thresholds (same as sheet column C):
  no independent p           -> "⏳ Потрібна незалежна p"
  ROI_win > 5%               -> "🟢 Кандидат"
  0 < ROI_win <= 5%          -> "🟡 На межі"
  ROI_win <= 0               -> "🔴 Ні"
This is a screening tool, not a trading signal: final decision and execution are manual.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Signal
from .pricing import expected_value, required_overvaluation, roi_if_favourite_wins

DEFAULT_V = 0.026          # avg cost per match (fee + half spread), sheet cell B1
DEFAULT_V_MAKER = 0.005    # maker fee 0.0175·(1−P) at P≈0.7, no spread crossed
MIN_P = 0.15               # ignore long shots
MAX_MATCHES = 7
GREEN_ROI = 0.05
GREEN_ROI_MAKER = 0.10   # maker: cheaper v unlocks thin-edge signals that lost in the backtest
KNOCKOUT_FORMATS = {"knockout", "playoff", "bracket"}
GROUP_FORMATS = {"groups", "group", "round_robin", "round-robin", "swiss", "league"}


def default_v(execution: str = "taker") -> float:
    return DEFAULT_V_MAKER if execution == "maker" else DEFAULT_V


def green_roi(execution: str = "taker") -> float:
    return GREEN_ROI_MAKER if execution == "maker" else GREEN_ROI


@dataclass
class Candidate:
    tournament: str
    participant: str
    format: str
    matches_left: int
    yes_pm_bid: float
    p_kalshi: float | None = None    # Kalshi outright, de-vigged
    p_manual: float | None = None    # product of match prices / model, entered by hand
    same_settlement_rules: bool = True
    p_model: float | None = None     # model/ estimate (matches+model or bt_model)
    p_model_source: str = "bt_model"
    overheads: list[float] | None = None  # per-match v_i; None -> DEFAULT_V for every match


def pick_p(c: Candidate) -> tuple[float | None, str]:
    if c.p_manual is not None:
        return c.p_manual, "manual/matches"
    if c.p_model is not None:
        return c.p_model, c.p_model_source
    if c.p_kalshi is not None:
        return c.p_kalshi, "kalshi_outright"
    return None, "none"


def rejection_reasons(c: Candidate, p: float | None) -> list[str]:
    r = []
    fmt = c.format.lower()
    if fmt in GROUP_FORMATS:
        r.append(f"format '{c.format}': груповий етап — фаворит може програти матч і все одно виграти "
                 "титул, тоді перекат втрачено, а NO програє (−весь бюджет)")
    elif fmt not in KNOCKOUT_FORMATS:
        r.append(f"format '{c.format}' is not knockout")
    if c.matches_left > MAX_MATCHES:
        r.append(f"n={c.matches_left} > {MAX_MATCHES}")
    if c.matches_left < 1:
        r.append("no matches left")
    if not 0.0 < c.yes_pm_bid < 1.0:
        r.append(f"YES bid {c.yes_pm_bid} out of range")
    if p is not None and p < MIN_P:
        r.append(f"p={p:.1%} < {MIN_P:.0%}")
    if not c.same_settlement_rules:
        r.append("settlement rules differ between venues")
    return r


def evaluate(c: Candidate, v: float = DEFAULT_V, green: float = GREEN_ROI) -> Signal:
    p, src = pick_p(c)
    overheads = c.overheads if c.overheads and len(c.overheads) == c.matches_left else [v] * c.matches_left
    required = required_overvaluation(overheads)
    notes = rejection_reasons(c, p)
    if p is not None and not 0.0 < p < 1.0:
        notes.append(f"p={p} out of (0, 1)")
        p = None
    if p is None:
        return Signal(c.tournament, c.participant, c.matches_left, c.yes_pm_bid, None, src,
                      None, required, None, None, "⏳ Потрібна незалежна p", notes)
    roi = roi_if_favourite_wins(c.yes_pm_bid, p, overheads)
    ev = expected_value(c.yes_pm_bid, p, overheads)
    if notes:
        verdict = "⛔ Не підходить"
    elif roi > green:
        verdict = "🟢 Кандидат"
    elif roi > 0:
        verdict = "🟡 На межі"
    else:
        verdict = "🔴 Ні"
    return Signal(c.tournament, c.participant, c.matches_left, c.yes_pm_bid, p, src,
                  c.yes_pm_bid / p, required, roi, ev, verdict, notes)
