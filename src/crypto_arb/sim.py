"""Simulation: the scanner "enters" every profitable deal whose bet window ends soon, at the signal's
size, and follows it to the settlement — to see how the deals really work out. Paper only: no orders.

Positions are paper_positions with source 'sim'; the paper monitor moves them, verify.py checks how
each settled. This module opens them and renders the page site/arb/sim.html.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from . import audit, nav, rules, simcfg, simui, storage
from .execution import plan_of
from .models import safe_url

STATUS = {"open": "відкрита", "pending": "чекає лімітів", "touched": "торкнулось", "not_touched": "не торкнулось",
          "closed": "розраховано", "cancelled": "скасовано", "unfilled": "не склалась",
          "early": "закрито достроково", "invalid": "⛔ недійсна (помилка даних)"}
NAMES = {"reverse_hedge": "Зворотний хедж", "cross_venue": "Між майданчиками", "ladder": "Драбина",
         "digital_spread": "Ставка проти спреду", "mirror_hedge": "Дзеркальний хедж ⚠️",
         "futures_hedge": "Ставка + ф'ючерс ⚠️"}


def auto_open(db, deals: list, now: datetime, st: simcfg.Settings) -> list[int]:
    """Open a simulated position for each new deal the settings allow, the best yearly return first.
    A deal is opened once: closed or cancelled, it is not opened again."""
    out = []
    for o in sorted(deals, key=lambda x: -(x.apr or 0.0)):
        if (simcfg.refuse(st, o, now) or (o.strategy != "futures_hedge" and o.min_profit <= 0)
                or storage.ever_position(db, o.key, "sim")):
            continue
        plan = plan_of(o, st.size or o.capital)
        if storage.same_level_open(db, plan, "sim") >= st.max_level or not simcfg.room(db, st, plan["capital"]):
            continue
        # YES + perpetual is bought at market as priced; the others may rest as limit orders
        status = "open" if o.strategy == "futures_hedge" or all(plan["filled"].values()) else "pending"
        out.append(storage.insert_position(db, o.key, plan, now, status, source="sim"))
    return out


def value(r) -> float | None:
    return r["mtm"] if r["status"] in ("open", "pending") else r["pnl"]


# Not arbitrage: their "min_profit" is the worst case (a loss by design), not a guaranteed plan.
NO_PLAN = ("futures_hedge", "mirror_hedge")


def _plan(p: dict) -> float:
    return 0.0 if p.get("strategy") in NO_PLAN else p.get("min_profit") or 0.0


def summary(rows) -> dict:
    live = [r for r in rows if r["status"] in ("open", "pending")]
    plans = {r["id"]: json.loads(r["plan"]) for r in rows}
    bad = [r for r in rows if audit.invalid(plans[r["id"]])]          # deals that never existed: no totals
    rows = [r for r in rows if not audit.invalid(plans[r["id"]])]
    done = [r for r in rows if r["status"] in ("touched", "not_touched", "closed", "early", "unfilled")]
    ver = [json.loads(r["verify"]) for r in done if r["verify"]]
    by: dict[str, dict] = {}
    for r in done:
        s = by.setdefault(plans[r["id"]]["strategy"], {"n": 0, "pnl": 0.0, "plan": 0.0, "wins": 0, "cap": 0.0})
        s["n"] += 1
        s["pnl"] += r["pnl"] or 0.0
        s["plan"] += _plan(plans[r["id"]])
        s["wins"] += (r["pnl"] or 0.0) > 0
        s["cap"] += plans[r["id"]]["capital"]
    return {
        "open": len(live), "pending": sum(r["status"] == "pending" for r in live),
        "capital": sum(plans[r["id"]]["capital"] for r in live), "mtm": sum(r["mtm"] or 0.0 for r in live),
        "plan_open": sum(_plan(plans[r["id"]]) for r in live),
        "closed": len(done), "pnl": sum(r["pnl"] or 0.0 for r in done),
        "plan_closed": sum(_plan(plans[r["id"]]) for r in done),
        "cap_closed": sum(plans[r["id"]]["capital"] for r in done),
        "wins": sum((r["pnl"] or 0.0) > 0 for r in done),
        "touched": sum(r["status"] == "touched" for r in done),
        "early": sum(r["status"] == "early" for r in done),
        "cancelled": sum(r["status"] == "cancelled" for r in rows),
        "invalid": len(bad),
        "verified": sum(1 for v in ver if v.get("final")),
        "agree": sum(1 for v in ver if v.get("final") and v.get("agree") is not False and v.get("lvl") == "ok"),
        "mismatch": sum(1 for v in ver if v.get("lvl") == "warn"),
        "by": by,
    }


def _usd(x) -> str:
    return "—" if x is None else f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _cls(x) -> str:
    return "" if x is None else "good" if x > 0 else "bad" if x < 0 else ""


def _ts(s) -> str:
    return datetime.fromisoformat(s).strftime("%d.%m %H:%M") if s else "—"


def _name(p: dict) -> str:
    c = p["contract"]
    return f"{p['coin']} {'↓' if c['kind'] == 'touch_down' else '↑'}{c['level']:,.6g}"


def _verify_html(v: dict | None) -> str:
    if not v:
        return "<p class=muted>Ще не перевірялась (перевірка йде після закриття, кожні 30 хв до розрахунку біржі).</p>"
    lines = "".join(f"<li>{escape(x)}</li>" for x in v.get("lines", []))
    notes = "".join(f"<li class=warn>{escape(x)}</li>" for x in v.get("notes", []))
    return (f"<h4>Перевірка розрахунку · {escape(v.get('verdict', ''))} <small class=muted>{_ts(v.get('ts'))} UTC"
            f"</small></h4><ul class=checks>{lines}{notes}</ul>")


def _row(r, now: datetime, spots: dict, db=None) -> str:
    p = json.loads(r["plan"])
    c = p["contract"]
    v = json.loads(r["verify"]) if r["verify"] else None
    end = datetime.fromisoformat(c["window_end"])
    left = (end - now).total_seconds() / 86400.0
    val = value(r)
    checks = rules.check(p, None, spots.get(p["coin"]) if r["status"] in ("open", "pending") else None, now)
    sm = rules.summary(checks)
    ver = escape(v["verdict"]) if v else ("—" if r["status"] in ("open", "pending", "cancelled", "unfilled") else "⏳")
    events = "".join(f"<li>{_ts(e['ts'])} {escape(e['event'])}</li>" for e in json.loads(r["events"] or "[]"))
    second = ((p.get("option") or {}).get("instrument") or (p.get("other") or {}).get("title", "")
              or (p.get("perp") or {}).get("inst", ""))
    closed = r["status"] not in ("open", "pending", "cancelled")
    rep = audit.report(r, p, storage.get_marks(db, r["id"]) if db else [], v) if closed else None
    detail = (f"<p><a class=open href='trade.html#/p/{r['id']}'>Відкрити сторінку угоди #{r['id']} →</a></p>"
              f"<p><a href='{escape(safe_url(c.get('url')) or '#', quote=True)}' target=_blank rel=noopener>"
              f"{escape(c['title'])}</a> · {escape(second)}</p>"
              f"<p class=muted>Капітал ${p['capital']:,.2f} · не торкн. {_usd(p['profit_not_touched'])} · "
              f"торкн. {_usd(p['profit_touched'])} · гарантовано {_usd(p.get('min_profit'))}</p>"
              + (audit.html(rep) if rep else "")
              + (_verify_html(v) if r["status"] not in ("open", "pending", "cancelled", "unfilled") else "")
              + f"<h4>Умови угоди {sm['icon']} <small class=muted>{sm['risk']} ризиків, {sm['warn']} застережень"
              f"</small></h4>{rules.html(checks)}"
              + (f"<h4>Історія</h4><ul>{events}</ul>" if events else ""))
    risky = p.get("strategy") in NO_PLAN
    shown = STATUS["invalid"] if audit.invalid(p) else STATUS.get(r["status"], r["status"])
    roi = val / p["capital"] if val is not None and closed and p["capital"] else None
    vk = _checked(r, v)
    name, kind = _name(p), NAMES.get(p["strategy"], p["strategy"])
    f = {"id": r["id"], "txt": f"#{r['id']} {name} {kind} {c['title']} {second}".lower(), "coin": p["coin"],
         "type": kind, "venue": VENUES.get(c["venue"], c["venue"]), "opened": r["opened"], "closed": r["closed"],
         "end": c["window_end"], "left": round(left, 2), "status": shown, "cap": round(p["capital"], 2),
         "plan": round(p.get("min_profit") or 0.0, 2), "gplan": round(_plan(p), 2),
         "pnl": None if val is None else round(val, 2), "roi": None if roi is None else round(roi * 100, 2),
         "sign": "" if val is None else "плюс" if val > 0.005 else "мінус" if val < -0.005 else "нуль",
         "cond": COND.get(sm["icon"], sm["icon"]), "ver": vk, "vd": int(vk in VERIFIED)}
    plan = (f"<td class=muted title='не арбітраж: гірший випадок, не план'>гірший <span style='white-space:nowrap'>{_usd(p.get('min_profit'))}</span></td>"
            if risky else f"<td class='n good'>{_usd(p.get('min_profit'))}</td>")
    live = r["status"] in ("open", "pending")
    tail = (f"<td class='n {_cls(val)}'>{_usd(val)}</td><td>{sm['icon']}</td>" if live else
            f"<td class='n {_cls(val)}'><b>{_usd(val)}</b></td>"
            f"<td class='n {_cls(roi)}'>{'—' if roi is None else f'{roi:+.2%}'}</td><td>{sm['icon']}</td><td>{ver}</td>")
    return (f"<tr class=row data-f='{escape(json.dumps(f, ensure_ascii=False), quote=True)}' onclick='tg(this,event)'>"
            f"<td class=n>#{r['id']}</td><td class=l><b>{escape(name)}</b>"
            f"<div class=sub>{escape(kind)} · {escape(f['venue'])}</div>"
            + (f"<div class=sub>{rep['icon']} {escape(comment(rep))}</div>" if rep else "") + "</td>"
            f"<td>{_ts(r['opened'])}</td>" + ("" if live else f"<td>{_ts(r['closed'])}</td>")
            + f"<td>{_ts(c['window_end'])}<div class=sub>{'' if left <= 0 else f'{left:.1f} дн'}</div></td>"
            f"<td>{escape(shown)}</td><td class=n>${p['capital']:,.0f}</td>{plan}{tail}<td class=tg>▸</td></tr>"
            f"<tr class=det hidden><td colspan={len(OPEN_COLS if live else CLOSED_COLS) + 1}><div class=detin>{detail}</div></td></tr>")


def _checked(r, v: dict | None) -> str:
    """How far the settlement check of a position got, as a filter value."""
    if r["status"] in ("open", "pending", "cancelled", "unfilled"):
        return "не потрібна"
    if not v or not v.get("final"):
        return "ще не перевірена"
    return "розбіжність" if v.get("lvl") == "warn" or v.get("agree") is False else "підтверджена"


def comment(rep: dict) -> str:
    """One line per closed deal: what happened (the audit's first story line), cut to fit a table row."""
    first = next((x for x in rep["story"] if not x.startswith("Підсумок")), rep["story"][-1] if rep["story"] else "")
    return first if len(first) <= 140 else first[:137].rstrip() + "…"


ALLOC = 0.15     # equity curve: each closed deal gets 15 % of the bank (Crypovo's sizing), results compound


def equity(rows, plans: dict, alloc: float = ALLOC, start: float = 1000.0) -> list[tuple[str, float]]:
    """Bank after each closed deal in closing order: bank *= 1 + alloc x (pnl / capital). Invalid deals skipped."""
    done = sorted((r for r in rows if r["status"] in ("touched", "not_touched", "closed", "early", "unfilled")
                   and r["closed"] and not audit.invalid(plans[r["id"]]) and plans[r["id"]]["capital"] > 0),
                  key=lambda r: r["closed"])
    bank, out = start, []
    for r in done:
        bank *= 1.0 + alloc * (r["pnl"] or 0.0) / plans[r["id"]]["capital"]
        out.append((r["closed"], bank))
    return out


def _curve(pts: list[tuple[str, float]], start: float = 1000.0) -> str:
    if len(pts) < 2:
        return ""
    vals = [start] + [v for _, v in pts]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    w, h = 600, 120
    xy = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - (v - lo) / span * h:.1f}" for i, v in enumerate(vals))
    end = vals[-1]
    return (f"<h3>Крива капіталу <small class=muted>банк $1 000, кожна угода — {ALLOC:.0%} банку, складний "
            f"відсоток</small></h3><p>Зараз <b class={_cls(end - start)}>${end:,.2f}</b> ({end / start - 1:+.2%}) "
            f"після {len(pts)} угод; мін ${lo:,.2f}, макс ${hi:,.2f}.</p>"
            f"<svg viewBox='0 0 {w} {h}' preserveAspectRatio=none style='width:100%;height:120px;"
            f"background:var(--panel2);border-radius:8px'><polyline fill=none stroke='var(--good)' "
            f"stroke-width=2 points='{xy}'/></svg>")


