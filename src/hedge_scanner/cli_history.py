"""CLI subcommands for odds history, settlements and post-factum analysis (docs/HISTORY.md).

  watch add|remove|list [<tournament>] [--note ...]
  history collect [--only X]                 one-off collection for watched tournaments
  history export <tournament> [--out PATH]   dataset for python -m hedge_scanner.backtest
  settle                                     results of stored markets (Kalshi, Polymarket)
  analyze <tournament> [--json]
  analyze --calibration [--update] [--backtest-dir data/history]

Read-only market data only; nothing here places orders.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from . import storage

BACKTEST_DIR = "data/history"


def _pct(x: float | None, nd: int = 1) -> str:
    return "—" if x is None else f"{x * 100:+.{nd}f}%"


def _num(x: float | None, nd: int = 3) -> str:
    return "—" if x is None else f"{x:.{nd}f}"


# ---------------------------------------------------------------- watch

def cmd_watch(a) -> None:
    con = storage.connect(a.db)
    if a.action == "list":
        rows = storage.watch_list(con, active_only=not a.all)
        if not rows:
            print("Список спостереження порожній. Додати: watch add \"<назва з конфігу>\"")
        for w in rows:
            state = "" if w["active"] else " (вимкнено)"
            note = f" · {w['note']}" if w["note"] else ""
            print(f"• {w['tournament']}{state} — з {w['added_at'][:16]}{note}")
        return
    if not a.tournament:
        raise ValueError("вкажіть назву турніру")
    if a.action == "add":
        from .scan import load_config  # noqa: PLC0415

        names = {t["name"] for t in load_config(a.config)} if Path(a.config).exists() else set()
        storage.watch_add(con, a.tournament, a.note)
        print(f"👁 {a.tournament}: збираю повну історію коефіцієнтів (кожен знімок, усі матчі).")
        if names and a.tournament not in names:
            print(f"⚠️ «{a.tournament}» немає в {a.config} — знімки не збиратимуться, "
                  "доки назва не збігається.")
    else:
        ok = storage.watch_remove(con, a.tournament)
        print(f"{a.tournament}: " + ("збір зупинено (історію збережено)." if ok else "не було в списку."))


# ---------------------------------------------------------------- history

def collect_watched(config_path: str, db_path: str, only: str | None = None, clients=None) -> int:
    from .history import collect_tournament_history  # noqa: PLC0415
    from .jobs import _clients  # noqa: PLC0415
    from .scan import fetch_tournament, load_config  # noqa: PLC0415

    con = storage.connect(db_path)
    watched = {w["tournament"] for w in storage.watch_list(con)}
    config = {t["name"]: t for t in load_config(config_path)}
    pm, ks = clients or _clients()
    now = datetime.now(UTC)
    rows = 0
    for name in sorted(watched):
        if only and only.lower() not in name.lower():
            continue
        t = config.get(name)
        if t is None or not t.get("pm_slug"):
            print(f"⚠️ {name}: немає в конфігу (або немає pm_slug) — пропущено")
            continue
        try:
            n = collect_tournament_history(con, t, fetch_tournament(t, pm, ks), now)
        except Exception as e:  # noqa: BLE001 - one broken venue must not stop the rest
            print(f"⚠️ {name}: збір не вдався: {e}")
            continue
        rows += n
        print(f"{name}: {n} котирувань")
    return rows


def cmd_history(a) -> None:
    if a.action == "collect":
        print(f"Усього котирувань: {collect_watched(a.config, a.db, a.only)}")
        return
    from .analysis import export_backtest  # noqa: PLC0415

    ds = export_backtest(storage.connect(a.db), a.tournament)
    out = Path(a.out or f"{BACKTEST_DIR}/{ds['key']}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ds, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    print(f"Збережено {out} ({len(ds['ts'])} точок, {len(ds['participants'])} учасників, "
          f"{len(ds['winner_matches'])} матчів переможця). Бектест: python -m hedge_scanner.backtest "
          f"--data {out.parent}")


# ---------------------------------------------------------------- settle

def cmd_settle(a) -> None:
    from .history import settle_markets  # noqa: PLC0415
    from .jobs import _clients  # noqa: PLC0415

    pm, ks = _clients()
    c = settle_markets(storage.connect(a.db), pm, ks)
    print(f"Розраховано: Kalshi {c['kalshi']}, Polymarket {c['polymarket']} "
          f"(перевірено {c['checked']}, помилок {c['errors']}).")


# ---------------------------------------------------------------- analyze

def print_tournament(rep: dict) -> None:
    st = "завершено" if rep["status"] == "finished" else "триває"
    print(f"{rep['tournament']} — {st}" + (f", переможець: {rep['winner']}" if rep["winner"] else ""))
    s = rep["summary"]
    print(f"Сигналів 🟢 (учасників): {s['signals']}, з них виграли титул: {s['hit']}")
    print(f"Середні витрати на матч v: {_pct(s['mean_v'], 2)} (дефолт сканера +2.60%)")
    print(f"PM YES − Kalshi p (середнє): {_pct(s['pm_minus_kalshi_mean'], 2)}")
    print("\nУчасники (останній знімок):")
    for p in sorted(rep["participants"], key=lambda p: -(p["series"]["kalshi_p"][-1] or 0)
                    if p["series"]["kalshi_p"] else 0):
        ser = p["series"]
        mark = {True: "🏆", False: "✗", None: "·"}[p["won"]]
        last = (ser["pm_yes"][-1], ser["kalshi_p"][-1], ser["m"][-1]) if ser["ts"] else (None, None, None)
        roi = [r["roi"] for r in p["realized_roi_if_entered"]]
        roi_txt = (f", реальний ROI входу: від {_pct(min(roi))} до {_pct(max(roi))}"
                   if roi and p["won"] else "")
        print(f"  {mark} {p['name']}: YES {_num(last[0])}, p {_num(last[1])}, m {_num(last[2])}, "
              f"сигналів {len(p['signals'])}{roi_txt}")
    if rep["matches"]:
        print("\nМатчі (котирування ≥1 год до старту):")
        for m in rep["matches"]:
            res = {True: "виграв", False: "програв", None: "?"}[m["won"]]
            print(f"  {(m['starts_at'] or '')[:16]} {m['side']} vs {m['opponent']}: "
                  f"ask {_num(m['ask_pre'], 2)}, "
                  f"p_fair {_num(m['p_fair_pre'])}, v {_pct(m['v'], 2)} — {res}")
    print("\nЦе аналіз пост-фактум, не торговий сигнал. Рішення і виконання — вручну.")


def print_calibration(rep: dict) -> None:
    print("Витрати на матч v за ціною фаворита:")
    for b in rep["v_buckets"]:
        print(f"  {b['lo']:.1f}–{b['hi']:.1f}: v {_pct(b['mean_v'], 2)} (n={b['n']})")
    print("\nКалібрування p (середня p → фактична частота; n = учасників, у дужках денних точок):")
    for b in rep["buckets"]:
        print(f"  {b['source']:<16} {b['lo']:.1f}–{b['hi']:.1f}: p {b['mean_p']:.3f} → {b['freq']:.3f} "
              f"(n={b['n']}, {b.get('samples', b['n'])})")
    print("\nBrier: " + ", ".join(f"{k} {v:.4f}" for k, v in rep["brier"].items()))
    if rep.get("params"):
        print(f"Збережених параметрів: {len(rep['params'])}")


def cmd_analyze(a) -> None:
    from . import analysis  # noqa: PLC0415

    con = storage.connect(a.db)
    if a.calibration:
        bdir = None if a.no_backtest else a.backtest_dir
        if a.update:
            out = analysis.update_calibration(con, include_backtest_dir=bdir)
            print(f"Оновлено {len(out)} ключів calibration. Увімкнути в сканері: use_calibration: true")
        rep = analysis.calibration_report(con, include_backtest_dir=bdir)
        if a.json:
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            print_calibration(rep)
        return
    if not a.tournament:
        raise ValueError("вкажіть турнір або --calibration")
    rep = analysis.tournament_report(con, a.tournament)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print_tournament(rep)


# ---------------------------------------------------------------- parsers

def add_parsers(sub) -> None:
    w = sub.add_parser("watch", help="events selected for full odds-history collection")
    w.add_argument("action", choices=["add", "remove", "list"])
    w.add_argument("tournament", nargs="?", help="name as in config")
    w.add_argument("--note")
    w.add_argument("--all", action="store_true", help="list: include removed")
    w.set_defaults(fn=cmd_watch)

    h = sub.add_parser("history", help="collect odds history now / export a backtest dataset")
    hs = h.add_subparsers(dest="action", required=True)
    c = hs.add_parser("collect", help="one-off collection for watched tournaments")
    c.add_argument("--only", help="substring of a tournament name")
    e = hs.add_parser("export", help="data/history-format JSON for the backtest")
    e.add_argument("tournament")
    e.add_argument("--out", help="default data/history/own-<slug>.json")
    h.set_defaults(fn=cmd_history)

    sub.add_parser("settle", help="fetch results of stored markets").set_defaults(fn=cmd_settle)

    an = sub.add_parser("analyze", help="post-factum report / calibration")
    an.add_argument("tournament", nargs="?")
    an.add_argument("--json", action="store_true")
    an.add_argument("--calibration", action="store_true")
    an.add_argument("--update", action="store_true", help="write calibration params to the DB")
    an.add_argument("--backtest-dir", default=BACKTEST_DIR, help="extra source: backtest datasets")
    an.add_argument("--no-backtest", action="store_true", help="only own collected history")
    an.set_defaults(fn=cmd_analyze)
