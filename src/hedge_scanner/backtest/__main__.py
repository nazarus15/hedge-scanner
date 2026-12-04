"""python -m hedge_scanner.backtest [--data data/history] [--budget 1000] [--pm-fee 0] [--no-grid]

Prints the dataset overview, the default-rule backtest (trades + summary) and the sensitivity grid.
Offline: reads only the committed JSON in data/history.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import UTC, datetime

from ..pricing import EXECUTIONS
from ..strategy import default_v, green_roi
from .history import load_all
from .simulate import Params, run, sensitivity_grid, summary


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.1%}"


def _d(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hedge_scanner.backtest")
    ap.add_argument("--data", default="data/history")
    ap.add_argument("--budget", type=float, default=1000.0)
    ap.add_argument("--pm-fee", type=float, default=0.0)
    ap.add_argument("--no-grid", action="store_true")
    ap.add_argument("--devig", choices=["two-sided", "all-mids"], default="two-sided",
                    help="Kalshi field denominator: two-sided quotes only, or all mids incl. bare asks")
    ap.add_argument("--threshold", type=float, default=None,
                    help="min ROI_win to enter (default: 5 %% taker / 10 %% maker)")
    ap.add_argument("--v", type=float, default=None,
                    help="overhead per match for the prediction (default: 0.026 taker / 0.005 maker)")
    ap.add_argument("--execution", choices=EXECUTIONS, default="taker",
                    help="match bets: taker = ask + fee; maker = filled at the bid + maker fee (optimistic)")
    ap.add_argument("--max-n", type=int, default=Params.max_n)
    ap.add_argument("--half-spread", type=float, default=0.005, help="PM YES bid = history price - this")
    ap.add_argument("--no-blackout", action="store_true",
                    help="allow entries next to scheduled matches (in-play prices, for comparison only)")
    a = ap.parse_args(argv)
    field_key = "field_sum" if a.devig == "two-sided" else "field_sum_all_mids"

    datasets = load_all(a.data)
    print(f"Datasets: {len(datasets)}")
    print(f"{'tournament':16} {'winner':24} {'part':>4} {'match':>5} {'exp':>3}  missing")
    for ds in datasets:
        print(f"{ds['key']:16} {str(ds['winner']['kalshi']):24} {len(ds['participants']):>4} "
              f"{len(ds['winner_matches']):>5} {ds['expected_matches']:>3}  {'; '.join(ds['missing'])[:90]}")

    v = a.v if a.v is not None else default_v(a.execution)
    threshold = a.threshold if a.threshold is not None else green_roi(a.execution)
    prm = Params(threshold=threshold, v=v, max_n=a.max_n, budget=a.budget, pm_fee=a.pm_fee,
                 execution=a.execution, field_key=field_key, pm_half_spread=a.half_spread)
    if a.no_blackout:
        prm = replace(prm, blackout_before=0, blackout_after=0)
    trades = run(datasets, prm)
    print(f"\nTrades (threshold {prm.threshold:.1%}, v {prm.v}, max n {prm.max_n}, B {prm.budget:.0f}, "
          f"PM fee {prm.pm_fee:.1%}, {prm.execution}, devig {a.devig}, PM half spread {prm.pm_half_spread}, "
          f"blackout -{prm.blackout_before // 3600}h/+{prm.blackout_after // 3600}h)")
    print(f"{'tournament':16} {'participant':24} {'entry (UTC)':16} {'YES':>6} {'p':>6} {'n':>2} "
          f"{'ROIpred':>8} {'won':>3} {'P&L':>9}  flags")
    for t in trades:
        print(f"{t.tournament:16} {t.participant:24} {_d(t.entry_ts):16} {t.yes:6.3f} {t.p:6.3f} {t.n:>2} "
              f"{_pct(t.roi_pred):>8} {'Y' if t.won else '-':>3} {t.pnl:9.2f}  {'; '.join(t.flags)}")
    s = summary(trades, prm)
    print("\nSummary")
    print(f"  signals {s['signals']}, hits {s['hits']} (expected by p: {s['expected_hits']:.2f}), "
          f"hit rate {_pct(s['hit_rate'])}")
    print(f"  mean ROI per signal {_pct(s['mean_roi'])}, mean predicted EV {_pct(s['mean_ev_pred'])}")
    for t in (t for t in trades if t.won):
        path = f"{t.path_mid:.3f}" if t.path_mid is not None else "—"
        print(f"  winner {t.participant:22} realized ROI_win {_pct(t.pnl / prm.budget):>7} vs predicted "
              f"{_pct(t.roi_pred):>7}; p at entry {t.p:.3f} vs product of realized match mids {path}")
    print(f"  total P&L ${s['total_pnl']:.2f}, max drawdown ${s['max_drawdown']:.2f}, "
          f"capital-days {s['capital_days']:.0f} "
          f"(P&L per $1000·day {s['pnl_per_1000_capital_days'] or 0:.3f}), "
          f"flagged {s['flagged']}")

    if not a.no_grid:
        print("\nSensitivity (threshold x v x max n)")
        print(f"{'thr':>6} {'v':>6} {'maxn':>4} {'sig':>4} {'hits':>4} {'E[hits]':>7} {'meanROI':>8} "
              f"{'P&L':>9} {'maxDD':>8}")
        for r in sensitivity_grid(datasets, base=prm):
            print(f"{r['threshold']:6.1%} {r['v']:6.3f} {r['max_n']:>4} {r['signals']:>4} {r['hits']:>4} "
                  f"{r['expected_hits']:7.2f} {_pct(r['mean_roi']):>8} {r['total_pnl']:9.2f} "
                  f"{r['max_drawdown']:8.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