def by_coin(rows, plans: dict) -> dict:
    out: dict[str, dict] = {}
    for r in rows:
        p = plans[r["id"]]
        if r["status"] not in ("touched", "not_touched", "closed", "early", "unfilled") or audit.invalid(p):
            continue
        x = out.setdefault(p["coin"], {"n": 0, "pnl": 0.0, "wins": 0, "cap": 0.0})
        x["n"] += 1
        x["pnl"] += r["pnl"] or 0.0
        x["wins"] += (r["pnl"] or 0.0) > 0
        x["cap"] += p["capital"]
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["n"]))


# Column headers of the two tables: (label, sort key).
OPEN_COLS = (("#", "id"), ("Угода", "txt"), ("Відкрито", "opened"), ("Дедлайн", "end"), ("Статус", "status"),
             ("Капітал", "cap"), ("План", "plan"), ("P&L зараз", "pnl"), ("Умови", "cond"))
CLOSED_COLS = (("#", "id"), ("Угода", "txt"), ("Відкрито", "opened"), ("Закрито", "closed"), ("Дедлайн", "end"),
               ("Статус", "status"), ("Капітал", "cap"), ("План", "plan"), ("ПнЛ закриття", "pnl"),
               ("% капіталу", "roi"), ("Умови", "cond"), ("Перевірка", "ver"))
