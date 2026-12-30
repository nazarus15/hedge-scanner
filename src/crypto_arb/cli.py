"""python -m crypto_arb {scan,export,calc} — read-only scanner; places no orders.

  scan    collect all venues, price opportunities, store in data/arb.db, alert, paper-trade, monitor
  export  write the static page (site/arb/index.html)
  calc    price one hand-entered hedge (control numbers, manual checks)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import storage
from .config import DEFAULT_CONFIG, Filters, load


def cmd_scan(a) -> int:
    from .alerts import dispatch, send_events
    from .engine import scan
    from .execution import PaperExecutor, plan_of
    from .feed import Feed, write_contracts
    from .venues import LiveVenues

    cfg = load(a.config)
    db = storage.connect(a.db)
    now = datetime.now(UTC)
    feed = Feed.load(a.feed, now)
    on_us_runner = os.getenv("GITHUB_ACTIONS") == "true"
    relay = os.getenv("RELAY_URL") or None          # EU relay for Bybit/Binance (relay/README.md)
    from .http import Http

    venues = LiveVenues(cfg, http=Http(relay=relay, relay_token=os.getenv("RELAY_TOKEN")), feed=feed,
                        direct_feed_venues=not on_us_runner or bool(relay))
    if feed:
        print(f"PC feed: {len(feed.options)} options, {len(feed.books)} books, {feed.age_min:.0f} min old"
              + ("" if venues.feed else " (stale: ignored)"))
    if a.actions:
        from .manage import apply, load_actions

        for aid, ok, text in apply(db, load_actions(a.actions), now):
            print(f"action {aid}: {'ok' if ok else 'refused'} — {text}")
    res = scan(cfg, venues, now)
    storage.save_run(db, res)
    if a.contracts_out:
        write_contracts(a.contracts_out, res.contracts, res.spots, now)
    print(f"contracts {res.stats.get('contracts')} options {res.stats.get('options')} "
          f"hedges {len(res.opportunities)} cross {len(res.cross)} digital {len(res.digital)} "
          f"ladder {len(res.ladder)} mirror {len(res.mirror)} futures {len(res.futures)} "
          f"near {len(res.rejected)} "
          f"api calls {venues.http.calls}")
    for v, h in res.health.items():
        if not h["ok"]:
            print(f"::warning::{v}: {h['error'][:150]}")
    for g in res.stats.get("almost", []):
        print(f"  almost covered: {g['coin']} {g['kind']} {g['level']:g} {g['venue']} NO {g['no']:.3f} + "
              f"{g['opt_venue']} {g['opt']} ask {g['ask']:.2f} x {g['ask_size']:g} | cap {g['capital']:.0f} "
              f"no touch {g['quiet']:+.2f} touch {g['touched']:+.2f} gap {g['gap_h']:.0f} h {g['prob']:.2%} "
              f"result {g['result']:+.2f}")
    for o in res.opportunities[:10] + res.cross[:5] + res.digital[:5] + res.ladder[:5] + res.mirror[:5]:
        print(f"  {o.strategy} {o.coin} {o.contract.title[:60]} cap ${o.capital:,.0f} "
              f"min ${o.min_profit:,.2f} APR {o.apr:.0%}")
    send = None if a.notify else print
    kw = {"send": send} if send else {}
    alerted = dispatch(db, [o for o in res.opportunities + res.cross if o.fill != "low"], cfg, now, **kw)
    from . import simcfg

    sim_set = simcfg.load(db, cfg)      # the config's defaults or what the owner set on the simulation page
    paper = PaperExecutor(db, cfg.paper_capital, sim_set.early_close, sim_set.early_gain)
    if cfg.paper_auto_open:
        for o in alerted:
            paper.open(o, now)
    from .channel import openable

    deals = openable(res)          # the set the page and the channel show (no risky cross direction)
    storage.cache_deals(db, [(o.anchor, o.key, plan_of(o, o.capital)) for o in deals], now)
    used = [x for o in res.opportunities + res.cross + res.digital + res.ladder + res.mirror
            for x in (o.contract, o.other_contract) if x is not None]
    storage.save_rules(db, {c.key: c.rules for c in used}, now)
    from . import sim

    for name, found in (("arbitrage", deals), ("mirror", res.mirror), ("futures hedge", res.futures)):
        opened = sim.auto_open(db, found, now, sim_set)
        print(f"sim: {name} opened {len(opened)} of {len(found)} (up to {sim_set.days_max:g} days)")
    tg = None
    if a.notify or a.channel:
        from . import bot, channel

        tg = channel.Telegram(os.getenv("TELEGRAM_BOT_TOKEN"), None)
        try:
            print(f"bot: {bot.poll(db, tg, now)} commands")
        except Exception as e:  # noqa: BLE001 - the bot must not lose the scan
            print(f"::warning::bot: {e}")
    from .execution import void_invalid

    for line in void_invalid(db, now):
        print(f"sim: {line}")
    events = paper.monitor(res, venues, now)
    send_events(events, **kw)
    for ev in paper.sim:
        print(f"sim: {ev}")
    try:
        from . import verify
        from .collectors.settle import Sources

        for line in verify.run(db, Sources(venues.http, venues), now):
            print(f"verify {line}")
    except Exception as e:  # noqa: BLE001 - the check must not lose the scan
        print(f"::warning::verify: {e}")
    if tg is not None:
        try:
            bot.notify(db, tg, paper.manual, now)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::bot notify: {e}")
    if a.channel:
        from . import channel

        try:
            tg = channel.resolve(db, cfg.channel_id)
            if a.outbox:
                tg = channel.Outbox(tg)
            if a.posted and Path(a.posted).exists():
                for line in channel.delivered(db, json.loads(Path(a.posted).read_text(encoding="utf-8"))):
                    print(f"channel: {line}")
            posted = channel.run(db, res, now, tg, cfg.channel_digest_min, cfg.channel_gone_after_min)
            if a.outbox:
                tg.write(a.outbox)
            print(f"channel: {posted}" + (f" (queued in {a.outbox})" if a.outbox else ""))
        except Exception as e:  # noqa: BLE001 - posting must not lose the scan
            print(f"::warning::channel: {e}")
    storage.prune(db)
    return 0


def _repo_url() -> str:
    try:
        return subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "https://github.com/nazarus15/hedge-scanner.git"


def cmd_feed(a) -> int:

    from .feed import collect, load_contracts, push
    from .http import Http

    cfg = load(a.config)
    http = Http()
    contracts, spots = load_contracts(http, a.contracts)
    doc = collect(cfg, http, contracts, spots)
    print(f"{datetime.now(UTC):%Y-%m-%d %H:%M} contracts {len(contracts)} options {len(doc['options'])} "
          f"books {len(doc['books'])} health {json.dumps(doc['health'], ensure_ascii=False)}")
    if a.out:

        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(doc, default=str), encoding="utf-8")
    if a.push:
        if not doc["options"]:
            print("nothing collected: not pushing")
            return 1
        push(doc, a.repo or _repo_url())
        print("pushed to branch feed")
    return 0


def cmd_export(a) -> int:
    from .export import export

    print(export(storage.connect(a.db), a.out))
    return 0


def cmd_calc(a) -> int:
    from .fees import option_fee
    from .pricing import branches, cover, recovery_level

    cov = cover(a.type, a.strike, a.level)
    if cov <= 0:
        print("option is on the wrong side of the barrier (put needs K > H, call K < H)")
        return 2
    q = a.qty if a.qty else a.n / cov
    cost_bet, cost_opt = a.n * a.no, q * a.premium
    fee_opt = a.opt_fee if a.opt_fee is not None else option_fee(a.premium, a.level, q, 0.0003, 0.125)
    sell = option_fee(cov, a.level, q, 0.0003, 0.125) if a.sell_fee is None else a.sell_fee
    A, B = branches(a.n, cost_bet, a.bet_fee, q, cost_opt, fee_opt, cov, sell, a.haircut)
    cap = cost_bet + a.bet_fee + cost_opt + fee_opt
    print(f"cover {cov:,.2f}  Q* {a.n / cov:.4f}  Q {q:.4f}  capital ${cap:,.2f}")
    print(f"A (not touched) ${A:,.2f}   B (touched) ${B:,.2f}   min ${min(A, B):,.2f}")
    print(f"H* {recovery_level(a.type, a.strike, q, cap):,.2f}")
    y = 1 - a.no - a.bet_fee / a.n
    print(f"hedge exists iff option cost per $1 cover < YES-equivalent: "
          f"{(cost_opt + fee_opt) / q / cov:.4f} < {y:.4f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="crypto_arb", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--config", default=DEFAULT_CONFIG)
    s.add_argument("--db", default=storage.DEFAULT_DB)
    s.add_argument("--notify", action="store_true", help="send Telegram (else print alerts)")
    s.add_argument("--channel", action="store_true", help="post the digest / new deals to the channel")
    s.add_argument("--outbox", help="queue the channel posts in this JSON file instead of sending them")
    s.add_argument("--posted", help="posted.json of the job `post` (branch posted): ids of the sent posts")
    s.add_argument("--actions", help="actions.json of the trade page (branch owner): apply new ones")
    s.add_argument("--feed", default="data/feed.json", help="Bybit/Binance quotes pushed by the owner's PC")
    s.add_argument("--contracts-out", default="data/contracts.json",
                   help="contracts for the PC feed (saved to the data branch)")
    s.set_defaults(fn=cmd_scan)
    fd = sub.add_parser("feed", help="owner's PC: collect Bybit/Binance quotes and push them to branch feed")
    fd.add_argument("--config", default=DEFAULT_CONFIG)
    fd.add_argument("--contracts", default=None, help="contracts.json path or URL (default: data branch)")
    fd.add_argument("--out", default=None, help="also write the feed to this file")
    fd.add_argument("--push", action="store_true")
    fd.add_argument("--repo", default=None, help="git URL to push to (default: origin)")
    fd.set_defaults(fn=cmd_feed)
    e = sub.add_parser("export")
    e.add_argument("--db", default=storage.DEFAULT_DB)
    e.add_argument("--out", default="site/arb/index.html")
    e.set_defaults(fn=cmd_export)
    c = sub.add_parser("calc", help="e.g. --n 10145 --no 0.87 --bet-fee 80 --type put --strike 65000 "
                                    "--level 55000 --premium 900 --opt-fee 25 --sell-fee 0 --haircut 0")
    c.add_argument("--n", type=float, required=True, help="NO contracts (= payout $)")
    c.add_argument("--no", type=float, required=True, help="NO price")
    c.add_argument("--bet-fee", type=float, default=0.0, help="total bet fee $")
    c.add_argument("--type", choices=["put", "call"], required=True)
    c.add_argument("--strike", type=float, required=True)
    c.add_argument("--level", type=float, required=True, help="barrier H")
    c.add_argument("--premium", type=float, required=True, help="option price $ per coin")
    c.add_argument("--qty", type=float, help="option coins (default N / cover, before the sale cost)")
    c.add_argument("--opt-fee", type=float, help="total option buy fee $")
    c.add_argument("--sell-fee", type=float, help="option sell fee $ at the touch")
    c.add_argument("--haircut", type=float, default=Filters.touch_exit_haircut)
    c.set_defaults(fn=cmd_calc)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
