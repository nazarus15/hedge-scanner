"""Static page site/arb/index.html from data/arb.db (no JS framework, renders on GitHub Pages)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from . import storage

CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--mute:#6e6e73;--card:#f5f5f7;--line:#d2d2d7;--acc:#0066cc;--good:#1d8a3a;
--bad:#d70015;--warn:#b25000;--hl:#e8f0fe;--take:#e3f4e8;--part:#fff4d6;--ours:#e8f0fe}
@media (prefers-color-scheme:dark){:root{--bg:#000;--fg:#f5f5f7;--mute:#98989d;--card:#1c1c1e;--line:#38383a;
--acc:#2997ff;--good:#30d158;--bad:#ff453a;--warn:#ffb340;--hl:#0a2a4d;--take:#0f2e1a;--part:#3a2f0a;--ours:#0a2a4d}}
*{box-sizing:border-box}
body{font:17px/1.47 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",system-ui,sans-serif;
margin:0;background:var(--bg);color:var(--fg);-webkit-font-smoothing:antialiased}
main{max-width:860px;margin:0 auto;padding:56px 22px 80px}
h1{font-size:44px;line-height:1.08;font-weight:600;letter-spacing:-.02em;margin:0}
h2{font-size:28px;font-weight:600;letter-spacing:-.01em;margin:64px 0 6px}
h4{font-size:15px;margin:18px 0 6px}
.lead{font-size:21px;color:var(--mute);margin:10px 0 0}
.status{color:var(--mute);font-size:15px;margin:22px 0 0}
.sub{color:var(--mute);font-size:15px;margin:0 0 22px}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
small,.muted{color:var(--mute)}
.good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.bar{display:flex;flex-wrap:wrap;gap:8px;margin:28px 0 0}
.bar button{font:inherit;font-size:14px;border:0;border-radius:980px;padding:6px 14px;background:var(--card);
color:var(--fg);cursor:pointer}.bar button.on{background:var(--fg);color:var(--bg)}
.card{background:var(--card);border-radius:18px;padding:24px 26px;margin:14px 0;transition:box-shadow .3s}
.card.hl{box-shadow:0 0 0 3px var(--acc)}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:16px;flex-wrap:wrap}
.name{font-size:21px;font-weight:600}
.meta{color:var(--mute);font-size:14px}
.new{color:var(--acc);font-weight:600}
.cp{font:inherit;font-size:15px;border:0;background:none;color:var(--acc);cursor:pointer;padding:0;margin-left:18px}
.big{font-size:40px;font-weight:600;letter-spacing:-.02em;line-height:1.1;margin:14px 0 2px}
.facts{color:var(--mute);font-size:15px}
ol.steps{margin:16px 0 0;padding-left:22px}ol.steps li{margin:4px 0}
.tag{font-size:12px;border:1px solid var(--line);border-radius:6px;padding:1px 6px;margin-left:6px;color:var(--mute)}
details>summary{cursor:pointer;color:var(--acc);font-size:15px;margin-top:14px;list-style:none}
details>summary::-webkit-details-marker{display:none}
details.more>summary{font-size:19px;font-weight:600;color:var(--fg);margin:0;padding:18px 0;
border-top:1px solid var(--line)}
details.more>summary::after{content:" ›";color:var(--mute)}details.more[open]>summary::after{content:" ⌄"}
.empty{background:var(--card);border-radius:18px;padding:28px;color:var(--mute);text-align:center}
.x{overflow-x:auto;margin-top:8px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:5px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{color:var(--mute);font-weight:500}
td.l,th.l{text-align:left;white-space:normal}
tr.row{cursor:pointer}tr.row td.tg{color:var(--acc);width:1%}tr.det>td{text-align:left;white-space:normal;padding:12px}
.books{display:flex;flex-wrap:wrap;gap:12px;margin-top:8px}
.book{flex:1 1 300px;min-width:260px;border:1px solid var(--line);border-radius:12px;padding:8px;background:var(--bg)}
.book h4{margin:0 0 4px;font-size:13px}.book table{font-size:12px}.book td,.book th{padding:2px 6px}
tr.take td{background:var(--take)}tr.ours td{background:var(--ours);color:var(--acc);font-weight:600}
tr.part td{background:var(--part)}
.plan td,.plan th{padding:3px 6px;font-size:12px}
.foot{color:var(--mute);font-size:13px;margin-top:64px;border-top:1px solid var(--line);padding-top:16px}
@media (max-width:600px){main{padding:32px 16px 60px}h1{font-size:32px}.big{font-size:32px}
.card{padding:18px}h2{font-size:24px;margin-top:44px}}
"""