# Filters over each table: (key, label, kind).
_F = [("txt", "Угода, # або інструмент", "text"), ("coin", "Монета", "sel"), ("type", "Тип", "sel"),
      ("venue", "Майданчик", "sel"), ("opened", "Відкрито", "date")]
OPEN_FILTERS = [*_F, ("end", "Дедлайн", "date"), ("left", "Лишилось днів", "num"), ("status", "Статус", "sel"),
                ("cap", "Капітал, $", "num"), ("plan", "План, $", "num"), ("pnl", "P&L зараз, $", "num"),
                ("sign", "P&L: плюс / мінус", "sel"), ("cond", "Умови", "sel")]
CLOSED_FILTERS = [*_F, ("closed", "Закрито", "date"), ("end", "Дедлайн", "date"), ("status", "Статус", "sel"),
                  ("cap", "Капітал, $", "num"), ("plan", "План, $", "num"), ("pnl", "ПнЛ закриття, $", "num"),
                  ("roi", "% капіталу", "num"), ("sign", "ПнЛ: плюс / мінус", "sel"), ("cond", "Умови", "sel"),
                  ("ver", "Перевірка", "sel")]
_SIGNS = [{"l": "ПнЛ +", "f": {"sign": {"q": "плюс"}}}, {"l": "ПнЛ −", "f": {"sign": {"q": "мінус"}}}]
OPEN_CHIPS = [{"l": "Усі", "f": {}}, *_SIGNS]
CLOSED_CHIPS = [{"l": "Усі", "f": {}}, {"l": "✅ Перевірені", "f": {"ver": {"q": "*"}}},
                {"l": "⏳ Ще не перевірені", "f": {"ver": {"q": "ще не перевірена"}}}, *_SIGNS,
                {"l": "Перевірені +", "f": {"sign": {"q": "плюс"}, "ver": {"q": "*"}}},
                {"l": "Перевірені −", "f": {"sign": {"q": "мінус"}, "ver": {"q": "*"}}}]
