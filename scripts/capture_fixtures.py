"""Save real API responses into tests/fixtures/real_*.json for parser tests.

Usage:
  python scripts/capture_fixtures.py                    # capture everything
  python scripts/capture_fixtures.py --only real_clob_book.json real_kalshi_candles.json
  python scripts/capture_fixtures.py --out /tmp/fx      # capture elsewhere (tests keep old files)

Read-only public GET endpoints; no keys; ≤5 req/s via the shared HttpClient.
Large responses are trimmed (long rule texts dropped, lists capped) so fixtures stay small.
NOTE: tests assert exact values from the committed fixtures; re-capturing means updating them.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from hedge_scanner.collectors.http import HttpClient

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"

# Georgia Bulldogs YES token in ncaa-football-2026-national-champion, Kalshi Georgia outright.
GEORGIA_YES_TOKEN = "33000335422798948167749980063080771407852117890256835198045532636621446136132"
KALSHI_TICKER = "KXNCAAF-27-UGA"


def _kalshi_series(series: str) -> tuple[str, str, dict]:
    return KALSHI, "/markets", {"series_ticker": series, "status": "open", "limit": 200}


def requests_spec(now: int) -> dict[str, tuple[str, str, dict]]:
    return {
        "real_pm_cfp.json": (GAMMA, "/events", {"slug": "ncaa-football-2026-national-champion"}),
        "real_pm_nbacup.json": (GAMMA, "/events", {"slug": "nba-2026-nba-cup-winner"}),
        "real_pm_aomen.json": (GAMMA, "/events", {"slug": "2027-mens-australian-open-winner"}),
        "real_clob_book.json": (CLOB, "/book", {"token_id": GEORGIA_YES_TOKEN}),
        "real_clob_history.json": (CLOB, "/prices-history",
                                   {"market": GEORGIA_YES_TOKEN, "interval": "1m", "fidelity": 1440}),
        "real_kalshi_ncaaf.json": _kalshi_series("KXNCAAF"),
        "real_kalshi_nbacup.json": _kalshi_series("KXNBACUP"),
        "real_kalshi_ncaafgame.json": _kalshi_series("KXNCAAFGAME"),
        "real_kalshi_nbagame.json": _kalshi_series("KXNBAGAME"),
        "real_kalshi_orderbook.json": (KALSHI, f"/markets/{KALSHI_TICKER}/orderbook", {}),
        "real_kalshi_candles.json": (KALSHI, f"/series/KXNCAAF/markets/{KALSHI_TICKER}/candlesticks",
                                     {"start_ts": now - 10 * 86400, "end_ts": now, "period_interval": 1440}),
    }


DROP_FIELDS = {"rules_primary", "rules_secondary", "description", "image", "icon", "series", "tags"}
MAX_ITEMS = 40       # markets per Kalshi list
MAX_LEVELS = 100     # order book levels per side


def trim(obj, depth: int = 0):
    """Drop verbose text fields and cap long lists, recursively."""
    if isinstance(obj, dict):
        out = {}
        for k, value in obj.items():
            if k in DROP_FIELDS and depth > 0:
                continue
            v = value
            if k in ("bids", "asks", "yes_dollars", "no_dollars") and isinstance(v, list):
                # CLOB/Kalshi books are sorted with the best level last: keep the tail
                v = v[-MAX_LEVELS:]
            elif k == "markets" and isinstance(v, list) and depth == 0:
                v = v[:MAX_ITEMS]  # top-level Kalshi lists; PM event markets are kept whole
            out[k] = trim(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [trim(x, depth + 1) for x in obj]
    return obj


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--only", nargs="*", help="fixture file names to capture")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    clients: dict[str, HttpClient] = {}
    for name, (base, path, params) in requests_spec(int(time.time())).items():
        if args.only and name not in args.only:
            continue
        http = clients.setdefault(base, HttpClient(base, retries=2))
        try:
            data = http.get_json(path, params)
        except Exception as e:  # noqa: BLE001 - report and continue with the rest
            print(f"FAIL {name}: {e}")
            continue
        (args.out / name).write_text(json.dumps(trim(data), indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"ok   {name}")
    for c in clients.values():
        c.close()


if __name__ == "__main__":
    main()