JS = """
function tg(r,e){if(e&&e.target.closest('a'))return;const d=r.nextElementSibling;d.hidden=!d.hidden;
r.classList.toggle('open')}
function cp(b){const k=b.closest('.card');const t=k.querySelector('.name').innerText+' — '+
k.querySelector('.big').innerText+'\n'+[...k.querySelectorAll('ol.steps li')].map((l,i)=>(i+1)+'. '+l.innerText)
.join('\n')+'\n'+location.href.split('#')[0]+'#'+k.id;navigator.clipboard.writeText(t).then(()=>{b.innerText='Скопійовано';
setTimeout(()=>b.innerText='Копіювати план',1500)})}
function flt(b){document.querySelectorAll('.bar button').forEach(x=>x.classList.toggle('on',x===b));
const c=b.dataset.c;document.querySelectorAll('.card[data-c]').forEach(k=>k.hidden=c&&k.dataset.c!==c)}
addEventListener('DOMContentLoaded',()=>{const id=location.hash.slice(1),r=id&&document.getElementById(id);
if(r){const d=r.querySelector('details');if(d)d.open=true;r.scrollIntoView({block:'center'});r.classList.add('hl')}
setInterval(()=>{if(!document.querySelector('.card details[open],details.more[open]'))location.reload()},300000)});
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
    if o.get("new"):
        return " · <span class=new>нова</span>"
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


VENUE = {"polymarket": "Polymarket", "kalshi": "Kalshi", "deribit": "Deribit", "okx": "OKX",
         "bybit": "Bybit", "binance": "Binance"}


def _v(name: str) -> str:
    return VENUE.get(name, name)


def _how(o: dict, leg: str) -> str:
    """'ліміт' / 'маркет' for one leg of the deal."""
    if o.get("execution") != "maker":
        return "маркет"
    return "ліміт" if (o.get("leg_exec") or {}).get(leg, "limit") == "limit" else "маркет"


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.0f}" if abs(x) >= 100 else f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _left(days: float) -> str:
    return f"{days * 24:.0f} год" if days < 2 else f"{days:.1f} дн"


def _card(o: dict, steps: list[str], extra: str, detail: str, warn: str = "") -> str:
    c = o["contract"]
    arrow = "↓" if c["kind"] == "touch_down" else "↑"
    anchor = o.get("anchor", "")
    rid = f" id={escape(anchor)}" if anchor else ""
    lis = "".join(f"<li>{s}</li>" for s in steps)
    return (f"<div class=card{rid} data-c='{escape(o['coin'])}'><div class=top>"
            f"<div class=name>{escape(o['coin'])} {arrow} {c['level']:,.6g}</div>"
            f"<div class=meta>до {_date(c['window_end'])} · {_left(o['days'])}{_alive(o)}</div></div>"
            f"<div class='big {_cls(o['min_profit'])}'>{_money(o['min_profit'])}</div>"
            f"<div class=facts>гарантовано щонайменше · APR {_f(o['apr'], '{:.0%}')} · капітал "
            f"{_f(o['capital'], '${:,.0f}')}{extra}</div>"
            f"{f'<p class=warn>{warn}</p>' if warn else ''}"
            f"<ol class=steps>{lis}</ol>"
            f"<details><summary>Детальніше — план, стакани, альтернативи"
            f"<button class=cp onclick='event.preventDefault();cp(this)'>Копіювати план</button></summary>"
            f"{detail}</details></div>")


def _hedge_cards(opps: list[dict]) -> str:
    out = []
    for o in opps:
        c, op = o["contract"], o["option"] or {}
        no_px = o["cost_bet"] / o["n_contracts"]
        opt_px = o["cost_option"] / o["option_qty"] if o["option_qty"] else 0.0
        steps = [
            f"Купи <b>NO</b> на <a href='{escape(c['url'])}' target=_blank>{_v(c['venue'])}</a> — "
            f"{o['n_contracts']:,.2f} × {no_px:.3f}<span class=tag>{_how(o, 'bet')}</span>",
            f"Купи <b>{escape(op.get('opt_type', ''))}</b> {escape(op.get('instrument', ''))} на "
            f"{_v(op.get('venue', ''))} — {o['option_qty']:g} × ${opt_px:,.2f}<span class=tag>{_how(o, 'opt')}</span>",
        ]
        if o.get("recovery_level"):
            sign = "≥" if c["kind"] == "touch_up" else "≤"
            steps.append(f"Торкнулось — продай опціон; без збитку, поки {o['coin']} {sign} "
                         f"{o['recovery_level']:,.6g}")
        extra = (f" · якщо не торкнеться {_money(o['profit_not_touched'])}, якщо торкнеться "
                 f"{_money(o['profit_touched'])}")
        warn = (f"Без покриття {o['uncovered_days']:.1f} дн (шанс {o['uncovered_prob']:.1%})"
                if o["uncovered_days"] > 0 else "")
        out.append(_card(o, steps, extra, _hedge_detail(o), warn))
    return "".join(out) or "<div class=empty>Зараз немає угод, що проходять фільтри.</div>"


def _what(c: dict) -> str:
    arrow = "↓" if c["kind"] == "touch_down" else "↑"
    return f" «{arrow}{c['level']:,.6g} до {_date(c['window_end'])}»"


def _cross_cards(opps: list[dict], ladder: bool = False) -> str:
    out = []
    for o in sorted(opps, key=lambda o: o["contract"]["venue"] != "polymarket"):   # risky direction last
        c, oc = o["contract"], o["other_contract"]
        n = o["n_contracts"]
        steps = [
            f"Купи <b>YES</b>{_what(c) if ladder else ''} на <a href='{escape(c['url'])}' target=_blank>"
            f"{_v(c['venue'])}</a> — {n:,.0f} × {o['cost_bet'] / n:.3f}<span class=tag>{_how(o, 'bet')}</span>",
            f"Купи <b>NO</b>{_what(oc) if ladder else ''} на <a href='{escape(oc['url'])}' target=_blank>"
            f"{_v(oc['venue'])}</a> — {n:,.0f} × {o['cost_option'] / n:.3f}<span class=tag>{_how(o, 'opt')}</span>",
        ]
        warn = ("" if ladder or c["venue"] == "polymarket" else
                "Ризиковий напрям: правила розрахунку майданчиків різні.")
        out.append(_card(o, steps, "", _cross_detail(o), warn))
    return "".join(out) or "<div class=empty>Зараз немає пар, що проходять фільтри.</div>"


def _digital_cards(opps: list[dict]) -> str:
    out = []
    for o in opps:
        c, lo, sh = o["contract"], o["option"], o["short_option"]
        bet = o["legs"][0]["outcome"]
        steps = [
            f"Купи <b>{bet}</b> на <a href='{escape(c['url'])}' target=_blank>Kalshi</a> — "
            f"{o['n_contracts']:,.0f} × {o['cost_bet'] / o['n_contracts']:.3f}",
            f"Купи <b>{escape(lo['opt_type'])}</b> {escape(lo['instrument'])} на {_v(lo['venue'])} — "
            f"{o['option_qty']:g} × ${o['legs'][1]['limit_price']:,.2f}",
            f"Продай <b>{escape(sh['opt_type'])}</b> {escape(sh['instrument'])} — "
            f"{o['option_qty']:g} × ${o['legs'][2]['limit_price']:,.2f}",
        ]
        detail = _plan(o) + "<div class=books>" + "".join([
            _book(f"{bet} Kalshi — продавці", o.get("book_bet", []), o["n_contracts"], "{:.3f}", "{:,.0f}"),
            _book(f"{lo['instrument']} — продавці", o.get("book_opt", []), o["option_qty"], "${:,.2f}", "{:,.4g}"),
            _book(f"{sh['instrument']} — покупці", o.get("book_bet_bids", []), o["option_qty"], "${:,.2f}",
                  "{:,.4g}"),
        ]) + "</div>"
        out.append(_card(dict(o, contract=dict(c, kind="touch_up")), steps, " · за будь-якої ціни на "
                         f"{_ts(c['window_end'])} UTC", detail, "Коротка нога потребує маржі на біржі опціонів."))
    return "".join(out)


def _near_rows(opps: list[dict]) -> str:
    rows = "".join(
        f"<tr><td class=l>{escape(o['coin'])} {'↓' if o['contract']['kind'] == 'touch_down' else '↑'}"
        f"{o['contract']['level']:,.6g} <small>{_v(o['contract']['venue'])} · "
        f"{escape((o['option'] or {}).get('instrument', ''))}</small></td>"
        f"<td class={_cls(o['min_profit'])}>{_f(o['min_profit'], '${:,.2f}')}</td>"
        f"<td>{_f(o['apr'], '{:.0%}')}</td><td class=l><small>{escape(o.get('reject') or '')}</small></td></tr>"
        for o in opps)
    if not rows:
        return "<p class=muted>Немає.</p>"
    return ("<div class=x><table><tr><th class=l>Угода</th><th>Мін.</th><th>APR</th><th class=l>Чому ні</th></tr>"
            f"{rows}</table></div>")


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


def _ago(ts: str) -> str:
    m = (datetime.now(UTC) - datetime.fromisoformat(ts)).total_seconds() / 60.0
    return "щойно" if m < 1 else f"{m:.0f} хв тому" if m < 120 else f"{m / 60:.0f} год тому"


def _status(run, health: dict, n: int) -> str:
    down = [_v(v) for v, h in health.items() if not h["ok"]]
    src = ("усі джерела працюють" if not down else
           f"<span class=warn>не відповідає: {escape(', '.join(down))}</span>")
    word = "угода" if n % 10 == 1 and n % 100 != 11 else "угоди" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 \
        else "угод"
    return f"Оновлено {_ago(run['ts'])} · {n} {word} · {src}"


def _more(title: str, body: str) -> str:
    return f"<details class=more><summary>{title}</summary>{body}</details>"


GLOSSARY = """<p>Кожна угода — дві покупки, які разом дають прибуток за будь-якого результату.</p>
<p><b>Хедж.</b> Ставка «ціна торкнеться рівня H» продається дорожче, ніж страховка опціоном. Купуємо NO на ставку і
пут (для рівня вниз) або кол (для рівня вгору). Не торкнулось — виграє NO. Торкнулось — NO програє, але опціон
у грошах, і його продаємо. «Гарантовано щонайменше» — гірший із двох випадків мінус ризик днів без покриття.</p>
<p><b>Між майданчиками.</b> Та сама подія на Polymarket і Kalshi: YES на одному + NO на іншому дешевше за $1.</p>
<p><b>Ставка проти спреду.</b> Kalshi «BTC вище X о 08:00 UTC» і опціонний спред, що спливає тієї ж
миті: NO + кол-спред нижче X (або YES + пут-спред вище X) виплачують щонайменше стільки ж за будь-якої ціни.
З'являється лише близько 07:00–08:00 UTC, коли Kalshi виставляє ринок на цю годину.</p>
<p><b>Драбина рівнів.</b> На одному майданчику «BTC торкнеться 120k до червня» не може статися без
«торкнеться 110k до червня» (чи «120k до грудня»). Якщо легша подія дешевша за важчу, YES на легшу + NO на
важчу платять щонайменше $1.</p>
<p><b>ліміт / маркет.</b> Ліміт — ставимо ордер і чекаємо продавця (дешевше, але може не виконатись).
Маркет — забираємо з книги одразу.</p>
<p><b>APR</b> — прибуток у річних відсотках від капіталу. <b>H*</b> — рівень, до якого опціон ще можна продати
без збитку після торкання.</p>"""


def render(db) -> str:
    run = storage.last_run(db)
    if not run:
        status, body = "Ще не було жодного сканування.", ""
    else:
        opps = storage.run_opportunities(db, run["id"])
        had_prev = storage.previous_run(db, run["id"]) is not None
        for o in opps:
            o["new"] = had_prev and o.get("since") == run["ts"]
        hedges = [o for o in opps if o["strategy"] == "reverse_hedge" and o["passed"]]
        near = [o for o in opps if o["strategy"] == "reverse_hedge" and not o["passed"]]
        cross = [o for o in opps if o["strategy"] == "cross_venue"]
        digital = [o for o in opps if o["strategy"] == "digital_spread"]
        ladder = [o for o in opps if o["strategy"] == "ladder"]
        mode = next((o.get("execution", "taker") for o in opps), "maker")
        health = json.loads(run["health"] or "{}")
        stats = json.loads(run["stats"] or "{}")
        spots = json.loads(run["spots"] or "{}")
        status = _status(run, health, len(hedges) + len(cross) + len(digital) + len(ladder))
        coins = sorted({o["coin"] for o in hedges + cross + digital + ladder})
        bar = ("<div class=bar><button class=on onclick='flt(this)' data-c=''>Усі</button>" + "".join(
            f"<button onclick='flt(this)' data-c='{escape(c)}'>{escape(c)}</button>" for c in coins) + "</div>"
            if len(coins) > 1 else "")
        lt = storage.lifetimes(db, 3)
        life = (f"<p class=muted>Угоди тримаються в середньому (медіана) {lt['median_min']:.0f} хв; "
                f"{lt['single_share']:.0%} зникають за один скан ({lt['n']} завершених за 3 дні).</p>"
                if lt["n"] else "")
        hist = "".join(
            f"<tr><td>{_ts(h['ts'])}</td><td>{h['n'] or 0}</td><td>{_f(h['best'], '{:.0%}')}</td>"
            f"<td>{json.loads(h['stats'] or '{}').get('contracts', '')}</td></tr>"
            for h in storage.history(db, 3))
        pills = "".join(
            f"<tr><td class=l>{_v(v)}</td><td>{h['n']}</td><td>{_f(h.get('sec'), '{:.0f} с')}</td><td class=l>"
            f"{'<span class=good>працює</span>' if h['ok'] else '<span class=bad>' + escape(h['error'][:80]) + '</span>'}"
            f"</td></tr>" for v, h in health.items())
        spot_s = " · ".join(f"{escape(k)} {v:,.6g}" for k, v in spots.items())
        tech = (f"<p class=muted>Режим виконання: {'лімітні ордери (maker)' if mode == 'maker' else 'маркет (taker)'}"
                f" · контрактів {stats.get('contracts', 0)} · опціонів {stats.get('options', 0)} · пар перевірено "
                f"{stats.get('pairs_checked', 0)}, оцінено {stats.get('pairs_priced', 0)}</p>"
                f"<p class=muted>{spot_s}</p>{life}<div class=x><table><tr><th class=l>Джерело</th><th>Записів</th><th>Час</th>"
                f"<th class=l>Стан</th></tr>{pills}</table></div>"
                "<h4>Історія сканувань (3 дні)</h4><div class=x><table><tr><th>Час</th><th>Знайдено</th>"
                f"<th>Кращий APR</th><th>Контрактів</th></tr>{hist}</table></div>")
        body = (bar
                + f"<h2>Зворотний хедж</h2><p class=sub>Ставка на торкання + опціон-страховка · {len(hedges)}</p>"
                + _hedge_cards(hedges)
                + f"<h2>Між майданчиками</h2><p class=sub>Polymarket ↔ Kalshi, та сама подія · {len(cross)}</p>"
                + _cross_cards(cross)
                + (f"<h2>Драбина рівнів</h2><p class=sub>Один майданчик: легша подія дешевша за важчу · "
                   f"{len(ladder)}</p>" + _cross_cards(ladder, ladder=True) if ladder else "")
                + (f"<h2>Ставка проти спреду</h2><p class=sub>«Вище X о 08:00 UTC» на Kalshi + опціонний спред "
                   f"з тією самою експірацією · {len(digital)}</p>" + _digital_cards(digital) if digital else "")
                + "<h2>Ще</h2>"
                + _more(f"Майже пройшли ({len(near)})", _near_rows(near[:15]))
                + _more("Розбіжність волатильності", _vol_gaps(stats.get("vol_gaps", [])))
                + _more("Paper-позиції (симуляція)", _paper_stats(db) + _paper_rows(db))
                + _more("Стан сканера", tech)
                + _more("Як це працює", GLOSSARY))
    now = datetime.now(UTC).strftime("%d.%m.%Y %H:%M")
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Арбітраж: ставки й опціони</title>
<style>{CSS}</style><script>{JS}</script></head><body><main>
<h1>Арбітраж.</h1>
<p class=lead>Ставки на ціну крипти проти опціонів. Дві покупки — прибуток за будь-якого результату.</p>
<p class=status>{status}</p>
{body}
<p class=foot>Згенеровано {now} UTC. Скринінг, не торговий сигнал. Рішення і виконання — вручну.
<a href="../">Турнірний сканер →</a></p>
</main></body></html>"""


def export(db, out: str | Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(db), encoding="utf-8")
    return out
