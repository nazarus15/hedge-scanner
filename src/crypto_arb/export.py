"""Static page site/arb/index.html from data/arb.db (no JS framework, renders on GitHub Pages)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from . import storage

CSS = """tr.hl td{background:#1f3a5f}

body{font:14px/1.45 system-ui,sans-serif;margin:0;padding:16px;background:#0f1115;color:#e6e6e6}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px;color:#9cc4ff}
a{color:#7fb2ff}small,.muted{color:#8a8f98}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:4px 8px;border-bottom:1px solid #262a33;text-align:right;white-space:nowrap}
th{color:#9aa3ad;font-weight:600;position:sticky;top:0;background:#0f1115}
td.l,th.l{text-align:left;white-space:normal}
.good{color:#59d38b}.bad{color:#ff7a7a}.warn{color:#ffd166}
.box{overflow-x:auto;border:1px solid #262a33;border-radius:8px;padding:4px}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;background:#1d2230;margin:2px}
details{margin:4px 0}
tr.row{cursor:pointer}tr.row:hover td{background:#161a22}tr.row td.tg{color:#7fb2ff;width:1%}
tr.row.open td.tg{transform:rotate(90deg)}
tr.det>td{background:#12151c;padding:10px 12px;text-align:left;white-space:normal}
.books{display:flex;flex-wrap:wrap;gap:12px;margin-top:8px}
.book{flex:1 1 300px;min-width:260px;border:1px solid #262a33;border-radius:6px;padding:6px}
.book h4{margin:0 0 4px;font-size:13px;color:#cfd6df;font-weight:600}
.book table{font-size:12px}.book td,.book th{padding:2px 6px;position:static}
tr.take td{background:#14301f}tr.ours td{background:#13284a;color:#9cc4ff;font-weight:600}tr.part td{background:#2a2a14}
.plan td,.plan th{padding:2px 6px;font-size:12px}
"""

JS = """
function tg(r,e){if(e&&e.target.closest('a'))return;const d=r.nextElementSibling;d.hidden=!d.hidden;
r.classList.toggle('open')}
addEventListener('DOMContentLoaded',()=>{const r=location.hash&&document.getElementById(location.hash.slice(1));
if(r){tg(r);r.scrollIntoView({block:'center'});r.classList.add('hl')}});
"""


def _f(x, fmt="{:,.2f}", dash="—"):
    return dash if x is None else fmt.format(x)


def _cls(x):
    return "good" if (x or 0) > 0 else "bad"


def _ts(s: str) -> str:
    return datetime.fromisoformat(s).strftime("%d.%m %H:%M")


def _date(s: str) -> str:
    """Deadline: day and month, with the year when it is not this year's."""
    d = datetime.fromisoformat(s)
    return d.strftime("%d.%m %H:%M") if d.year == datetime.now(UTC).year else d.strftime("%d.%m.%Y")


FAMILY_UA = {"daily": "денна", "weekly": "тижнева", "monthly": "місячна", "yearly": "річна", "dated": "до дати"}


def _alive(o: dict) -> str:
    """'тримається N хв' since the first scan of the current streak."""
    if not o.get("since"):
        return ""
    m = (datetime.now(UTC) - datetime.fromisoformat(o["since"])).total_seconds() / 60.0
    return f" · тримається {m / 60:.1f} год" if m >= 120 else f" · тримається {m:.0f} хв"


def _exec(o: dict) -> str:
    """Badge: how this deal is bought (limit / limit + market / market)."""
    le = o.get("leg_exec") or {}
    if o.get("execution") != "maker":
        return "<span class=muted>маркет</span>"
    return "<span class=good>ліміт</span>" if set(le.values()) <= {"limit"} else "<span>ліміт+маркет</span>"


def _usd0(x: float) -> str:
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def _book(title: str, levels: list, take: float | None, price_fmt: str, size_fmt: str, note: str = "",
          ours: float | None = None, ours_size: float | None = None) -> str:
    """One order book side with volumes in units and in USD (price x size; prices are USD per unit).
    Rows our order would fill are highlighted (green: whole level, yellow: part);
    ours: our resting limit (bids, best first) shown as its own row at its place in the queue."""
    if not levels and ours is None:
        return f"<div class=book><h4>{escape(title)}</h4><p class=muted>порожньо / немає даних</p></div>"
    left, rows, cum, cum_usd, took_usd = take or 0.0, [], 0.0, 0.0, 0.0
    mine = (f"<tr class=ours><td>{price_fmt.format(ours)}</td><td>{size_fmt.format(ours_size or 0)}</td>"
            f"<td>{_usd0(ours * (ours_size or 0))}</td><td colspan=3>◀ наш ліміт</td></tr>"
            if ours is not None else "")
    for price, size in levels:
        if mine and price < ours - 1e-12:
            rows.append(mine)
            mine = ""
        got = min(size, left) if left > 1e-12 else 0.0
        left -= got
        cum += size
        cum_usd += price * size
        took_usd += price * got
        cls = "take" if got and got >= size - 1e-9 else ("part" if got else "")
        rows.append(f"<tr class='{cls}'><td>{price_fmt.format(price)}</td><td>{size_fmt.format(size)}</td>"
                    f"<td>{_usd0(price * size)}</td><td>{size_fmt.format(cum)}</td><td>{_usd0(cum_usd)}</td>"
                    f"<td>{f'{size_fmt.format(got)} · {_usd0(price * got)}' if got else ''}</td></tr>")
    if mine:
        rows.append(mine)
    tail = f"<p class=warn>Стакан тонший за угоду: бракує {size_fmt.format(left)}</p>" if left > 1e-9 else ""
    total = f"<small>Разом у показаних рівнях: {size_fmt.format(cum)} = {_usd0(cum_usd)}" + \
        (f" · угода бере {_usd0(took_usd)}" if took_usd else "") + "</small>"
    head = ("<tr><th>Ціна</th><th>Обсяг</th><th>Обсяг $</th><th>Наростом</th><th>Наростом $</th>"
            f"<th>{'Беремо' if take is not None else ''}</th></tr>")
    return (f"<div class=book><h4>{escape(title)}</h4>{f'<small>{escape(note)}</small>' if note else ''}"
            f"<table>{head}{''.join(rows)}</table>{total}{tail}</div>")


def _plan(o: dict) -> str:
    legs = "".join(
        f"<tr><td class=l>{escape(lg['venue'])}</td><td class=l>{escape(lg['instrument'][:40])}</td>"
        f"<td>{escape(lg['side'])} {escape(lg['outcome'])}</td><td>{lg['qty']:,.4g}</td>"
        f"<td>{lg['limit_price']:.6g}</td><td>{_f(lg['est_cost_usd'], '${:,.2f}')}</td>"
        f"<td>{_f(lg['est_fee_usd'], '${:,.2f}')}</td></tr>" for lg in o["legs"])
    exits = "".join(f"<li><b>{escape(e['trigger'])}</b>: {escape(e['detail'] or e['action'])}</li>"
                    for e in o.get("exits", []))
    notes = "".join(f"<li>{escape(n)}</li>" for n in o.get("notes", []))
    return ("<table class=plan><tr><th class=l>Майданчик</th><th class=l>Інструмент</th><th>Дія</th>"
            "<th>К-сть</th><th>Ліміт</th><th>Вартість</th><th>Комісія</th></tr>" + legs + "</table>"
            + (f"<ul>{exits}</ul>" if exits else "") + (f"<ul class=muted>{notes}</ul>" if notes else ""))


def _taker_ref(o: dict) -> str:
    t = o.get("taker_ref")
    if o.get("execution") != "maker":
        return ""
    if not t:
        return "<p class=muted>Маркетом (з продавців стакана) ця угода не прибуткова — лише лімітами.</p>"
    return (f"<p class=muted>Для порівняння, маркетом: капітал ${t['capital']:,.0f}, мін. "
            f"<span class={_cls(t['min_profit'])}>${t['min_profit']:,.2f}</span>, APR {t['apr']:.0%}.</p>")


def _hedge_detail(o: dict) -> str:
    c, op = o["contract"], o["option"] or {}
    bid = op.get("bid")
    le = o.get("leg_exec") or {}
    maker = o.get("execution") == "maker" and le.get("bet", "limit") == "limit"
    lim_no = o["cost_bet"] / o["n_contracts"]
    lim_opt = o["cost_option"] / o["option_qty"] if o["option_qty"] else None
    opt_note = (f"найкращий bid {_f(bid, '${:,.2f}')} · ask {_f(op.get('ask'), '${:,.2f}')} · "
                f"IV {_f(op.get('mark_iv'), '{:.0%}')} · мін. лот {op.get('min_qty', '')} · ціни в $ за 1 {o['coin']}")
    if o.get("execution") == "maker" and le.get("opt", "limit") == "limit":
        opt_note = f"наш ліміт ${lim_opt:,.2f} · " + opt_note
    return _plan(o) + _taker_ref(o) + "<div class=books>" + "".join([
        _book(f"NO {c['venue']} — продавці" + ("" if maker else " (ми купуємо)"), o.get("book_bet", []),
              None if maker else o["n_contracts"], "{:.3f}", "{:,.2f}", "ціна за контракт, $1 виплата"),
        _book(f"NO {c['venue']} — покупці" + (" (тут стоїть наш ліміт)" if maker else " (вихід зі ставки)"),
              o.get("book_bet_bids", []), None, "{:.3f}", "{:,.2f}",
              ours=lim_no if maker else None, ours_size=o["n_contracts"]),
        _book(f"{op.get('venue', '')} {op.get('instrument', '')} — продавці" + ("" if maker else " (ми купуємо)"),
              o.get("book_opt", []), None if maker else o["option_qty"], "${:,.2f}", "{:,.4g}", opt_note),
    ]) + "</div>" + _ladder(o, maker) + _alternatives(o)


def _ladder(o: dict, maker: bool = False) -> str:
    """Every profitable step of the walk: where the edge comes from and where it ends."""
    lad = o.get("ladder") or []
    if not lad:
        return ""
    rows = "".join(
        f"<tr><td>{i}</td><td>{p_no:.3f}</td><td>${p_opt:,.2f}</td><td>{dn:,.2f}</td>"
        f"<td class={_cls(edge)}>{edge:+.4f}</td><td>{cum_n:,.2f}</td><td class={_cls(cum_p)}>${cum_p:,.2f}</td></tr>"
        for i, (p_no, p_opt, dn, edge, cum_n, cum_p) in enumerate(lad, 1))
    title = ("Якщо брати маркетом — прибуткові рівні продавців" if maker else "Усі прибуткові рівні стакана")
    return (f"<h4>{title} (по кроках, до округлення лотів, без комісії продажу і haircut)</h4>"
            "<table class=plan><tr><th>#</th><th>NO</th><th>Опціон</th><th>Контрактів</th><th>Перевага/контр.</th>"
            f"<th>Наростом</th><th>Прибуток наростом</th></tr>{rows}</table>")


def _alternatives(o: dict) -> str:
    alts = o.get("alternatives") or []
    out = ""
    if alts:
        rows = "".join(
            f"<tr><td class=l>{escape(a['venue'])} {escape(a['instrument'])}</td><td>{a['n']:,.2f}</td>"
            f"<td>{a['q']:,.4g}</td><td>${a['capital']:,.0f}</td><td class={_cls(a['min_profit'])}>"
            f"${a['min_profit']:,.2f}</td><td class={_cls(a['apr'])}>{a['apr']:.0%}</td>"
            f"<td>{_f(a['uncovered_days'] or None, '{:.1f} дн')}</td></tr>" for a in alts)
        out += ("<h4>Інші прибуткові опціони для цієї ставки (альтернативи: стакан NO спільний, не сумуються)</h4>"
                "<table class=plan><tr><th class=l>Опціон</th><th>NO</th><th>Опціон, монет</th><th>Капітал</th>"
                f"<th>Мін.</th><th>APR</th><th>Без покриття</th></tr>{rows}</table>")
    cb = o.get("combined")
    if cb:
        legs = "".join(f"<li>{escape(lg['venue'])} {escape(lg['instrument'])}: {lg['q']:,.4g} монет, "
                       f"${lg['cost']:,.2f} + ${lg['fee']:,.2f}</li>" for lg in cb["legs"])
        out += (f"<h4>Усі прибуткові рівні всіх опціонів разом</h4><p>NO {cb['n']:,.2f} контрактів · капітал "
                f"${cb['capital']:,.0f} · не торкн. <span class={_cls(cb['a'])}>${cb['a']:,.2f}</span> · торкн. "
                f"<span class={_cls(cb['b'])}>${cb['b']:,.2f}</span> · мін. <b class={_cls(cb['min_profit'])}>"
                f"${cb['min_profit']:,.2f}</b> · APR {cb['apr']:.0%}</p><ul>{legs}</ul>"
                "<p class=muted>Оцінка до округлення лотів; кожна частка NO захищена своїм опціоном. "
                "Різні експірації — дивись вікно без покриття кожного.</p>")
    return out


def _cross_detail(o: dict) -> str:
    c, oc = o["contract"], o["other_contract"]
    if o.get("execution") == "maker":
        n = o["n_contracts"]
        return _plan(o) + _taker_ref(o) + "<div class=books>" + "".join([
            _book(f"YES {c['venue']} — продавці", o.get("book_bet", []), None, "{:.3f}", "{:,.0f}",
                  f"наш ліміт YES {o['cost_bet'] / n:.3f}"),
            _book(f"NO {oc['venue']} — продавці", o.get("book_opt", []), None, "{:.3f}", "{:,.0f}",
                  f"наш ліміт NO {o['cost_option'] / n:.3f}"),
        ]) + "</div>"
    return _plan(o) + "<div class=books>" + "".join([
        _book(f"YES {c['venue']} — продавці", o.get("book_bet", []), o["n_contracts"], "{:.3f}", "{:,.0f}"),
        _book(f"NO {oc['venue']} — продавці", o.get("book_opt", []), o["n_contracts"], "{:.3f}", "{:,.0f}"),
    ]) + "</div>"


def _row(cells: str, detail: str, ncols: int, anchor: str = "") -> str:
    rid = f" id={escape(anchor)}" if anchor else ""
    return (f"<tr class=row{rid} onclick='tg(this,event)'>{cells}<td class=tg>▸</td></tr>"
            f"<tr class=det hidden><td colspan={ncols + 1}>{detail}</td></tr>")


def _hedge_rows(opps: list[dict]) -> str:
    rows = []
    for o in opps:
        c, op = o["contract"], o["option"] or {}
        arrow = "↓" if c["kind"] == "touch_down" else "↑"
        unc = (f"<span class=warn>{o['uncovered_days']:.1f} дн / {o['uncovered_prob']:.1%}</span>"
               if o["uncovered_days"] > 0 else "—")
        rows.append(_row(
            f"<td class=l><b>{escape(o['coin'])} {arrow}{c['level']:,.6g}</b><br>"
            f"<a href='{escape(c['url'])}' target=_blank>{escape(c['venue'])}</a> "
            f"<small>{FAMILY_UA.get(c['family'], escape(c['family']))} до {_date(c['window_end'])} · "
            f"{_exec(o)}{_alive(o)}</small></td>"
            f"<td>{_f(1 - (o['cost_bet'] / o['n_contracts']), '{:.3f}')}</td>"
            f"<td class=l>{escape(op.get('venue', ''))} {escape(op.get('instrument', ''))}<br>"
            f"<small>IV {_f(o['option_iv'], '{:.0%}')} · σ ставки {_f(o['bet_vol'], '{:.0%}')}</small></td>"
            f"<td>{_f(o['capital'], '${:,.0f}')}</td>"
            f"<td class={_cls(o['profit_not_touched'])}>{_f(o['profit_not_touched'], '${:,.2f}')}</td>"
            f"<td class={_cls(o['profit_touched'])}>{_f(o['profit_touched'], '${:,.2f}')}</td>"
            f"<td>{unc}</td>"
            f"<td class={_cls(o['min_profit'])}><b>{_f(o['min_profit'], '${:,.2f}')}</b></td>"
            f"<td class={_cls(o['apr'])}><b>{_f(o['apr'], '{:.0%}')}</b></td>"
            f"<td>{_f(o['days'], '{:.1f}')}</td>"
            f"<td>{_f(o['recovery_level'], '{:,.6g}')}<br><small>{_f(o['recovery_buffer'], '{:+.2%}')}</small></td>",
            _hedge_detail(o), 11, o.get("anchor", "")))
    head = ("<tr><th class=l>Контракт</th><th>YES</th><th class=l>Опціон</th><th>Капітал</th>"
            "<th>Не торкн.</th><th>Торкн.</th><th>Без покриття</th><th>Мін.</th><th>APR</th><th>Дн.</th>"
            "<th>H*</th><th class=l></th></tr>")
    return f"<div class=box><table>{head}{''.join(rows)}</table></div>" if rows else "<p class=muted>Немає.</p>"


def _cross_rows(opps: list[dict]) -> str:
    rows = []
    for o in opps:
        c, oc = o["contract"], o["other_contract"]
        arrow = "↓" if c["kind"] == "touch_down" else "↑"
        risky = c["venue"] != "polymarket"
        rows.append(_row(
            f"<td class=l><b>{escape(o['coin'])} {arrow}{c['level']:,.6g}</b> "
            f"{'<span class=warn>ризиковий напрям</span>' if risky else '<span class=good>безпечний напрям</span>'}"
            f"<br><small>до {_date(c['window_end'])} · {_exec(o)}{_alive(o)}</small></td><td class=l>YES <a href='{escape(c['url'])}' target=_blank>{escape(c['venue'])}</a> "
            f"{o['cost_bet'] / o['n_contracts']:.3f} + NO <a href='{escape(oc['url'])}' target=_blank>"
            f"{escape(oc['venue'])}</a> {o['cost_option'] / o['n_contracts']:.3f}</td>"
            f"<td>{o['n_contracts']:,.0f}</td><td>{_f(o['capital'], '${:,.0f}')}</td>"
            f"<td class={_cls(o['min_profit'])}>{_f(o['min_profit'], '${:,.2f}')}</td>"
            f"<td class={_cls(o['apr'])}>{_f(o['apr'], '{:.0%}')}</td><td>{o['days']:.1f}</td>"
            f"<td class=l><small>{escape('; '.join(o['notes']))}</small></td>",
            _cross_detail(o), 8, o.get("anchor", "")))
    head = ("<tr><th class=l>Рівень</th><th class=l>Ноги</th><th>К-сть</th><th>Капітал</th><th>Прибуток</th>"
            "<th>APR</th><th>Дн.</th><th class=l>Примітки</th><th></th></tr>")
    return f"<div class=box><table>{head}{''.join(rows)}</table></div>" if rows else "<p class=muted>Немає.</p>"


def _vol_gaps(gaps: list[dict]) -> str:
    if not gaps:
        return "<p class=muted>Немає даних.</p>"
    rows = "".join(
        f"<tr><td class=l>{escape(g['coin'])} {'↓' if g['kind'] == 'touch_down' else '↑'}{g['level']:,.6g} "
        f"<a href='{escape(g['url'])}' target=_blank>{escape(g['venue'])}</a> <small>{g['days']:.0f} дн</small></td>"
        f"<td>{g['yes']:.3f}</td><td>{g['bet_vol']:.0%}</td><td>{g['opt_iv']:.0%}</td>"
        f"<td class={'good' if g['ratio'] > 1 else 'warn'}><b>{g['ratio']:.2f}×</b></td>"
        f"<td class=l><small>{escape(g['opt'])}</small></td></tr>" for g in gaps)
    return ("<p class=muted>σ ставки — волатильність, за якої ймовірність торкання дорівнює ціні YES (середина "
            "bid/ask). Більше 1× — ставка «вважає» ринок рухливішим за опціони: NO дорогий, тут шукати зворотний "
            "хедж. Менше 1× — YES дешевий відносно опціонів (ідея R2: YES + продаж опціону, ще не рахується).</p>"
            "<div class=box><table><tr><th class=l>Контракт</th><th>YES</th><th>σ ставки</th><th>IV опціону</th>"
            f"<th>Співвідн.</th><th class=l>Опціон</th></tr>{rows}</table></div>")


def _paper_stats(db) -> str:
    """How the limit orders of paper positions ended: both filled / legged at market / cancelled."""
    rows = storage.all_positions(db, 1000)
    if not rows:
        return ""
    ev = [" ".join(e["event"] for e in json.loads(r["events"] or "[]")) for r in rows]
    limits = [e for r, e in zip(rows, ev, strict=True) if json.loads(r["plan"]).get("execution") == "maker"]
    filled = sum("limits filled" in e for e in limits)
    legged = sum("legging" in e for e in limits)
    cancelled = sum("cancelled" in e for e in limits)
    pending = sum(r["status"] == "pending" for r in rows)
    done = filled + legged + cancelled
    share = f" — обидві ноги лімітом у {filled / done:.0%} завершених" if done else ""
    return (f"<p class=muted>Лімітні paper-ордери: {len(limits)}; обидва ліміти виконались {filled}, "
            f"друга нога докуплена маркетом {legged}, скасовано {cancelled}, ще чекають {pending}{share}.</p>")


def _paper_rows(db) -> str:
    rows = []
    for r in storage.all_positions(db, 100):
        p = json.loads(r["plan"])
        val = r["pnl"] if r["status"] != "open" else r["mtm"]
        inst = (p.get("option") or p.get("other") or {}).get("instrument") or (p.get("other") or {}).get("title", "")
        events = "".join(f"<li>{_ts(e['ts'])} {escape(e['event'])}</li>" for e in json.loads(r["events"] or "[]"))
        detail = _plan(p) + (f"<ul>{events}</ul>" if events else "<p class=muted>Подій ще немає.</p>")
        rows.append(_row(
            f"<td>#{r['id']}</td><td class=l>{escape(p['coin'])} {escape(p['contract']['title'])}<br>"
            f"<small>{escape(inst)}</small></td><td>{_ts(r['opened'])}</td><td>{escape(r['status'])}</td>"
            f"<td>{_f(p['capital'], '${:,.0f}')}</td>"
            f"<td>{_f(min(p['profit_not_touched'], p['profit_touched']), '${:,.2f}')}</td>"
            f"<td class={_cls(val)}>{_f(val, '${:,.2f}')}</td>", detail, 7))
    head = ("<tr><th>#</th><th class=l>Позиція</th><th>Відкрито</th><th>Статус</th><th>Капітал</th>"
            "<th>План мін.</th><th>P&L / MTM</th><th></th></tr>")
    return f"<div class=box><table>{head}{''.join(rows)}</table></div>" if rows else "<p class=muted>Ще немає.</p>"


def render(db) -> str:
    run = storage.last_run(db)
    if not run:
        body = "<p>Ще не було жодного сканування.</p>"
    else:
        opps = storage.run_opportunities(db, run["id"])
        hedges = [o for o in opps if o["strategy"] == "reverse_hedge" and o["passed"]]
        near = [o for o in opps if o["strategy"] == "reverse_hedge" and not o["passed"]]
        cross = [o for o in opps if o["strategy"] == "cross_venue"]
        mode = next((o.get("execution", "taker") for o in opps), "maker")
        health = json.loads(run["health"] or "{}")
        stats = json.loads(run["stats"] or "{}")
        spots = json.loads(run["spots"] or "{}")
        pills = "".join(
            f"<span class=pill>{'✅' if h['ok'] else '⛔'} {escape(v)} {h['n']}"
            f"{'' if h['ok'] else ' <small>' + escape(h['error'][:60]) + '</small>'}</span>"
            for v, h in health.items())
        spot_s = " · ".join(f"{escape(k)} {v:,.6g}" for k, v in spots.items())
        lt = storage.lifetimes(db, 3)
        life = (f"Скільки угоди тримаються (3 дні, {lt['n']} завершених): медіана {lt['median_min']:.0f} хв, "
                f"лише один скан — {lt['single_share']:.0%}. Якщо медіана менша за 10 хв, вручну встигнути "
                "важко — дивись «тримається» у рядку." if lt["n"] else "")
        hist = "".join(
            f"<tr><td>{_ts(h['ts'])}</td><td>{h['n'] or 0}</td><td>{_f(h['best'], '{:.0%}')}</td>"
            f"<td>{json.loads(h['stats'] or '{}').get('contracts', '')}</td></tr>"
            for h in storage.history(db, 3))
        body = f"""
<p>Режим виконання: <b>{'лімітні ордери (maker)' if mode == 'maker' else 'маркет (taker)'}</b>
<small class=muted>— config/arb.yaml → execution</small></p>
<p class=muted>Останнє сканування: {_ts(run['ts'])} UTC · контрактів {stats.get('contracts', 0)} ·
опціонів {stats.get('options', 0)} · пар перевірено {stats.get('pairs_checked', 0)}, оцінено
{stats.get('pairs_priced', 0)}</p><div>{pills}</div><p class=muted>{spot_s}</p>
<p class=muted>{life}</p>
<h2>🛡 Зворотний хедж: NO на торкання + опціон ({len(hedges)})</h2>{_hedge_rows(hedges)}
<h2>🔀 Крос-майданчик Polymarket ↔ Kalshi ({len(cross)})</h2>{_cross_rows(cross)}
<h2>📄 Paper-позиції (симуляція, без реальних ордерів)</h2>{_paper_stats(db)}{_paper_rows(db)}
<h2>Близькі до порогу (не пройшли фільтри)</h2>{_hedge_rows(near[:15])}
<h2>📐 Розбіжність волатильності: ставки vs опціони</h2>{_vol_gaps(stats.get('vol_gaps', []))}
<h2>Історія сканувань (3 дні)</h2><div class=box><table><tr><th>Час</th><th>Знайдено</th>
<th>Кращий APR</th><th>Контрактів</th></tr>{hist}</table></div>"""
    now = datetime.now(UTC).strftime("%d.%m.%Y %H:%M")
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Crypto arb scanner</title>
<style>{CSS}</style><script>{JS}</script></head><body>
<h1>Предікт ↔ опціони: сканер арбітражу</h1>
<p class=muted>NO на «ціна торкнеться H» + пут (K&gt;H) / кол (K&lt;H): гілка A — не торкнулось, B — торкнулось
і опціон продано. Мін. = гірша гілка мінус очікувана втрата у вікні без покриття. H* — рівень, до якого ще можна
продати опціон без збитку. Клік по рядку — план угоди і стакани на момент сканування (синє — де стоїть наш лімітний ордер; у режимі
маркет зелене — рівні, які угода забирає повністю, жовте — частково). <a href="../">← турнірний сканер</a></p>
{body}
<p class=muted>Згенеровано {now} UTC. Скринінг, не торговий сигнал. Рішення і виконання — вручну.</p>
</body></html>"""


def export(db, out: str | Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(db), encoding="utf-8")
    return out
