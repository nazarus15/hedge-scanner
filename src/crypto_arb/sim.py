"""Simulation: the scanner "enters" every profitable deal whose bet window ends soon, at the signal's
size, and follows it to the settlement — to see how the deals really work out. Paper only: no orders.

Positions are paper_positions with source 'sim'; the paper monitor moves them, verify.py checks how
each settled. This module opens them and renders the page site/arb/sim.html.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from . import audit, nav, rules, storage
from .execution import plan_of

STATUS = {"open": "відкрита", "pending": "чекає лімітів", "touched": "торкнулось", "not_touched": "не торкнулось",
          "closed": "розраховано", "cancelled": "скасовано",
          "early": "закрито достроково", "invalid": "⛔ недійсна (помилка даних)"}
NAMES = {"reverse_hedge": "Зворотний хедж", "cross_venue": "Між майданчиками", "ladder": "Драбина",
         "digital_spread": "Ставка проти спреду", "mirror_hedge": "Дзеркальний хедж ⚠️"}


def days_left(o, now: datetime) -> float:
    return (o.contract.window_end - now).total_seconds() / 86400.0


def open_all(db, deals: list, now: datetime, max_days: float = 7.0, capital: float = 0.0) -> list[int]:
    """Open a simulated position for each new profitable deal that settles within `max_days`."""
    out = []
    for o in deals:
        left = days_left(o, now)
        if left <= 0 or left > max_days or o.min_profit <= 0 or storage.ever_position(db, o.key, "sim"):
            continue
        plan = plan_of(o, capital or o.capital)
        status = "open" if all(plan["filled"].values()) else "pending"
        out.append(storage.insert_position(db, o.key, plan, now, status, source="sim"))
    return out


def value(r) -> float | None:
    return r["mtm"] if r["status"] in ("open", "pending") else r["pnl"]


def summary(rows) -> dict:
    live = [r for r in rows if r["status"] in ("open", "pending")]
    plans = {r["id"]: json.loads(r["plan"]) for r in rows}
    bad = [r for r in rows if audit.invalid(plans[r["id"]])]          # deals that never existed: no totals
    rows = [r for r in rows if not audit.invalid(plans[r["id"]])]
    done = [r for r in rows if r["status"] in ("touched", "not_touched", "closed", "early")]
    ver = [json.loads(r["verify"]) for r in done if r["verify"]]
    by: dict[str, dict] = {}
    for r in done:
        s = by.setdefault(plans[r["id"]]["strategy"], {"n": 0, "pnl": 0.0, "plan": 0.0, "wins": 0, "cap": 0.0})
        s["n"] += 1
        s["pnl"] += r["pnl"] or 0.0
        s["plan"] += plans[r["id"]].get("min_profit") or 0.0
        s["wins"] += (r["pnl"] or 0.0) > 0
        s["cap"] += plans[r["id"]]["capital"]
    return {
        "open": len(live), "pending": sum(r["status"] == "pending" for r in live),
        "capital": sum(plans[r["id"]]["capital"] for r in live), "mtm": sum(r["mtm"] or 0.0 for r in live),
        "plan_open": sum(plans[r["id"]].get("min_profit") or 0.0 for r in live),
        "closed": len(done), "pnl": sum(r["pnl"] or 0.0 for r in done),
        "plan_closed": sum(plans[r["id"]].get("min_profit") or 0.0 for r in done),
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
    ver = escape(v["verdict"]) if v else ("—" if r["status"] in ("open", "pending", "cancelled") else "⏳")
    events = "".join(f"<li>{_ts(e['ts'])} {escape(e['event'])}</li>" for e in json.loads(r["events"] or "[]"))
    second = (p.get("option") or {}).get("instrument") or (p.get("other") or {}).get("title", "")
    detail = (f"<p><a class=open href='trade.html#/p/{r['id']}'>Відкрити сторінку угоди #{r['id']} →</a></p>"
              f"<p><a href='{escape(c.get('url', ''), quote=True)}' target=_blank rel=noopener>"
              f"{escape(c['title'])}</a> · {escape(second)}</p>"
              f"<p class=muted>Капітал ${p['capital']:,.2f} · не торкн. {_usd(p['profit_not_touched'])} · "
              f"торкн. {_usd(p['profit_touched'])} · гарантовано {_usd(p.get('min_profit'))}</p>"
              + (audit.html(audit.report(r, p, storage.get_marks(db, r["id"]) if db else [], v))
                 if r["status"] not in ("open", "pending", "cancelled") else "")
              + (_verify_html(v) if r["status"] not in ("open", "pending", "cancelled") else "")
              + f"<h4>Умови угоди {sm['icon']} <small class=muted>{sm['risk']} ризиків, {sm['warn']} застережень"
              f"</small></h4>{rules.html(checks)}"
              + (f"<h4>Історія</h4><ul>{events}</ul>" if events else ""))
    return (f"<tr class=row onclick='tg(this,event)'><td>#{r['id']}</td><td class=l><b>{escape(_name(p))}</b>"
            f"<div class=sub>{escape(NAMES.get(p['strategy'], p['strategy']))} · {escape(c['venue'])}</div></td>"
            f"<td>{_ts(r['opened'])}</td><td>{_ts(c['window_end'])}"
            f"<div class=sub>{'' if left <= 0 else f'{left:.1f} дн'}</div></td>"
            f"<td>{escape(STATUS['invalid'] if audit.invalid(p) else STATUS.get(r['status'], r['status']))}</td><td>${p['capital']:,.0f}</td>"
            f"<td class=good>{_usd(p.get('min_profit'))}</td><td class={_cls(val)}>{_usd(val)}</td>"
            f"<td>{sm['icon']}</td><td>{ver}</td><td class=tg>▸</td></tr>"
            f"<tr class=det hidden><td colspan=11>{detail}</td></tr>")


HEAD = ("<tr><th>#</th><th class=l>Угода</th><th>Відкрито</th><th>Дедлайн</th><th>Статус</th><th>Капітал</th>"
        "<th>План</th><th>P&L / зараз</th><th title='перевірка умов'>Умови</th><th>Перевірка</th><th></th></tr>")


def _mirrors(db) -> list[dict]:
    run = storage.last_run(db)
    if not run:
        return []
    return [o for o in storage.run_opportunities(db, run["id"]) if o["strategy"] == "mirror_hedge"]


def _mirror_rows(ms: list[dict]) -> str:
    """The risky mirror hedges found by the last scan (the simulation opens those ending within max_days)."""
    from . import scenarios  # noqa: PLC0415

    if not ms:
        return ("<p class=muted>Зараз немає: YES дорожчий за премію, яку дає проданий опціон на кожен $1 "
                "викупу. Сканер шукає щоскану.</p>")
    rows = []
    for o in ms:
        c, op = o["contract"], o.get("option") or {}
        yes = o["cost_bet"] / o["n_contracts"] if o["n_contracts"] else 0.0
        detail = (f"<p><a href='{escape(c.get('url', ''), quote=True)}' target=_blank rel=noopener>"
                  f"{escape(c['title'])}</a></p><p>Купити YES {o['n_contracts']:,.2f} × {yes:.3f} · продати "
                  f"{escape(op.get('instrument', ''))} {o['option_qty']:g} монет за ${o['premium']:,.2f} · "
                  f"найгірший викуп ${o['buyback']:,.2f}/монета</p>{scenarios.html(o)}"
                  + rules.html(rules.check(o)) + "".join(f"<p class=muted>{escape(x)}</p>" for x in o.get("notes", [])))
        rows.append(f"<tr class=row onclick='tg(this,event)'><td class=l><b>{escape(_name(o))}</b>"
                    f"<div class=sub>{escape(c['venue'])} · {escape(op.get('instrument', ''))}</div></td>"
                    f"<td>{_ts(c['window_end'])}<div class=sub>{o['days']:.1f} дн</div></td>"
                    f"<td>${o['capital']:,.0f}</td><td class=good>{_usd(o['profit_not_touched'])}</td>"
                    f"<td>{_usd(o['profit_touched'])}</td><td>{o['apr']:.0%}</td><td class=tg>▸</td></tr>"
                    f"<tr class=det hidden><td colspan=7>{detail}</td></tr>")
    head = ("<tr><th class=l>Угода</th><th>Дедлайн</th><th>Капітал з маржею</th><th>Не торкн.</th>"
            "<th>Торкн. (гірше)</th><th>APR</th><th></th></tr>")
    return f"<div class=tbl><table>{head}{''.join(rows)}</table></div>"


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
           + "</p>")
    by = "".join(f"<tr><td class=l>{escape(NAMES.get(k, k))}</td><td>{x['n']}</td><td>{x['wins']}</td>"
                 f"<td class={_cls(x['pnl'])}>{_usd(x['pnl'])}</td><td>{_usd(x['plan'])}</td>"
                 f"<td>{(x['pnl'] / x['cap'] if x['cap'] else 0):+.2%}</td></tr>" for k, x in s["by"].items())
    by = (f"<h3>За стратегіями (закриті)</h3><div class=tbl><table><tr><th class=l>Стратегія</th><th>Угод</th>"
          f"<th>В плюсі</th><th>Результат</th><th>План</th><th>На капітал</th></tr>{by}</table></div>") if by else ""

    def table(rs, empty):
        if not rs:
            return f"<p class=muted>{empty}</p>"
        return f"<div class=tbl><table>{HEAD}{''.join(_row(r, now, spots, db) for r in rs)}</table></div>"

    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Симуляція · Crypto arb</title>
{FONTS}<style>{CSS}{nav.CSS}{audit.CSS}</style><script>{JS}{nav.JS}</script></head><body>
{nav.bar("sim", nav.counts(db))}{nav.sections([("sec-open", "Відкриті", len(live)), ("sec-closed", "Закриті", len(done)), ("sec-mirror", "Дзеркальний хедж ⚠️", len(ms))])}
<main><h2 class=ptitle>Автовідкриття · симуляція угод до 7 днів</h2>
<p class=muted>Скринер сам «заходить» у кожну вигідну угоду з дедлайном до 7 днів — на повний обсяг сигналу,
за цінами скану — і веде її до розрахунку. Після закриття перевіряє: як розрахувала біржа, чи збігається це з
незалежною ціною монети, за скільки розрахувались опціони, і перераховує P&amp;L з фактів. Якщо продати обидві
ноги зараз (за bid скану, мінус комісії виходу) вигідніше за гарантований план — закриває достроково.
Нічого не купується.</p>
{kpis}{ver}{by}
<section id=sec-open><h2>Відкриті <span class=n>{len(live)}</span></h2>{table(live, "Зараз немає відкритих симуляцій.")}</section>
<section id=sec-closed><h2>Закриті <span class=n>{len(done)}</span></h2>{table(done, "Ще жодна не закрилась.")}</section>
<section id=sec-mirror><h2>Дзеркальний хедж ⚠️ <span class=n>{len(ms)}</span></h2>
<p class=muted>YES на торкання + проданий опціон за рівнем. <b>Ризиковий, не арбітраж:</b> при торканні опціон
викуповується за ринком, план рахує найгірший викуп (торкання зараз, IV ×1.25). Тільки симуляція — у канал і на
вкладку «Угоди» не потрапляє; симуляція відкриває ті, що закінчуються за 7 днів.</p>{_mirror_rows(ms)}</section>
{_more("Paper-позиції сканера (усі сигнали)", _paper_stats(db) + _paper_rows(db))}
<p class=foot>Згенеровано {now:%d.%m.%Y %H:%M} UTC. Симуляція, не торгівля. Рішення і виконання — вручну.</p>
</main></body></html>"""


def write(db, out_dir: Path, now: datetime | None = None) -> None:
    (Path(out_dir) / "sim.html").write_text(page(db, now), encoding="utf-8")