COND = {"✅": "✅ без застережень", "⚠️": "⚠️ є застереження", "⛔": "⛔ є ризики", "ℹ️": "ℹ️ є примітки"}
VERIFIED = ("підтверджена", "розбіжність")
VENUES = {"polymarket": "Polymarket", "kalshi": "Kalshi", "deribit": "Deribit", "okx": "OKX", "bybit": "Bybit",
          "binance": "Binance"}


def _head(cols) -> str:
    return ("<tr>" + "".join(f"<th{' class=l' if k == 'txt' else ''} data-k={k} title='Сортувати'>{escape(x)}</th>"
                             for x, k in cols) + "<th></th></tr>")


def _settings_data(db) -> dict:
    """What the settings window needs: the settings in force, the defaults, the choices."""
    cfg = simcfg.config()
    return {"now": asdict(simcfg.load(db, cfg)), "def": asdict(simcfg.defaults(cfg)), "coins": list(cfg.coins),
            "types": [[t, NAMES[t]] for t in simcfg.TYPES], "bets": [[v, VENUES[v]] for v in simcfg.BETS],
            "options": [[v, VENUES[v]] for v in simcfg.OPTIONS]}


def _settings_bar(st: simcfg.Settings, coins: list[str]) -> str:
    def rng(lo, hi, unit):
        return f"{lo:g}–{hi:g}{unit}" if hi else f"від {lo:g}{unit}"

    chips = [("Типи", "усі" if len(st.types) == len(simcfg.TYPES) else ", ".join(NAMES[t] for t in st.types)),
             ("Термін", rng(st.days_min, st.days_max, " дн")),
             ("На угоду", f"${st.size:,.0f}" if st.size else "весь сигнал"),
             ("Монети", ", ".join(st.coins) if st.coins else f"усі {len(coins)}")]
    if st.cap_min or st.cap_max:
        chips.append(("Капітал сигналу", rng(st.cap_min, st.cap_max, " $")))
    for k, label, unit in (("profit_min", "Прибуток від", " $"), ("roi_min", "За строк від", " %"),
                           ("apr_min", "APR від", " %"), ("loss_max", "Збиток ризикових до", " $"),
                           ("max_open", "Угод одночасно до", ""), ("max_total", "Разом до", " $")):
        if getattr(st, k):
            chips.append((label, f"{getattr(st, k):,g}{unit}"))
    body = "".join(f"<span class=chip>{escape(a)}: <b>{escape(b)}</b></span>" for a, b in chips)
    state = "увімкнено" if st.on else "<span class=warn>вимкнено</span>"
    return (f"<div class=setbar><div class=t><b>Автовідкриття {state}</b><div class=chips>{body}</div>"
            "<div id=simwait class=warn hidden>⏳ Нові налаштування записано, чекають наступного скану (до ~5 хв).</div>"
            "</div><button class='btn go' onclick='simForm()'>⚙ Налаштувати</button></div>")


