"""Bradley-Terry ratings and title probabilities over a single-elimination bracket.

Model: P(i beats j) = s_i / (s_i + s_j), strengths s > 0 (fitted in log space, r = log s).

* `fit_from_matches`      - BT strengths from (devigged) match prices.
* `fit_to_title_targets`  - BT strengths whose bracket title probabilities reproduce
                            given targets (e.g. a devigged Kalshi outright market).
* `title_probabilities`   - exact title probabilities via DP over the bracket.
* `monte_carlo_title`     - simulation of the same, for validation (numpy if installed).

Inputs must never come from the Polymarket market the result is compared against.
Pure stdlib; numpy is imported lazily and only by `monte_carlo_title`.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable, Mapping

from .bracket import Bracket

Pairwise = Callable[[str, str], float]
"""pairwise(a, b) = probability that a beats b."""


def bt_pairwise(strengths: Mapping[str, float]) -> Pairwise:
    """Bradley-Terry win probability from positive strengths."""

    def pw(a: str, b: str) -> float:
        sa, sb = strengths[a], strengths[b]
        return sa / (sa + sb)

    return pw


def as_pairwise(model: Pairwise | Mapping[str, float]) -> Pairwise:
    """Accept either a pairwise function or a strengths mapping."""
    if isinstance(model, Mapping):
        return bt_pairwise(model)
    return model


# ---- exact title probabilities -------------------------------------------

def winner_distribution(bracket: Bracket, slots: range, pairwise: Pairwise) -> dict[str, float]:
    """P(each alive participant wins the block `slots`). {} if the block is empty."""
    if len(slots) == 1:
        alive = bracket.alive_in(slots)
        return {alive[0]: 1.0} if alive else {}
    half = len(slots) // 2
    left = winner_distribution(bracket, range(slots.start, slots.start + half), pairwise)
    right = winner_distribution(bracket, range(slots.start + half, slots.stop), pairwise)
    if not left or not right:
        return left or right
    out: dict[str, float] = {}
    for side, other in ((left, right), (right, left)):
        for a, pa in side.items():
            out[a] = pa * sum(pb * pairwise(a, b) for b, pb in other.items())
    return out


def title_probabilities(bracket: Bracket, pairwise: Pairwise | Mapping[str, float]) -> dict[str, float]:
    """Exact title probability of every alive participant (sums to 1)."""
    return winner_distribution(bracket, range(len(bracket.slots)), as_pairwise(pairwise))


# ---- Monte Carlo -----------------------------------------------------------

def monte_carlo_title(
    bracket: Bracket,
    pairwise: Pairwise | Mapping[str, float],
    sims: int = 100_000,
    seed: int = 0,
    use_numpy: bool | None = None,
) -> dict[str, float]:
    """Simulated title frequencies. use_numpy=None -> numpy if importable."""
    pw = as_pairwise(pairwise)
    names = bracket.alive
    if not names:
        return {}
    if use_numpy is not False:
        try:
            import numpy  # noqa: F401, PLC0415 - optional dependency, imported lazily
        except ImportError:
            if use_numpy:
                raise
        else:
            return _mc_numpy(bracket, names, pw, sims, seed)
    return _mc_python(bracket, names, pw, sims, seed)


def _leaf_ids(bracket: Bracket, names: list[str]) -> list[int]:
    idx = {n: i for i, n in enumerate(names)}
    return [idx.get(s, -1) if s is not None else -1 for s in bracket.slots]


def _mc_python(bracket: Bracket, names: list[str], pw: Pairwise, sims: int, seed: int) -> dict[str, float]:
    rng = random.Random(seed)
    leaves = _leaf_ids(bracket, names)
    m = [[pw(a, b) if a != b else 0.5 for b in names] for a in names]
    wins = [0] * len(names)
    for _ in range(sims):
        cur = leaves
        while len(cur) > 1:
            nxt = []
            for a, b in zip(cur[::2], cur[1::2], strict=True):
                if a < 0 or b < 0:
                    nxt.append(max(a, b))
                else:
                    nxt.append(a if rng.random() < m[a][b] else b)
            cur = nxt
        wins[cur[0]] += 1
    return {n: w / sims for n, w in zip(names, wins, strict=True)}


def _mc_numpy(bracket: Bracket, names: list[str], pw: Pairwise, sims: int, seed: int) -> dict[str, float]:
    import numpy as np  # noqa: PLC0415 - optional dependency, imported lazily

    rng = np.random.default_rng(seed)
    k = len(names)
    m = np.array([[pw(a, b) if a != b else 0.5 for b in names] for a in names])
    cur = np.tile(np.array(_leaf_ids(bracket, names)), (sims, 1))
    while cur.shape[1] > 1:
        a, b = cur[:, ::2], cur[:, 1::2]
        p = m[np.clip(a, 0, None), np.clip(b, 0, None)]
        played = (a >= 0) & (b >= 0)
        a_wins = rng.random(a.shape) < p
        cur = np.where(played, np.where(a_wins, a, b), np.maximum(a, b))
    counts = np.bincount(cur[:, 0], minlength=k)
    return {n: float(c) / sims for n, c in zip(names, counts, strict=True)}


# ---- fitting ---------------------------------------------------------------

def _logit(p: float) -> float:
    if not 0.0 < p < 1.0:
        raise ValueError(f"probability must be in (0, 1), got {p}")
    return math.log(p / (1.0 - p))


def fit_from_matches(
    pairs: Iterable[tuple[str, str, float]],
    max_iter: int = 2000,
    tol: float = 1e-12,
) -> dict[str, float]:
    """BT strengths from match probabilities (a, b, P(a beats b)).

    Least squares in log-strength: r_a - r_b ~= logit(p). Deterministic Gauss-Seidel;
    strengths are normalised to geometric mean 1 (exact for consistent inputs).
    """
    edges: dict[str, list[tuple[str, float]]] = {}
    for a, b, p in pairs:
        d = _logit(p)
        edges.setdefault(a, []).append((b, d))
        edges.setdefault(b, []).append((a, -d))
    names = sorted(edges)
    r = dict.fromkeys(names, 0.0)
    for _ in range(max_iter):
        delta = 0.0
        for n in names:
            new = sum(r[o] + d for o, d in edges[n]) / len(edges[n])
            delta = max(delta, abs(new - r[n]))
            r[n] = new
        mean = sum(r.values()) / len(r)
        for n in names:
            r[n] -= mean
        if delta < tol:
            break
    return {n: math.exp(v) for n, v in r.items()}


def fit_to_title_targets(
    bracket: Bracket,
    targets: Mapping[str, float],
    init: Mapping[str, float] | None = None,
    max_iter: int = 2000,
    tol: float = 1e-7,
) -> dict[str, float]:
    """BT strengths whose exact title probabilities match `targets`.

    `targets` are title probabilities from an independent source (devigged Kalshi
    outright). If they cover every alive participant they are renormalised to sum 1.
    Alive participants without a target keep their `init` strength (default 1).
    Fixed-point iteration r_i += step * (log t_i - log T_i) with step halving when the
    error grows: deterministic, no external optimiser.
    """
    alive = bracket.alive
    unknown = set(targets) - set(alive)
    if unknown:
        raise ValueError(f"targets for participants not alive in bracket: {sorted(unknown)}")
    t = dict(targets)
    if set(t) == set(alive):
        total = sum(t.values())
        t = {k: v / total for k, v in t.items()}
    for k, v in t.items():
        if not 0.0 < v < 1.0:
            raise ValueError(f"target for {k} must be in (0, 1), got {v}")
    r = {n: math.log((init or {}).get(n, 1.0)) for n in alive}

    def probs(rr: dict[str, float]) -> dict[str, float]:
        return title_probabilities(bracket, {n: math.exp(v) for n, v in rr.items()})

    def err(tp: dict[str, float]) -> float:
        return max(abs(tp[k] - v) for k, v in t.items())

    cur = probs(r)
    e = err(cur)
    step = 1.0
    for _ in range(max_iter):
        if e < tol:
            break
        cand = {n: v + (step * (math.log(t[n]) - math.log(max(cur[n], 1e-300))) if n in t else 0.0)
                for n, v in r.items()}
        cp = probs(cand)
        ce = err(cp)
        if ce < e:
            r, cur, e = cand, cp, ce
            step = min(1.0, step * 1.5)
        else:
            step /= 2
            if step < 1e-9:
                break
    return {n: math.exp(v) for n, v in r.items()}
