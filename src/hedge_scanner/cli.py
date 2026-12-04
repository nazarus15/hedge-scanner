"""CLI: python -m hedge_scanner <command>

  calc      --budget 1000 --no 0.43 --prices 0.98 0.97 0.95 0.92 0.88 0.82 0.72
  eval      --yes 0.199 --p 0.155 --n 3 [--v 0.026]
  scan      [--config ...] [--only CFP] [--notify] [--sheets] [--db data/scanner.db]
  snapshot  [--notify]                  price snapshots (tournaments in the 7-day window) + reminders
  run       [--scan-hour 6]             scheduler: daily scan + snapshots every 15 min (blocks)
  position  open|no|bet|result|close|show|list|sync   manual journal (the tool never places orders)
  bot                                   Telegram bot for the journal (long polling)
  dashboard [--port 8765] [--host 127.0.0.1] [--open] [--export report.html]   read-only web dashboard
  watch     add|remove|list <tournament>   odds history for selected events (docs/HISTORY.md)
  history   collect [--only] | export <tournament> [--out]
  settle                                results of stored markets
  analyze   <tournament> [--json] | --calibration [--update]

Secrets (TELEGRAM_*, GOOGLE_*) are read from the environment; `.env` in the working directory is
loaded automatically and never printed.
"""

from __future__ import annotations

import argparse
import sys

from . import pricing
from .strategy import DEFAULT_V, Candidate, evaluate

DEFAULT_CONFIG = "config/tournaments.yaml"
DEFAULT_DB = "data/scanner.db"


def cmd_calc(a) -> None:
    plan = pricing.plan_position(a.budget, a.no, a.prices, a.pm_fee)
    print(f"Ставка на NO:        ${plan.stake_no:,.2f}  ({a.budget:g} шт × {a.no})")
    print(f"Перша ставка (матч): ${plan.first_bet:,.2f}")
    print(f"{'#':>2} {'ціна':>6} {'з комісією':>10} {'кеф':>6} {'ставка':>10} {'банк':>10}")
    for r in plan.rounds:
        print(f"{r.round_no:>2} {r.price:>6.3f} {r.price_with_fee:>10.4f} {r.odds:>6.3f} "
              f"{r.stake:>10.2f} {r.bank_after_win:>10.2f}")
    print(f"Добуток кефів: {plan.odds_product:.4f}  (беззбитковість ≥ {plan.breakeven_odds_product:.4f})")
    print(f"Фаворит виграє:  P&L ${plan.pnl_if_wins:+,.2f}  ({plan.roi_if_wins:+.1%})")
    print(f"Фаворит програє: P&L ${plan.pnl_if_loses:+,.2f}")
    print(f"Переоцінка {plan.overvaluation:.4f} · EV при чесних цінах {plan.ev_if_prices_fair:+.2%}")


def cmd_eval(a) -> None:
    c = Candidate("manual", "manual", "knockout", a.n, a.yes, p_manual=a.p)
    s = evaluate(c, a.v)
    print(f"{s.verdict}: ROI_win {s.roi_if_wins:+.2%}, EV {s.ev:+.2%}, "
          f"переоцінка {s.overvaluation:.4f} vs потрібна {s.required:.4f}")


def cmd_scan(a) -> None:
    from .jobs import scan_job  # noqa: PLC0415  (network deps loaded only here)

    scan_job(a.config, a.db, notify=a.notify, sheets=a.sheets, only=a.only)


def cmd_snapshot(a) -> None:
    from .jobs import snapshot_job  # noqa: PLC0415

    snapshot_job(a.config, a.db, notify=a.notify)


def cmd_run(a) -> None:
    from .jobs import scan_job, snapshot_job, sync_positions_job  # noqa: PLC0415
    from .scheduler import run_scheduler  # noqa: PLC0415

    def scan():
        scan_job(a.config, a.db, notify=True, sheets=a.sheets, quiet=True)

    def snap():
        snapshot_job(a.config, a.db, notify=True)
        if a.sheets:
            sync_positions_job(a.db)

    print("Планувальник запущено (Ctrl+C — зупинити). Інструмент нічого не купує.")
    run_scheduler(scan, snap, scan_hour=a.scan_hour, snapshot_minutes=a.every)


def cmd_position(a) -> None:  # noqa: PLR0912
    from . import positions as P  # noqa: PLC0415
    from . import storage  # noqa: PLC0415

    con = storage.connect(a.db)
    act = a.action
    if act == "open":
        pid = P.open_position(con, a.tournament, a.participant, a.budget)
        print(f"Позиція #{pid} (planned): {a.participant}, B={a.budget:g}")
        return
    if act == "list":
        for p in P.list_positions(con, open_only=not a.all):
            bank = "—" if p.bank is None else f"${p.bank:,.2f}"
            print(f"#{p.id} {p.state:<12} {p.tournament} · {p.participant} · B={p.budget:g} · банк {bank}")
        return
    if act == "sync":
        from .jobs import sync_positions_job  # noqa: PLC0415

        print(f"У «Позиції» додано рядків: {sync_positions_job(a.db)}")
        return
    if act == "no":
        P.record_no_buy(con, a.id, a.price, a.shares)
    elif act == "bet":
        P.record_bet(con, a.id, a.round, a.ticker, a.price, a.stake)
    elif act == "result":
        P.record_result(con, a.id, a.result, final=a.final)
    elif act == "close":
        P.close_early(con, a.id, a.no_bid)
    pos = P.get_position(con, a.id)
    bank = "—" if pos.bank is None else f"${pos.bank:,.2f}"
    print(f"#{pos.id} {pos.state} · {pos.participant} · раунд {pos.round_no} · банк {bank}"
          + ("" if pos.pnl is None else f" · P&L ${pos.pnl:+,.2f}"))
    if act == "show" and a.no_bid is not None and pos.bank is not None:
        print(f"Якщо закрити зараз (NO bid {a.no_bid}): P&L ${P.pnl_close_now(con, a.id, a.no_bid):+,.2f}")