def _mirrors(db) -> list[dict]:
    run = storage.last_run(db)
    if not run:
        return []
    return [o for o in storage.run_opportunities(db, run["id"]) if o["strategy"] == "mirror_hedge"]


def _futures(db) -> list[dict]:
    run = storage.last_run(db)
    if not run:
        return []
    return [o for o in storage.run_opportunities(db, run["id"]) if o["strategy"] == "futures_hedge"]


def _futures_rows(fs: list[dict]) -> str:
    """YES + perpetual found by the last scan (the simulation opens all of them, once per deal)."""
    from . import scenarios  # noqa: PLC0415

    if not fs:
        return ("<p class=muted>Зараз немає: жодна ставка не оцінює рух дешевше за 85 % IV опціонів "
                "(або немає ф'ючерса на OKX). Сканер шукає щоскану.</p>")
    rows = []
    for o in fs:
        c = o["contract"]
        perp = next((lg for lg in o.get("legs", []) if lg.get("outcome") == "perp"), {})
        yes = o["cost_bet"] / o["n_contracts"] if o["n_contracts"] else 0.0
        side = "лонг" if perp.get("side") == "buy" else "шорт"
        detail = (f"<p><a href='{escape(safe_url(c.get('url')) or '#', quote=True)}' target=_blank rel=noopener>"
                  f"{escape(c['title'])}</a></p><p>Купити YES {o['n_contracts']:,.2f} × {yes:.3f} · {side} "
                  f"{escape(perp.get('instrument', ''))} {o['option_qty']:.6g} від {perp.get('limit_price', 0):,.6g} "
                  f"(маржа ${o.get('margin') or 0:,.2f}) · RR 1.0 при {o.get('recovery_level') or 0:,.6g}</p>"
                  f"{scenarios.html(o)}" + rules.html(rules.check(o))
                  + "".join(f"<p class=muted>{escape(x)}</p>" for x in o.get("notes", [])))
        bv, iv = o.get("bet_vol") or 0.0, o.get("option_iv") or 0.0
        rows.append(f"<tr class=row onclick='tg(this,event)'><td class=l><b>{escape(_name(o))}</b>"
                    f"<div class=sub>{escape(c['venue'])} · {escape(perp.get('instrument', ''))}</div></td>"
                    f"<td>{_ts(c['window_end'])}<div class=sub>{o['days']:.1f} дн</div></td>"
                    f"<td>{bv:.0%} / {iv:.0%}</td><td>${o['capital']:,.0f}</td>"
                    f"<td class=bad>{_usd(o['profit_not_touched'])}</td><td>{_usd(o['profit_touched'])}</td>"
                    f"<td class=tg>▸</td></tr><tr class=det hidden><td colspan=7><div class=detin>{detail}</div></td></tr>")
    head = ("<tr><th class=l>Угода</th><th>Дедлайн</th><th title='рух у ставці / IV опціонів'>Рух / IV</th>"
            "<th>Капітал з маржею</th><th>Ціна стоїть</th><th>Торкн.</th><th></th></tr>")
    return f"<div class=tbl><table>{head}{''.join(rows)}</table></div>"


