"""Download backtest history (ROADMAP 3.1) into data/history/<tournament>.json.

Read-only GETs to Kalshi and Polymarket public APIs (rate limited to 5 req/s by HttpClient).
Usage (from the repo root):  PYTHONPATH=src python scripts/build_history.py [key ...] [--force]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from hedge_scanner.backtest.history import SPECS, Builder, KalshiHistory, load, save
from hedge_scanner.collectors.http import HttpClient
from hedge_scanner.collectors.kalshi import BASE
from hedge_scanner.collectors.polymarket import PolymarketClient

OUT = Path(__file__).resolve().parent.parent / "data" / "history"


def main(argv: list[str]) -> int:
    force = "--force" in argv
    matches_only = "--matches-only" in argv   # re-collect only the winner's match quotes
    keys = [a for a in argv if not a.startswith("--")]
    builder = Builder(KalshiHistory(HttpClient(BASE)), PolymarketClient())
    for spec in SPECS:
        if keys and spec.key not in keys:
            continue
        path = OUT / f"{spec.key}.json"
        if "--field-only" in argv:   # re-collect only the Kalshi outright field (devig sums)
            if path.exists():
                ds = builder.refresh_field(load(path), spec)
                save(ds, OUT)
                fs = [x for x in ds["field_sum"] if x]
                print(f"{spec.key}: field sum {min(fs):.3f}..{max(fs):.3f}, first {ds['field_sum'][0]}",
                      flush=True)
            continue
        if matches_only:
            if path.exists():
                ds = builder.refresh_matches(load(path), spec)
                save(ds, OUT)
                print(f"{spec.key}: matches {[(m['opponent'], m['ask']) for m in ds['winner_matches']]} "
                      f"missing {ds['missing']}", flush=True)
            continue
        if (OUT / f"{spec.key}.json").exists() and not force:
            print(f"skip {spec.key} (exists)")
            continue
        t0 = time.time()
        print(f"== {spec.key}", flush=True)
        try:
            ds = builder.build(spec)
        except Exception as e:  # noqa: BLE001 - record and continue with the next tournament
            print(f"  FAILED: {e}")
            continue
        p = save(ds, OUT)
        print(f"  winner {ds['winner']}, participants {len(ds['participants'])}, "
              f"matches {len(ds['winner_matches'])}, missing {ds['missing']}, "
              f"{p.stat().st_size // 1024} KB, {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
