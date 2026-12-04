"""Independent title probability p for one participant (p-estimation hierarchy #1/#2).

p = prod over remaining rounds of P(win round r | reached it). Rounds are independent
because the opposing block of round r never overlaps the participant's own path:
  P(win r) = sum_y P(y wins opposing block) * P(participant beats y).

* The participant's next match uses the devigged Kalshi match price when it is listed:
  P = mid_a / (mid_a + mid_b). Any other already-scheduled match (both sides known)
  with prices is treated the same way inside the opposing blocks.
* Everything else uses the Bradley-Terry model (`strengths`).

Never feed Polymarket prices of the market being evaluated into this function.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from .bracket import Bracket
from .ratings import Pairwise, bt_pairwise, winner_distribution

SOURCE_MATCHES = "matches+model"
SOURCE_MODEL = "bt_model"


@dataclass
class PEstimate:
    p: float
    source: str                      # "matches+model" | "bt_model"
    path_probs: list[float] = field(default_factory=list)   # P(win match k | reached), in order


def match_prob_from_mids(mid_a: float, mid_b: float | None) -> float:
    """Devigged probability that a beats b from the two YES mids of a match.

    If only a's side is quoted, mid_a is used as is.
    """
    if mid_b is None:
        return mid_a
    total = mid_a + mid_b
    if total <= 0:
        raise ValueError("match mids must be positive")
    return mid_a / total


def _scheduled_pairs(bracket: Bracket, prices: Mapping[str, float]) -> dict[tuple[str, str], float]:
    """Pairs whose next match is fixed (single possible opponent) and priced."""
    out: dict[tuple[str, str], float] = {}
    for a, mid_a in prices.items():
        if a not in bracket.alive:
            continue
        opp = bracket.next_opponents(a)
        if len(opp) != 1:
            continue
        b = opp[0]
        p = match_prob_from_mids(mid_a, prices.get(b))
        out[(a, b)] = p
        if b not in prices:
            out[(b, a)] = 1.0 - p
    return out


def _with_overrides(base: Pairwise, overrides: Mapping[tuple[str, str], float]) -> Pairwise:
    def pw(a: str, b: str) -> float:
        if (a, b) in overrides:
            return overrides[(a, b)]
        return base(a, b)

    return pw


def estimate_p(
    bracket: Bracket,
    participant: str,
    *,
    strengths: Mapping[str, float],
    scheduled_match_prices: Mapping[str, float] | None = None,
) -> PEstimate:
    """Title probability of `participant` from match prices (next match) + BT model.

    scheduled_match_prices: {participant name: Kalshi YES mid of its next match}.
    """
    overrides = _scheduled_pairs(bracket, scheduled_match_prices or {})
    pw = _with_overrides(bt_pairwise(strengths), overrides)
    path = bracket.path_rounds(participant)
    if participant in bracket.eliminated:
        return PEstimate(0.0, SOURCE_MODEL, [])
    source = SOURCE_MODEL
    if path:
        nxt = bracket.possible_opponents(participant, path[0])
        if len(nxt) == 1 and (participant, nxt[0]) in overrides:
            source = SOURCE_MATCHES
    path_probs = []
    p = 1.0
    for r in path:
        dist = winner_distribution(bracket, bracket.opponent_block(participant, r), pw)
        q = sum(py * pw(participant, y) for y, py in dist.items())
        path_probs.append(q)
        p *= q
    return PEstimate(p, source, path_probs)
