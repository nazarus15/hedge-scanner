"""Build a DEMO database for the dashboard from the real fixtures (tests/fixtures, captured 2026-12-03).

    python scripts/demo_db.py [data/demo.db]
    python -m hedge_scanner --db data/demo.db dashboard --open

Quotes are the real captured ones, replayed at fake timestamps with a small deterministic drift so the
history charts have something to show; signals are re-evaluated by the real scanner at every step; one
manual position and one match result are invented. NOT market data — for looking at the UI only.
"""

from __future__ import annotations

import json
import random
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from hedge_scanner import positions as P  # noqa: E402
from hedge_scanner import storage  # noqa: E402
from hedge_scanner.collectors.kalshi import group_matches, parse_outrights  # noqa: E402
from hedge_scanner.collectors.polymarket import parse_event_outrights  # noqa: E402
from hedge_scanner.jobs import snapshot_tournament  # noqa: E402
from hedge_scanner.scan import TournamentData, evaluate_tournament  # noqa: E402

FX = ROOT / "tests" / "fixtures"
START = datetime(2026, 11, 29, 6, 0, tzinfo=UTC)
STEPS, EVERY = 18, timedelta(hours=6)
STORY = "Georgia Bulldogs"  # its PM YES drifts up ~20% over the demo so verdict changes show on the charts

TOURNAMENTS = [
    ({"name": "CFP 2026", "format": "knockout", "matches_left": 4, "kalshi_match_series": "KXNCAAFGAME",
      "ends_at": "2027-01-19", "aliases": {"Miami Hurricanes": ["Miami (FL)"]},
      "participants": {"Georgia Bulldogs": {"matches_left": 3}}},
     "real_pm_cfp.json", "real_kalshi_ncaaf.json", "real_kalshi_ncaafgame.json", "CFP"),
    ({"name": "NBA Cup 2026", "format": "knockout", "matches_left": 3, "kalshi_match_series": "KXNBAGAME",
      "ends_at": "2026-12-16"},
     "real_pm_nbacup.json", "real_kalshi_nbacup.json", "real_kalshi_nbagame.json", "NBA Cup"),
]


def load(name: str):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def _drift(q, f: float) -> None:
    for attr in ("bid", "ask", "last"):
        v = getattr(q, attr)
        if v is not None:
            setattr(q, attr, round(min(0.99, max(0.01, v * f)), 3))


def jitter(data: TournamentData, rng: random.Random, step: int) -> TournamentData:
    d = deepcopy(data)
    for rows in (d.pm, d.kalshi_outrights):
        for r in rows:
            _drift(r.quote, 1 + 0.04 * ((step % 7) - 3) / 3 * rng.uniform(0.2, 1.0))
    for r in d.pm:
        if r.participant == STORY:
            _drift(r.quote, 1 + 0.2 * step / (STEPS - 1))
    for pair in d.kalshi_matches:
        for m in pair:
            _drift(m.quote, 1 + rng.uniform(-0.03, 0.03))
    return d


def build(path: Path) -> Path:
    if path.exists():
        path.unlink()
    con = storage.connect(path)
    rng = random.Random(42)
    for t, pm, kout, kgame, label in TOURNAMENTS:
        base = TournamentData(parse_event_outrights(load(pm)[0]),
                              parse_outrights(load(kout)["markets"], label),
                              group_matches(load(kgame)["markets"]))
        for i in range(STEPS):
            ts = START + i * EVERY
            data = jitter(base, rng, i)
            snapshot_tournament(con, t, data, ts)
            if i % 3 == 2:  # a scan every 18 h
                for s in evaluate_tournament(t, data, now=ts):
                    s.created_at = ts
                    storage.save_signal(con, s)
    # one finished match (invented) so the «Матчі» tab shows a result
    pk = con.execute("SELECT id FROM markets WHERE kind='match' AND participant_id IS NOT NULL "
                     "ORDER BY id").fetchone()
    if pk:
        con.execute("INSERT OR REPLACE INTO market_results VALUES (?, 'yes', ?, 'manual')",
                    (pk[0], (START + STEPS * EVERY).isoformat()))
    # one manual position (invented): NO bought, first match won, second bet pending
    pid = P.open_position(con, "CFP 2026", "Georgia Bulldogs", 1000, now=START + timedelta(hours=7))
    P.record_no_buy(con, pid, 0.60, now=START + timedelta(hours=8))
    P.record_bet(con, pid, 1, "KXNCAAFGAME-DEMO-UGA", 0.72, 400, now=START + timedelta(days=1))
    P.record_result(con, pid, "won", now=START + timedelta(days=2))
    P.record_bet(con, pid, 2, "KXNCAAFGAME-DEMO2-UGA", 0.66, 500, now=START + timedelta(days=3))
    con.commit()
    con.close()
    return path


if __name__ == "__main__":
    out = build(Path(sys.argv[1] if len(sys.argv) > 1 else "data/demo.db"))
    print(f"Демо-база: {out}  (вигадані часові мітки, позиція і результат — лише для перегляду UI)")