def _mirror_rows(ms: list[dict]) -> str:
    """The risky mirror hedges found by the last scan ."""
    from . import scenarios  # noqa: PLC0415

    if not ms:
        return ("<p class=muted>Зараз немає: YES дорожчий за премію, яку дає проданий опціон на кожен $1 "
                "викупу. Сканер шукає щоскану.</p>")
    rows = []
    for o in ms:
        c, op = o["contract"], o.get("option") or {}
        yes = o["cost_bet"] / o["n_contracts"] if o["n_contracts"] else 0.0
        detail = (f"<p><a href='{escape(safe_url(c.get('url')) or '#', quote=True)}' target=_blank rel=noopener>"
                  f"{escape(c['title'])}</a></p><p>Купити YES {o['n_contracts']:,.2f} × {yes:.3f} · продати "
                  f"{escape(op.get('instrument', ''))} {o['option_qty']:g} монет за ${o['premium']:,.2f} · "
                  f"найгірший викуп ${o['buyback']:,.2f}/монета</p>{scenarios.html(o)}"
                  + rules.html(rules.check(o)) + "".join(f"<p class=muted>{escape(x)}</p>" for x in o.get("notes", [])))
        rows.append(f"<tr class=row onclick='tg(this,event)'><td class=l><b>{escape(_name(o))}</b>"
                    f"<div class=sub>{escape(c['venue'])} · {escape(op.get('instrument', ''))}</div></td>"
                    f"<td>{_ts(c['window_end'])}<div class=sub>{o['days']:.1f} дн</div></td>"
                    f"<td>${o['capital']:,.0f}</td><td class=good>{_usd(o['profit_not_touched'])}</td>"
                    f"<td>{_usd(o['profit_touched'])}</td><td>{o['apr']:.0%}</td><td class=tg>▸</td></tr>"
                    f"<tr class=det hidden><td colspan=7><div class=detin>{detail}</div></td></tr>")
    head = ("<tr><th class=l>Угода</th><th>Дедлайн</th><th>Капітал з маржею</th><th>Не торкн.</th>"
            "<th>Торкн. (гірше)</th><th>APR</th><th></th></tr>")
    return f"<div class=tbl><table>{head}{''.join(rows)}</table></div>"


# 21.12.2026: hedge first, full option cover, >= 2 % from the barrier, <= 2 per level, early-close slippage.
# Positions opened before follow the old rules: their results are shown apart.
RULES_SINCE = "2026-12-21T16:17:00+00:00"   # the first scan with hedge first, 93 % cover, 2 % distance


def _eras(rows) -> str:
    """Closed results before and after the rule changes of RULES_SINCE, one line each."""
    out = []
    for name, part in (("до виправлень 21.12", [r for r in rows if r["opened"] < RULES_SINCE]),
                       ("після виправлень", [r for r in rows if r["opened"] >= RULES_SINCE])):
        s = summary(part) if part else None
        if not s or not s["closed"]:
            out.append(f"<b>{name}</b>: закритих ще немає" + (f", відкрито {s['open']}" if s else ""))
            continue
        out.append(f"<b>{name}</b>: закрито {s['closed']}, в плюсі {s['wins']}, "
                   f"<span class={_cls(s['pnl'])}>{_usd(s['pnl'])}</span> (план {_usd(s['plan_closed'])}), "
                   f"торкнулось {s['touched']}")
    return "<p class=muted>" + " · ".join(out) + "</p>"