def cmd_bot(a) -> None:
    from . import storage  # noqa: PLC0415
    from .telegram_bot import run_bot  # noqa: PLC0415

    run_bot(storage.connect(a.db))


def _position_parser(sub) -> None:
    p = sub.add_parser("position", help="manual position journal (never places orders)")
    ps = p.add_subparsers(dest="action", required=True)
    o = ps.add_parser("open")
    o.add_argument("tournament")
    o.add_argument("participant")
    o.add_argument("--budget", type=float, required=True, help="B = NO shares")
    n = ps.add_parser("no", help="NO bought on Polymarket")
    n.add_argument("id", type=int)
    n.add_argument("--price", type=float, required=True)
    n.add_argument("--shares", type=float)
    b = ps.add_parser("bet", help="match bet placed on Kalshi (by hand)")
    b.add_argument("id", type=int)
    b.add_argument("--round", type=int, required=True)
    b.add_argument("--ticker", required=True)
    b.add_argument("--price", type=float, required=True)
    b.add_argument("--stake", type=float, required=True)
    r = ps.add_parser("result")
    r.add_argument("id", type=int)
    r.add_argument("result", choices=["won", "lost"])
    r.add_argument("--final", action="store_true", help="the match was the final (title won)")
    c = ps.add_parser("close", help="closed early")
    c.add_argument("id", type=int)
    c.add_argument("--no-bid", type=float, required=True)
    s = ps.add_parser("show")
    s.add_argument("id", type=int)
    s.add_argument("--no-bid", type=float)
    li = ps.add_parser("list")
    li.add_argument("--all", action="store_true")
    ps.add_parser("sync", help="append new journal events to the «Позиції» sheet")
    p.set_defaults(fn=cmd_position)


def cmd_dashboard(a) -> None:
    from .dashboard.server import export_html, serve  # noqa: PLC0415

    try:
        if a.export:
            print(f"Збережено: {export_html(a.db, a.export)}")
        else:
            serve(a.db, a.host, a.port, open_browser=a.open)
    except FileNotFoundError as err:
        raise ValueError(f"{err} — спершу запустіть scan/snapshot або вкажіть --db") from err


def _dashboard_parser(sub) -> None:
    d = sub.add_parser("dashboard", help="local read-only web dashboard")
    d.add_argument("--db", default=argparse.SUPPRESS)
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=8765)
    d.add_argument("--open", action="store_true", help="open the browser")
    d.add_argument("--export", metavar="FILE.html", help="write one self-contained static HTML snapshot")
    d.set_defaults(fn=cmd_dashboard)


def main(argv: list[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv  # noqa: PLC0415

        load_dotenv()
    except ImportError:
        pass

    ap = argparse.ArgumentParser(prog="hedge_scanner")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("calc", help="roll-over calculator (offline)")
    c.add_argument("--budget", type=float, required=True)
    c.add_argument("--no", type=float, required=True, help="NO ask on Polymarket")
    c.add_argument("--prices", type=float, nargs="+", required=True, help="Kalshi YES asks per match")
    c.add_argument("--pm-fee", type=float, default=0.0)
    c.set_defaults(fn=cmd_calc)

    e = sub.add_parser("eval", help="ROI/EV for one candidate (offline)")
    e.add_argument("--yes", type=float, required=True, help="YES bid on Polymarket")
    e.add_argument("--p", type=float, required=True, help="independent title probability")
    e.add_argument("--n", type=int, required=True, help="matches left")
    e.add_argument("--v", type=float, default=DEFAULT_V)
    e.set_defaults(fn=cmd_eval)

    s = sub.add_parser("scan", help="fetch markets from config and evaluate")
    s.add_argument("--config", default=argparse.SUPPRESS)
    s.add_argument("--db", default=argparse.SUPPRESS)
    s.add_argument("--notify", action="store_true", help="Telegram on verdict change (🟢/🟡)")
    s.add_argument("--sheets", action="store_true", help="overwrite the «Сканер» tab")
    s.add_argument("--only", help="substring of a tournament name")
    s.set_defaults(fn=cmd_scan)

    sn = sub.add_parser("snapshot", help="price snapshots + roll-over reminders")
    sn.add_argument("--notify", action="store_true")
    sn.set_defaults(fn=cmd_snapshot)

    r = sub.add_parser("run", help="scheduler (blocks)")
    r.add_argument("--scan-hour", type=int, default=6, help="UTC hour of the daily scan")
    r.add_argument("--every", type=int, default=15, help="snapshot interval, minutes")
    r.add_argument("--sheets", action="store_true")
    r.set_defaults(fn=cmd_run)

    _position_parser(sub)
    from .cli_history import add_parsers  # noqa: PLC0415  (watch, history, settle, analyze)

    add_parsers(sub)
    sub.add_parser("bot", help="Telegram journal bot").set_defaults(fn=cmd_bot)

    _dashboard_parser(sub)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except ValueError as err:  # illegal journal transitions, bad input
        print(f"Помилка: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
