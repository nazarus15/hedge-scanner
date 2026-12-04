"""Learned parameters from finished events (table `calibration`, written by analysis.update_calibration).

Opt-in in the scan (`use_calibration: true` at the top level of the config or per tournament):
- v for a match WITHOUT a real Kalshi quote comes from the `v:<lo>-<hi>` bucket of its model price
  (n ≥ min_n_v). Only favourite-side prices (≥ 0.5) are calibrated: the buckets hold favourite
  matches, and an underdog's cost (fee and spread divided by a small P) is much higher. Unknown
  price or underdog -> the model value / DEFAULT_V stays;
- p of a source is shifted by `pbias:<source>:<lo>-<hi>` only when that bucket has n ≥ min_n_p (30)
  and analysis.update_calibration stored a non-zero value (it stores 0 unless the bias is
  significant across tournaments, see analysis._bias_stats).
Without the option nothing here is used and the scan keeps DEFAULT_V / match_overhead.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

MIN_N_V = 10     # matches behind a v bucket before it replaces the model overhead
MIN_N_P = 30     # independent observations behind a p-bias bucket (docs/HISTORY.md)


def _parse_range(s: str) -> tuple[float, float]:
    lo, hi = s.split("-")
    return float(lo), float(hi)


def _find(buckets: dict[tuple[float, float], tuple[float, int]], x: float) -> tuple[float, int] | None:
    top = max((hi for _, hi in buckets), default=None)
    for (lo, hi), val in buckets.items():
        if lo <= x < hi or (x == hi == top):
            return val
    return None


@dataclass
class Calibration:
    v: dict[tuple[float, float], tuple[float, int]] = field(default_factory=dict)
    pbias: dict[str, dict[tuple[float, float], tuple[float, int]]] = field(default_factory=dict)
    min_n_v: int = MIN_N_V
    min_n_p: int = MIN_N_P

    @property
    def empty(self) -> bool:
        return not self.v and not self.pbias

    def v_for(self, price: float | None) -> tuple[float, int] | None:
        """(v, n) for a match whose fair price of the bet side is `price`; None -> keep the default.

        None for an unknown price (no evidence the pooled mean fits it) and for an underdog side
        (price < 0.5): the buckets are favourite-side costs and would understate it by ~4 pp.
        """
        if price is None or price < 0.5:
            return None
        hit = _find(self.v, price)
        return hit if hit and hit[1] >= self.min_n_v else None

    def p_bias(self, source: str, p: float) -> tuple[float, int] | None:
        """(correction, n) for p of `source`; None if the bucket has fewer than min_n_p observations."""
        hit = _find(self.pbias.get(source, {}), p)
        return hit if hit and hit[1] >= self.min_n_p and hit[0] != 0.0 else None

    def adjust_p(self, source: str, p: float | None) -> tuple[float | None, str | None]:
        """Corrected p (clipped to (0.001, 0.999)) and a note, or (p, None) when not applied."""
        if p is None:
            return p, None
        hit = self.p_bias(source, p)
        if hit is None:
            return p, None
        q = min(max(p + hit[0], 0.001), 0.999)
        return q, f"калібровано: p {source} {hit[0] * 100:+.1f} пп з {hit[1]} спостережень"


def load(con: sqlite3.Connection, min_n_v: int = MIN_N_V, min_n_p: int = MIN_N_P) -> Calibration:
    cal = Calibration(min_n_v=min_n_v, min_n_p=min_n_p)
    for key, value, n in con.execute("SELECT key, value, n FROM calibration"):
        parts = key.split(":")
        try:
            if parts[0] == "v" and len(parts) == 2:
                cal.v[_parse_range(parts[1])] = (value, n)
            elif parts[0] == "pbias" and len(parts) == 3:
                cal.pbias.setdefault(parts[1], {})[_parse_range(parts[2])] = (value, n)
        except ValueError:
            continue    # unknown key format: ignore
    return cal


__all__ = ["Calibration", "load"]