def page(db, now: datetime | None = None) -> str:
    from .export import CSS, FONTS, JS, _more, _paper_rows, _paper_stats  # noqa: PLC0415 - export imports this module

    now = now or datetime.now(UTC)
    rows = storage.sim_positions(db, 1000)
    s = summary(rows)
    run = storage.last_run(db)
    spots = json.loads(run["spots"] or "{}") if run else {}
    live = [r for r in rows if r["status"] in ("open", "pending")]
    done = [r for r in rows if r["status"] not in ("open", "pending")]
    roi = s["pnl"] / s["cap_closed"] if s["cap_closed"] else None
    ms = _mirrors(db)
    fs = _futures(db)
    plans = {r["id"]: json.loads(r["plan"]) for r in rows}
    curve = _curve(equity(rows, plans))
    bc = "".join(f"<tr><td class=l>{escape(k)}</td><td>{x['n']}</td><td>{x['wins']}</td>"
                 f"<td class={_cls(x['pnl'])}>{_usd(x['pnl'])}</td>"
                 f"<td>{(x['pnl'] / x['cap'] if x['cap'] else 0):+.2%}</td></tr>" for k, x in by_coin(rows, plans).items())
    bc = (f"<h3>За монетами (закриті)</h3><div class=tbl><table><tr><th class=l>Монета</th><th>Угод</th>"
          f"<th>В плюсі</th><th>Результат</th><th>На капітал</th></tr>{bc}</table></div>") if bc else ""

    def kpi(label, v, cls=""):
        return f"<div class=kpi><div class=l>{label}</div><div class='v {cls}'>{v}</div></div>"

    kpis = ("<div class=kpis>" + kpi("Відкрито", f"{s['open']}" + (f" <small>({s['pending']} лімітів)</small>"
                                                                        if s["pending"] else ""))
            + kpi("Капітал у грі", f"${s['capital']:,.0f}") + kpi("Зараз (оцінка)", _usd(s["mtm"]), _cls(s["mtm"]))
            + kpi("План відкритих", _usd(s["plan_open"]), "good") + "</div><div class=kpis>"
            + kpi("Закрито", f"{s['closed']}" + (f" <small>· {s['wins']} в плюсі</small>" if s["closed"] else ""))
            + kpi("Результат", _usd(s["pnl"]) if s["closed"] else "—", _cls(s["pnl"]))
            + kpi("План закритих", _usd(s["plan_closed"]) if s["closed"] else "—")
            + kpi("На капітал", f"{roi:+.2%}" if roi is not None else "—", _cls(roi)) + "</div>")
    ver = (f"<p class=muted>Перевірено розрахунків: {s['verified']} з {s['closed']}; підтверджено {s['agree']}, "
           f"розбіжностей {s['mismatch']}. Закрито достроково {s['early']} (вигідніше за план). "
           f"Торкнулось {s['touched']}, скасовано (ліміти не виконались) "
           f"{s['cancelled']}."
           + (f" <b>Недійсних (помилка даних, поза статистикою): {s['invalid']}.</b>" if s["invalid"] else "")
           + "</p>" + _eras(rows))
    by = "".join(f"<tr><td class=l>{escape(NAMES.get(k, k))}</td><td>{x['n']}</td><td>{x['wins']}</td>"
                 f"<td class={_cls(x['pnl'])}>{_usd(x['pnl'])}</td><td>{_usd(x['plan'])}</td>"
                 f"<td>{(x['pnl'] / x['cap'] if x['cap'] else 0):+.2%}</td></tr>" for k, x in s["by"].items())
    by = (f"<h3>За стратегіями (закриті)</h3><div class=tbl><table><tr><th class=l>Стратегія</th><th>Угод</th>"
          f"<th>В плюсі</th><th>Результат</th><th>План</th><th>На капітал</th></tr>{by}</table></div>") if by else ""

    def table(tid, cols, rs, empty):
        if not rs:
            return f"<p class=muted>{empty}</p>"
        return (f"<div class=fbox id=f-{tid}></div><div class=tbl id=t-{tid}><table class=pos>{_head(cols)}"
                f"{''.join(_row(r, now, spots, db) for r in rs)}</table></div>")

    from .trade import BRANCH, GH_JS, MODAL_CSS, REPO  # noqa: PLC0415 - trade imports modules that import this one

    sd = _settings_data(db)
    st = simcfg.load(db, simcfg.config())

    def cols(fs):
        return [{"k": k, "l": label, "t": t} for k, label, t in fs]

    blob = json.dumps({"repo": REPO, "branch": BRANCH, "settings": sd,
                       "applied": [a["id"] for a in storage.applied_rows(db)],
                       "cols": {"open": cols(OPEN_FILTERS), "closed": cols(CLOSED_FILTERS)},
                       "chips": {"open": OPEN_CHIPS, "closed": CLOSED_CHIPS}},
                      ensure_ascii=False).replace("</", "<\\/")

    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Симуляція · Crypto arb</title>
{FONTS}<style>{CSS}{nav.CSS}{audit.CSS}{MODAL_CSS}{simui.CSS}</style><script>{JS}{nav.JS}</script></head><body>
{nav.bar("sim", nav.counts(db))}{nav.sections([("sec-open", "Відкриті", len(live)), ("sec-closed", "Закриті", len(done)), ("sec-mirror", "Дзеркальний хедж ⚠️", len(ms)), ("sec-futures", "Ставка + ф'ючерс ⚠️", len(fs))])}
<main><div id=toast></div><h2 class=ptitle>Автовідкриття · симуляція угод</h2>
<p class=muted>Скринер сам «заходить» у кожну нову угоду, яка підходить під налаштування нижче, за цінами скану — і веде її до
розрахунку. Після закриття перевіряє: як розрахувала біржа, чи збігається це з
незалежною ціною монети, за скільки розрахувались опціони, і перераховує P&amp;L з фактів. Якщо продати обидві
ноги зараз (за bid скану, мінус комісії виходу) вигідніше за гарантований план — закриває достроково.
Нічого не купується.</p>
{_settings_bar(st, sd['coins'])}{kpis}{ver}{curve}{by}{bc}
<section id=sec-open class=wide><h2>Відкриті <span class=n>{len(live)}</span></h2>{table("open", OPEN_COLS, live, "Зараз немає відкритих симуляцій.")}</section>
<section id=sec-closed class=wide><h2>Закриті <span class=n>{len(done)}</span></h2>{table("closed", CLOSED_COLS, done, "Ще жодна не закрилась.")}</section>
<section id=sec-mirror><h2>Дзеркальний хедж ⚠️ <span class=n>{len(ms)}</span></h2>
<p class=muted>YES на торкання + проданий опціон за рівнем. <b>Ризиковий, не арбітраж:</b> при торканні опціон
викуповується за ринком, план рахує найгірший викуп (торкання зараз, IV ×1.25). Тільки симуляція — у канал і на
вкладку «Угоди» не потрапляє.</p>{_mirror_rows(ms)}</section>
<section id=sec-futures><h2>Ставка + ф'ючерс ⚠️ <span class=n>{len(fs)}</span></h2>
<p class=muted>Класичний хедж (як «Тест ціни» у Crypovo): YES на торкання + безстроковий ф'ючерс OKX у бік рівня,
розмір такий, щоб при торканні виплата ставки покрила збиток ф'ючерса. <b>Не арбітраж:</b> якщо ціна стоїть — ставка
згоряє. Заробляє, коли ціна йде від рівня: при RR 1.0 (ф'ючерс окупив ставку) ф'ючерс закривається, ставка
продається. Відкривається, лише коли ставка оцінює рух дешевше за 85 % IV опціонів. Фандинг рахується щоскану.
Тільки симуляція.</p>{_futures_rows(fs)}</section>
{_more("Paper-позиції сканера (усі сигнали)", _paper_stats(db) + _paper_rows(db))}
<p class=foot>Згенеровано {now:%d.%m.%Y %H:%M} UTC. Симуляція, не торгівля. Рішення і виконання — вручну.</p>
</main><div id=modal hidden></div><script id=simdata type=application/json>{blob}</script>
<script>{simui.JS.replace('/*GH*/', GH_JS)}</script></body></html>"""


def write(db, out_dir: Path, now: datetime | None = None) -> None:
    (Path(out_dir) / "sim.html").write_text(page(db, now), encoding="utf-8")
