"""Static page site/arb/index.html from data/arb.db (no JS framework, renders on GitHub Pages)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html import escape, unescape
from pathlib import Path

from . import audit, fill, live, nav, rules, scenarios, storage, tracking
from .models import option_url, safe_cross, safe_url

FONTS = ('<link rel=preconnect href="https://fonts.gstatic.com" crossorigin><link rel=stylesheet '
         'href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:'
         'wght@400;500&display=swap">')

CSS = """
:root{--bg:#0a0d13;--panel:#10141c;--panel2:#151a24;--line:#1f2633;--fg:#e7eaf0;--mute:#8a93a5;--dim:#5d6678;
--acc:#5b9dff;--good:#2fd07e;--goodbg:rgba(47,208,126,.12);--bad:#ff5c5c;--badbg:rgba(255,92,92,.12);
--warn:#f5b843;--warnbg:rgba(245,184,67,.12);--accbg:rgba(91,157,255,.12);
--take:rgba(47,208,126,.14);--part:rgba(245,184,67,.14);--ours:rgba(91,157,255,.18)}
*{box-sizing:border-box}
body{font:13px/1.5 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:var(--bg);
color:var(--fg);-webkit-font-smoothing:antialiased;font-feature-settings:"tnum" 1,"cv11" 1}
main{max-width:1900px;margin:0 auto;padding:20px 28px 48px}
.mono,code{font-family:"JetBrains Mono",ui-monospace,Menlo,monospace;font-size:12px}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.muted,small{color:var(--mute)}.dim{color:var(--dim)}
.good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;
padding-bottom:14px;border-bottom:1px solid var(--line)}
h1{font-size:18px;font-weight:700;letter-spacing:-.01em;margin:0}h1 span{color:var(--mute);font-weight:500}
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.chip{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:6px;background:var(--panel2);
border:1px solid var(--line);color:var(--mute);font-size:12px;white-space:nowrap}
.chip b{color:var(--fg);font-weight:600}
.dot{width:7px;height:7px;border-radius:50%;background:var(--good);display:inline-block}.dot.bad{background:var(--bad)}
.ticker{color:var(--mute);font-size:12px;margin:10px 0 0}.ticker b{color:var(--fg);font-weight:500}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:16px 0 4px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi .l{color:var(--mute);font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.kpi .v{font-size:22px;font-weight:600;margin-top:2px;letter-spacing:-.01em}
.bar{display:flex;gap:6px;margin:14px 0 0;flex-wrap:wrap}
.bar button{font:inherit;font-size:12px;font-weight:500;padding:4px 11px;border-radius:6px;cursor:pointer;
background:var(--panel2);color:var(--mute);border:1px solid var(--line)}
.bar button.on{background:var(--accbg);color:var(--acc);border-color:rgba(91,157,255,.4)}
section{margin-top:22px}
h2{font-size:14px;font-weight:600;margin:0 0 8px;display:flex;align-items:baseline;gap:10px}
h2 .n{background:var(--panel2);border:1px solid var(--line);border-radius:5px;padding:0 7px;font-size:12px;
color:var(--fg)}h2 small{font-weight:400}
.tbl{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow-x:auto;container-type:inline-size}
/* an opened deal is as wide as the visible frame, never as wide as its longest order book */
.detin{width:calc(100cqw - 32px);position:sticky;left:16px}
table{border-collapse:collapse;width:100%}
th[onclick]{cursor:pointer}th[onclick]:hover{color:var(--fg)}
th{color:var(--dim);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.05em;text-align:right;
padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap;background:var(--panel)}
td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap;vertical-align:top}
tr:last-child>td{border-bottom:0}
td.l,th.l{text-align:left}td.w{white-space:normal}
tr.row{cursor:pointer;transition:background .12s}tr.row:hover>td{background:var(--panel2)}
tr.row.open>td{background:var(--panel2)}tr.row td.tg{color:var(--dim);width:1%}
tr.row.open td.tg{color:var(--acc)}tr.hl>td{background:var(--accbg)!important}
tr.det>td{background:#0d1118;text-align:left;white-space:normal;padding:14px 16px}
.deal{font-weight:600;font-size:13px}.sub{color:var(--mute);font-size:12px;margin-top:2px}
.tag{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:500;
background:var(--panel2);color:var(--mute);border:1px solid var(--line);margin-left:4px;vertical-align:1px}
.tag.lim{color:var(--acc);background:var(--accbg);border-color:transparent}
.tag.new{color:var(--acc);background:var(--accbg);border-color:transparent}
.tag.risk{color:var(--warn);background:var(--warnbg);border-color:transparent}
.pill{display:inline-block;min-width:68px;padding:2px 8px;border-radius:6px;font-weight:600}
.pill.good{background:var(--goodbg)}.pill.bad{background:var(--badbg)}
.apr{font-weight:600}
.empty{padding:18px;color:var(--mute);text-align:center}
.steps{margin:0 0 12px;padding-left:18px}.steps li{margin:2px 0}
.btn{display:inline-flex;align-items:center;gap:6px;font-size:14px;font-weight:600;padding:9px 16px;margin:0 8px 8px 0;
border-radius:8px;border:1px solid var(--line);background:var(--panel2);color:var(--fg);text-decoration:none;cursor:pointer}
.btn:hover{border-color:var(--acc)}.btn.go{color:#06140c;background:var(--good);border-color:var(--good);font-size:15px}
.btn.bad{color:var(--bad);border-color:rgba(255,92,92,.45)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:12px 0}
.card .ch{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.big{font-size:18px}
.kvs{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin:14px 0}
.kv .l{color:var(--mute);font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.kv .v{font-size:20px;font-weight:600;font-family:'JetBrains Mono',monospace}
.prog{display:inline-block;width:70px;height:6px;border-radius:3px;background:var(--line);vertical-align:middle}
.prog i{display:block;height:100%;border-radius:3px;background:var(--acc)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:start}.spark{width:100%;height:90px}
@media(max-width:800px){.kvs{grid-template-columns:repeat(2,1fr)}.two{grid-template-columns:1fr}}
.cp{font:inherit;font-size:12px;cursor:pointer;background:var(--panel2);color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:3px 10px;margin-bottom:10px}
.books{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,435px),1fr));gap:10px;margin-top:10px;align-items:start}
.book{min-width:0;overflow-x:auto;border:1px solid var(--line);border-radius:8px;padding:8px;background:var(--panel)}
.book h4{margin:0 0 4px;font-size:12px;font-weight:600}.book td,.book th{padding:3px 4px;font-size:12px}.book th{font-size:10px;letter-spacing:0}.book td:nth-child(6){white-space:normal}
.book th{background:none}h4{font-size:12px;font-weight:600;margin:14px 0 6px;color:var(--mute)}
tr.take td{background:var(--take)}tr.ours td{background:var(--ours);color:var(--acc);font-weight:600}
tr.part td{background:var(--part)}
.plan td,.plan th{padding:4px 8px;font-size:12px}
details.more{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin-top:10px}
details.more>summary{cursor:pointer;padding:11px 14px;font-weight:600;list-style:none;display:flex;gap:8px}
details.more>summary::-webkit-details-marker{display:none}
details.more>summary::before{content:"▸";color:var(--dim)}details.more[open]>summary::before{content:"▾"}
details.more>div{padding:0 14px 14px}
.foot{color:var(--dim);font-size:12px;margin-top:28px}
a.home{color:inherit;text-decoration:none}
.scen{margin:10px 0 4px}.scen table{width:100%;max-width:720px;border-collapse:collapse;font-size:13px;margin-top:6px}
.scen td{padding:6px;border-top:1px solid var(--line);vertical-align:top;text-align:left}.scen .pos{color:var(--good)}.scen .neg{color:var(--bad)}.scen td:first-child{width:22px}
.scen td.num{text-align:right !important;white-space:nowrap;font-weight:600}.scen .muted{font-size:12px}
ul.checks{list-style:none;padding:0;margin:6px 0 12px;display:grid;gap:6px}
ul.checks li{padding:8px 10px;border-radius:8px;background:var(--panel2);font-size:13px;
line-height:1.45;border-left:3px solid var(--dim)}
ul.checks li.ok{border-left-color:var(--good)}ul.checks li.warn{border-left-color:var(--warn)}
ul.checks li.risk{border-left-color:var(--bad)}ul.checks li.info{border-left-color:var(--acc,var(--dim))}
details.cond>summary{cursor:pointer;font-weight:600;margin:10px 0 4px}
@media (min-width:761px) and (max-width:1250px){.desk .tbl>table>tbody>tr>td,.desk .tbl>table>tbody>tr>th{white-space:normal;padding:7px 6px}
.desk .tbl>table>tbody>tr.det>td{padding:14px 16px}}
@media (max-width:760px){main{padding:14px 10px 40px}.kpis{grid-template-columns:repeat(2,1fr)}
td,th{padding:7px 8px}.hide-s{display:none}.kpi .v{font-size:18px}.kpi{padding:10px}h1{font-size:16px}}
"""

JS = """
function tg(r,e){if(e&&e.target.closest('a,button'))return;const d=r.nextElementSibling;d.hidden=!d.hidden;
r.classList.toggle('open')}
function cp(b){const r=b.closest('tr.det').previousElementSibling;const t=r.dataset.plan+'\\n'+location.href.split('#')[0]
+'#'+r.id;navigator.clipboard.writeText(t).then(()=>{b.textContent='Скопійовано';setTimeout(()=>b.textContent='Копіювати план',1500)})}
function num(t){const m=t.replace(/[−–]/g,'-').replace(/[,$%\\s]/g,'').match(/-?\\d+(\\.\\d+)?/);return m?parseFloat(m[0]):-1e18}
function srt(th){const tb=th.closest('table').tBodies[0]||th.closest('table'),i=[...th.parentNode.children].indexOf(th);
const d=th.dataset.d=th.dataset.d==='1'?'-1':'1';const ps=[...tb.querySelectorAll('tr.row')].map(r=>[r,r.nextElementSibling]);
ps.sort((a,b)=>(num(a[0].children[i].textContent)-num(b[0].children[i].textContent))*-d);ps.forEach(([r,x])=>{tb.appendChild(r);tb.appendChild(x)})}
function flt(b){document.querySelectorAll('.bar button').forEach(x=>x.classList.toggle('on',x===b));
const c=b.dataset.c;document.querySelectorAll('tr.row[data-c]').forEach(r=>{const h=c&&r.dataset.c!==c;
r.hidden=h;if(h){r.nextElementSibling.hidden=true;r.classList.remove('open')}})}
addEventListener('DOMContentLoaded',()=>{const id=location.hash.slice(1),r=id&&document.getElementById(id);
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
    if o.get("new"):
        return " <span class='tag new'>нова</span>"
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


def _fill(o: dict) -> str:
    """Estimated chance that the bet limit fills within a day (fill.py)."""
    k = o.get("fill")
    if k not in fill.UA:
        return ""
    return ("<div class=sub title='Оцінка за історією цін: яка частка таких ліміток виконувалась за добу. Не гарантія'>"
            f"шанс ліміту: <b>{fill.UA[k]}</b>, {fill.PCT[k]}</div>")


def _limit_only(o: dict) -> str:
    """The deal does not pay at the prices in the books now: say so next to the profit."""
    if o.get("execution") != "maker" or (o.get("taker_ref") or {}).get("min_profit", 0) > 0:
        return ""
    return "<div class=sub title='За цінами продавців у стакані зараз ця угода збиткова'>⏳ лише якщо виконається ліміт</div>"


def _taker_ref(o: dict) -> str:
    t = o.get("taker_ref")
    if o.get("execution") != "maker":
        return ""
    if not t:
        return "<p class=muted>Зараз за цінами продавців у стакані ця угода збиткова. Прибуток буде, лише якщо виконається лімітка: постав її першою, другу ногу купуй за ринком одразу після виконання. До того нічого не втрачаєш.</p>"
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
            f"<tr class=det hidden><td colspan={ncols + 1}><div class=detin>{detail}</div></td></tr>")


VENUE = {"polymarket": "Polymarket", "kalshi": "Kalshi", "deribit": "Deribit", "okx": "OKX",
         "bybit": "Bybit", "binance": "Binance"}


def _v(name: str) -> str:
    return VENUE.get(name, name)


def _how(o: dict, leg: str) -> str:
    """'ліміт' / 'маркет' for one leg of the deal."""
    if o.get("execution") != "maker":
        return "маркет"
    return "ліміт" if (o.get("leg_exec") or {}).get(leg, "limit") == "limit" else "маркет"


def _tag_how(o: dict, leg: str) -> str:
    h = _how(o, leg)
    return f"<span class='tag{' lim' if h == 'ліміт' else ''}'>{h}</span>"


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _left(days: float) -> str:
    return f"{days * 24:.0f} год" if days < 2 else f"{days:.1f} дн"


def _apr(o: dict) -> str:
    a = o.get("apr") or 0.0
    if o.get("days", 99) < 2:
        return "<td class='apr dim'>—</td>"
    cls = "good" if a >= 0.5 else "" if a >= 0.2 else "muted"
    return f"<td class='apr {cls}'>{a:.0%}</td>"


def roi(o: dict) -> float:
    """Guaranteed profit as a share of the capital, over the deal's whole term (not annualised)."""
    return o["min_profit"] / o["capital"] if o.get("capital") else 0.0


def _roi(o: dict) -> str:
    r = roi(o)
    cls = "good" if r >= 0.03 else "" if r >= 0.01 else "muted"
    return f"<td class='apr {cls}'>{r:.2%}</td>"


def _gain(x: float, note: str = "") -> str:
    return f"<td><span class='pill {_cls(x)}'>{_money(x)}</span>{note}</td>"


def _arrow(c: dict) -> str:
    return "↓" if c["kind"] == "touch_down" else "↑"


def suspicious(o: dict) -> bool:
    """Guaranteed > 25 % of the capital in under 30 days is almost always bad data, not a gift."""
    return o["capital"] > 0 and o["days"] < 30 and o["min_profit"] / o["capital"] > 0.25


def _deal(o: dict, extra: str = "") -> str:
    """First cell: coin + level, venue/date line, age badge."""
    c = o["contract"]
    if suspicious(o):
        extra += (" <span class='tag risk' title='прибуток підозріло великий відносно капіталу: перевір стакан"
                  " і чи рівень уже не торкнули'>перевір</span>")
    return (f"<td class=l><div class=deal>{escape(o['coin'])} {_arrow(c)}{c['level']:,.6g}{extra}</div>"
            f"<div class=sub>{_date(c['window_end'])}{_alive(o)}</div></td>")


def _trow(o: dict, cells: str, steps: list[str], detail: str, ncols: int) -> str:
    """Expandable table row: summary cells; below — the steps, a copy button and the full detail."""
    anchor = o.get("anchor", "")
    plain = re.sub(r"<[^>]+>", "", "\n".join(f"{i}. {x}" for i, x in enumerate(steps, 1)))
    head = f"{o['coin']} {_arrow(o['contract'])}{o['contract']['level']:,.6g}: {_money(o['min_profit'])}"
    lis = "".join(f"<li>{x}</li>" for x in steps)
    return (f"<tr class=row id={escape(anchor)} data-c='{escape(o['coin'])}' "
            f"data-plan='{escape(head + chr(10) + unescape(plain), quote=True)}' onclick='tg(this,event)'>"
            f"{cells}<td class=tg>▸</td></tr>"
            f"<tr class=det hidden><td colspan={ncols + 1}><div class=detin><ol class=steps>{lis}</ol>"
            f"<button class=cp onclick='cp(this)'>Копіювати план</button>{_enter(anchor)}{scenarios.html(o)}{_conditions(o)}{detail}"
            "</div></td></tr>")


_CTX: dict = {"rules": {}, "spots": {}}      # set by render(): rules texts by contract key, spots


def _conditions(o: dict) -> str:
    """The deal's conditions, checked rule by rule (rules.py)."""
    try:
        oc = o.get("other_contract") or {}
        checks = rules.check(o, _CTX["rules"].get(f"{o['contract']['venue']}:{o['contract']['market_id']}"),
                             _CTX["spots"].get(o["coin"]),
                             other_text=_CTX["rules"].get(f"{oc.get('venue')}:{oc.get('market_id')}") if oc else None)
    except Exception:  # noqa: BLE001 - an old or partial record: no block
        return ""
    sm = rules.summary(checks)
    return (f"<details class=cond><summary>{sm['icon']} Умови і правила: {sm['risk']} ризиків, {sm['warn']} "
            f"застережень із {sm['n']} перевірок</summary>{rules.html(checks)}</details>")


def _enter(anchor: str) -> str:
    """Opens the deal's window: how much to put in (any share), the real prices, then 'Зайти'."""
    if not anchor:
        return ""
    return (f"<a class='btn go' href='trade.html#/d/{escape(anchor, quote=True)}' "
            "title='Вікно угоди: сума, ціни, зайти й вести позицію'>✅ Зайти…</a>")


TIPS = {
    "NO": "ціна NO за контракт (виплата $1)", "Капітал": "усе, що треба заплатити, з комісіями",
    "Не торкн.": "прибуток, якщо рівень не торкнуть до дедлайну", "Торкн.": "прибуток, якщо торкнуть і опціон продано",
    "Гарантовано": "гірша гілка мінус очікувана втрата днів без покриття", "APR": "річна дохідність (для <2 дн — не рахується)",
    "Строк": "до дедлайну ставки", "За строк": "гарантований прибуток / капітал за весь строк угоди", "H*": "до якого рівня після торкання опціон ще продається без збитку",
    "К-сть": "контрактів на кожній нозі", "YES": "де і почім купити YES", "Розрахунок": "момент розрахунку обох ніг",
}


def _table(head: list[str], rows: list[str], empty: str) -> str:
    if not rows:
        return f"<div class=tbl><div class=empty>{empty}</div></div>"
    ths = "".join(f"<th{' class=l' if i == 0 else ''} onclick='srt(this)' title='{escape(TIPS.get(h, ''), quote=True)}'>"
                  f"{h}</th>" for i, h in enumerate(head))
    return f"<div class=tbl><table><tr>{ths}<th></th></tr>{''.join(rows)}</table></div>"


def _optlink(op: dict) -> str:
    """Instrument (mono) linked to its page on the venue."""
    name = f"<span class=mono>{escape(op.get('instrument', ''))}</span>"
    url = option_url(op.get("venue", ""), op.get("instrument", ""), op.get("coin", ""))
    return f"<a href='{escape(url, quote=True)}' target=_blank>{name}</a>" if url else name


def _cap(o: dict, i: int, avg: float, digits: int) -> str:
    """After 'quantity x average price': the total, and the worst price of the plan when the order takes
    several levels of the book (a limit order at the average would fill only partly)."""
    lg = o["legs"][i]
    worst, usd = lg["limit_price"], lg["est_cost_usd"]
    if (o["option"] or {}).get("settlement") == "inverse" and i == 1:
        worst *= o["option"]["index"]                 # the leg's price is in the coin
    top = f", середня ціна; лімітка не вище {'$' if i else ''}{worst:,.4g}" if worst > avg * 1.002 else ""
    return f" <span class=muted>= ${usd:,.0f}{top}</span>"


def _hedge_rows(opps: list[dict]) -> str:
    rows = []
    for o in opps:
        c, op = o["contract"], o["option"] or {}
        no_px = o["cost_bet"] / o["n_contracts"]
        opt_px = o["cost_option"] / o["option_qty"] if o["option_qty"] else 0.0
        steps = [f"Купити <b>NO</b> на <a href='{escape(safe_url(c['url']) or '#', quote=True)}' target=_blank>{_v(c['venue'])}</a>: "
                 f"{o['n_contracts']:,.2f} × {no_px:.3f} {_tag_how(o, 'bet')}{_cap(o, 0, no_px, 3)}",
                 f"Купити <b>{escape(op.get('opt_type', ''))}</b> {_optlink(op)} на {_v(op.get('venue', ''))}: {o['option_qty']:g} {escape(o['coin'])} × ${opt_px:,.2f} {_tag_how(o, 'opt')}{_cap(o, 1, opt_px, 2)}"]
        if o.get("recovery_level"):
            sign = "≥" if c["kind"] == "touch_up" else "≤"
            steps.append(f"Торкнулось — продати опціон; без збитку, поки {escape(o['coin'])} {sign} "
                         f"{o['recovery_level']:,.6g} (H*)")
        unc = (f"<div class=sub><span class='tag risk'>⚠️ останні {o['uncovered_days'] * 24:.0f} год без захисту · "
               f"{o['uncovered_prob']:.1%}</span></div>" if o["uncovered_days"] > 0 else "")
        cells = (_deal(o, f" <span class=tag>{_v(c['venue'])}</span>")
                 + f"<td>{no_px:.3f}<div class=sub>{_how(o, 'bet')}</div></td>"
                 + f"<td class=l>{_optlink(op)}"
                 f"<div class=sub>{_v(op.get('venue', ''))} · IV {_f(o['option_iv'], '{:.0%}')} · "
                 f"σ ставки {_f(o['bet_vol'], '{:.0%}')} · {_how(o, 'opt')}</div>{unc}</td>"
                 + f"<td>{_f(o['capital'], '${:,.0f}')}</td>"
                 + f"<td class='hide-s {_cls(o['profit_not_touched'])}'>{_money(o['profit_not_touched'])}</td>"
                 + f"<td class='hide-s {_cls(o['profit_touched'])}'>{_money(o['profit_touched'])}</td>"
                 + _gain(o["min_profit"], _limit_only(o) + _fill(o)) + _roi(o) + _apr(o)
                 + f"<td>{_left(o['days'])}</td>"
                 + f"<td class=hide-s>{_f(o['recovery_level'], '{:,.6g}')}"
                 f"<div class=sub>{_f(o['recovery_buffer'], '{:+.2%}')}</div></td>")
        rows.append(_trow(o, cells, steps, _hedge_detail(o), 11))
    return _table(["Угода", "NO", "Опціон", "Капітал", "Не торкн.", "Торкн.", "Гарантовано", "За строк", "APR", "Строк",
                   "H*"], rows, "Зараз немає хеджів, що проходять фільтри.")


def _rung(x: dict, y: dict) -> str:
    """A ladder leg: level and deadline, and the window's start where the other leg has the same level and
    deadline (21.12: '↓35,000 до 01.01' twice - the year's market vs December's)."""
    start = (f"з {datetime.fromisoformat(x['window_start']):%d.%m.%Y} "
             if (x["level"], x["window_end"]) == (y["level"], y["window_end"]) and x.get("window_start") else "")
    return f"{_arrow(x)}{x['level']:,.6g} {start}до {_date(x['window_end'])}"


def _pair_leg(o: dict, side: str, x: dict, px: float, k: str, ladder: bool) -> str:  # noqa: PLR0917
    y = o["other_contract"] if x is o["contract"] else o["contract"]
    what = f" {_rung(x, y)}" if ladder else ""
    return (f"Купити <b>{side}</b>{what} на <a href='{escape(safe_url(x['url']) or '#', quote=True)}' target=_blank>{_v(x['venue'])}</a>: "
            f"{o['n_contracts']:,.0f} × {px:.3f} {_tag_how(o, k)}")


def _pair_rows(opps: list[dict], ladder: bool = False) -> str:
    rows = []
    for o in sorted(opps, key=lambda o: not safe_cross(o["contract"], o["other_contract"])):   # risky last
        c, oc = o["contract"], o["other_contract"]
        n = o["n_contracts"]

        steps = [_pair_leg(o, "YES", c, o["cost_bet"] / n, "bet", ladder),
                 _pair_leg(o, "NO", oc, o["cost_option"] / n, "opt", ladder)]
        risky = not ladder and not safe_cross(c, oc)
        badge = (" <span class='tag risk'>ризиковий напрям</span>" if c["venue"] != "polymarket" else
                 " <span class='tag risk'>YES закривається раніше</span>") if risky else ""
        yes = _rung(c, oc) if ladder else _v(c["venue"])
        no = _rung(oc, c) if ladder else _v(oc["venue"])
        cells = (_deal(o, badge)
                 + f"<td class=l>{yes}<div class=sub>{o['cost_bet'] / n:.3f} · {_how(o, 'bet')}</div></td>"
                 + f"<td class=l>{no}<div class=sub>{o['cost_option'] / n:.3f} · {_how(o, 'opt')}</div></td>"
                 + f"<td>{n:,.0f}</td><td>{_f(o['capital'], '${:,.0f}')}</td>"
                 + _gain(o["min_profit"], _limit_only(o) + _fill(o)) + _roi(o) + _apr(o) + f"<td>{_left(o['days'])}</td>")
        rows.append(_trow(o, cells, steps, _cross_detail(o), 9))
    return _table(["Угода", "YES", "NO", "К-сть", "Капітал", "Гарантовано", "За строк", "APR", "Строк"], rows,
                  "Зараз немає пар, що проходять фільтри.")


def _unlikely(opps: list[dict]) -> str:
    h, p, w = ([o for o in opps if o["strategy"] == k] for k in ("reverse_hedge", "cross_venue", "ladder"))
    return ((_hedge_rows(h) if h else "") + (_pair_rows(p) if p else "") + (_pair_rows(w, ladder=True) if w else ""))


def _digital_rows(opps: list[dict]) -> str:
    rows = []
    for o in opps:
        c, lo, sh = o["contract"], o["option"], o["short_option"]
        bet, q = o["legs"][0]["outcome"], o["option_qty"]
        steps = [f"Купити <b>{bet}</b> на <a href='{escape(safe_url(c['url']) or '#', quote=True)}' target=_blank>Kalshi</a>: "
                 f"{o['n_contracts']:,.0f} × {o['cost_bet'] / o['n_contracts']:.3f}",
                 f"Купити <b>{escape(lo['opt_type'])}</b> {_optlink(lo)} на "
                 f"{_v(lo['venue'])}: {q:g} × ${o['legs'][1]['limit_price']:,.2f}",
                 f"Продати <b>{escape(sh['opt_type'])}</b> {_optlink(sh)}: "
                 f"{q:g} × ${o['legs'][2]['limit_price']:,.2f}"]
        detail = _plan(o) + "<div class=books>" + "".join([
            _book(f"{bet} Kalshi — продавці", o.get("book_bet", []), o["n_contracts"], "{:.3f}", "{:,.0f}"),
            _book(f"{lo['instrument']} — продавці", o.get("book_opt", []), q, "${:,.2f}", "{:,.4g}"),
            _book(f"{sh['instrument']} — покупці", o.get("book_bet_bids", []), q, "${:,.2f}", "{:,.4g}"),
        ]) + "</div>"
        o2 = dict(o, contract=dict(c, kind="touch_up"))
        cells = (_deal(o2, " <span class='tag risk'>маржа</span>")
                 + f"<td class=l>{bet} {o['cost_bet'] / o['n_contracts']:.3f}<div class=sub>Kalshi · "
                 f"{o['n_contracts']:,.0f}</div></td>"
                 + f"<td class=l>{_optlink(lo)}<div class=sub>"
                 f"− {escape(sh['instrument'])} · {q:g}</div></td>"
                 + f"<td>{_f(o['capital'], '${:,.0f}')}</td>" + _gain(o["min_profit"]) + _roi(o)
                 + f"<td>{_ts(c['window_end'])}</td>")
        rows.append(_trow(o2, cells, steps, detail, 7))
    return _table(["Ринок", "Ставка", "Спред", "Капітал", "Гарантовано", "За строк", "Розрахунок"], rows, "")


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
    return ("<div class=tbl><table><tr><th class=l>Угода</th><th>Мін.</th><th>APR</th><th class=l>Чому ні</th></tr>"
            f"{rows}</table></div>")


def _gap(hours: float) -> str:
    return f"{hours:.0f} год" if hours < 48 else f"{hours / 24:.1f} дн"


def _yearly(g: dict) -> str:
    return f" <small>{g['result'] / g['capital'] * 365 / g['days']:.0%}/рік</small>" if g.get("days") else ""


def _almost(rows: list[dict]) -> str:
    body = "".join(
        f"<tr><td class=l><a href='{escape(safe_url(g['url']) or '#', quote=True)}' target=_blank>{escape(g['coin'])} "
        f"{'↓' if g['kind'] == 'touch_down' else '↑'}{g['level']:,.6g}</a> <small>{_v(g['venue'])} · {_date(g['end'])}"
        f"</small></td><td>{g['no']:.3f}</td><td class=l>{escape(g['opt'])} <small>{_v(g['opt_venue'])} · "
        f"${g['ask']:,.2f}</small></td><td>${g['capital']:,.0f}</td>"
        f"<td class={_cls(g['quiet'])}>{_money(g['quiet'])}</td><td class={_cls(g['touched'])}>{_money(g['touched'])}</td>"
        f"<td class=warn>{_gap(g['gap_h'])} · {g['prob']:.1%}</td>"
        f"<td class={_cls(g['result'])}><b>{_money(g['result'])}</b>{_yearly(g)}</td></tr>" for g in rows)
    return ("<p class=muted><b>Прибуток не гарантований.</b> Опціон закінчується раніше за ставку. Якщо ціна вперше "
            "торкнеться рівня в цей проміжок, можна втратити майже весь капітал. Тому це не угоди: у канал і "
            "симуляцію вони не потрапляють. «Без захисту» — скільки триває проміжок і приблизний шанс торкання саме в "
            "ньому (модель ×3, для кількох днів не менше 0.5%). «З ризиком» — гірша з двох гілок мінус середня втрата "
            "за цей проміжок. Якщо в день закінчення опціону до рівня лишилось менше 20%, безпечніше продати й "
            "ставку.</p>"
            "<div class=tbl><table><tr><th class=l>Ставка</th><th>NO</th><th class=l>Опціон</th><th>Капітал</th>"
            "<th>Не торкн.</th><th>Торкн.</th><th>Без захисту</th><th>З ризиком</th></tr>" + body + "</table></div>")


def _vol_gaps(gaps: list[dict]) -> str:
    if not gaps:
        return "<p class=muted>Немає даних.</p>"
    rows = "".join(
        f"<tr><td class=l>{escape(g['coin'])} {'↓' if g['kind'] == 'touch_down' else '↑'}{g['level']:,.6g} "
        f"<a href='{escape(safe_url(g['url']) or '#', quote=True)}' target=_blank>{escape(g['venue'])}</a> <small>{g['days']:.0f} дн</small></td>"
        f"<td>{g['yes']:.3f}</td><td>{g['bet_vol']:.0%}</td><td>{g['opt_iv']:.0%}</td>"
        f"<td class={'good' if g['ratio'] > 1 else 'warn'}><b>{g['ratio']:.2f}×</b></td>"
        f"<td class=l><small>{escape(g['opt'])}</small></td></tr>" for g in gaps)
    return ("<p class=muted>σ ставки — волатильність, за якої ймовірність торкання дорівнює ціні YES (середина "
            "bid/ask). Більше 1× — ставка «вважає» ринок рухливішим за опціони: NO дорогий, тут шукати зворотний "
            "хедж. Менше 1× — YES дешевий відносно опціонів (дзеркальний хедж: YES + продаж опціону — рахується на вкладці <a href='sim.html#sec-mirror'>Симуляція</a>).</p>"
            "<div class=tbl><table><tr><th class=l>Контракт</th><th>YES</th><th>σ ставки</th><th>IV опціону</th>"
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
        detail = (f"<p><a class=open href='trade.html#/p/{r['id']}'>Відкрити сторінку угоди #{r['id']} →</a></p>"
                  + _plan(p) + (f"<ul>{events}</ul>" if events else "<p class=muted>Подій ще немає.</p>"))
        if r["status"] not in ("open", "pending", "cancelled"):
            try:
                v = json.loads(r["verify"]) if "verify" in r.keys() and r["verify"] else None
                detail = audit.html(audit.report(r, p, storage.get_marks(db, r["id"]), v)) + detail
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                pass                       # an old record without the fields: the plan and events only
        rows.append(_row(
            f"<td>#{r['id']}</td><td class=l>{escape(p['coin'])} {escape(p['contract']['title'])}<br>"
            f"<small>{escape(inst)}</small></td><td>{_ts(r['opened'])}</td><td>{escape(tracking.STATUS.get(r['status'], r['status']))}</td>"
            f"<td>{_f(p['capital'], '${:,.0f}')}</td>"
            f"<td>{_f(min(p['profit_not_touched'], p['profit_touched']), '${:,.2f}')}</td>"
            f"<td class={_cls(val)}>{_f(val, '${:,.2f}')}</td>", detail, 7))
    head = ("<tr><th>#</th><th class=l>Позиція</th><th>Відкрито</th><th>Статус</th><th>Капітал</th>"
            "<th>План мін.</th><th>P&L / MTM</th><th></th></tr>")
    return f"<div class=tbl><table>{head}{''.join(rows)}</table></div>" if rows else "<p class=muted>Ще немає.</p>"


def _btn(href: str | None, text: str, cls: str = "") -> str:
    href = safe_url(href)
    if not href:
        return ""
    return f"<a class='btn {cls}' href='{escape(href, quote=True)}' target=_blank rel=noopener>{text}</a>"


def _ago(ts: str) -> str:
    m = (datetime.now(UTC) - datetime.fromisoformat(ts)).total_seconds() / 60.0
    return "щойно" if m < 1 else f"{m:.0f} хв тому" if m < 120 else f"{m / 60:.0f} год тому"


def _status(run, health: dict) -> str:
    down = [_v(v) for v, h in health.items() if not h["ok"]]
    src = ("<span class='chip src'><span class=dot></span>усі джерела</span>" if not down else
           f"<span class='chip src' title='{escape(', '.join(down), quote=True)}'><span class='dot bad'></span>"
           f"<b>{len(down)}</b> не відповідає: {escape(', '.join(down))}</span>")
    return f"<span class=chip>скан <b data-ts='{escape(run["ts"], quote=True)}'>{_ago(run["ts"])}</b></span>{src}"


def _more(title: str, body: str) -> str:
    return f"<details class=more><summary>{title}</summary><div>{body}</div></details>"


def _section(title: str, sub: str, n: int, body: str, sid: str = "") -> str:
    ident = f" id={sid}" if sid else ""
    return (f"<section{ident}><h2>{title} <span class=n>{n}</span> <small class=muted>{sub}</small></h2>"
            f"{body}</section>")


GLOSSARY = """<p><b>Зворотний хедж.</b> NO на «ціна торкнеться H» + пут (H вниз) / кол (H вгору). Не торкнулось —
виграє NO; торкнулось — опціон у грошах, його продаємо. Гарантовано = гірша гілка мінус очікувана втрата днів без
покриття. H* — рівень, до якого опціон ще можна продати без збитку.</p>
<p><b>Між майданчиками.</b> YES на одному + NO на іншому дешевше за $1. Безпечний напрям — YES Polymarket + NO Kalshi.</p>
<p><b>Драбина рівнів.</b> На одному майданчику легша подія (нижчий рівень / довше вікно) дешевша за важчу:
YES легшої + NO важчої платять щонайменше $1.</p>
<p><b>Ставка проти спреду.</b> Kalshi «вище X о 08:00 UTC» + опціонний спред тієї ж експірації (запас 1 % на різницю
індексів); коротка нога потребує маржі. Буває близько 07:00–08:00 UTC.</p>
<p><b>Ліміт / маркет.</b> Ліміт — ордер чекає продавця (дешевше, виконання не гарантоване); маркет — з книги одразу.
У стаканах: синє — наш ліміт, зелене — рівні, які угода забирає повністю, жовте — частково.</p>"""


def render(db) -> str:
    run = storage.last_run(db)
    head = "<span class=chip>ще не було сканування</span>"
    body = secs = ""
    if run:
        opps = storage.run_opportunities(db, run["id"])
        had_prev = storage.previous_run(db, run["id"]) is not None
        for o in opps:
            o["new"] = had_prev and o.get("since") == run["ts"]
        hedges = [o for o in opps if o["strategy"] == "reverse_hedge" and o["passed"]]
        near = [o for o in opps if o["strategy"] == "reverse_hedge" and not o["passed"]]
        longs = sorted((o for o in near if o["days"] >= 60 and "APR" in (o.get("reject") or "")),
                       key=lambda o: -o["apr"])
        allcross = [o for o in opps if o["strategy"] == "cross_venue"]
        cross = [o for o in allcross if safe_cross(o["contract"], o.get("other_contract"))]          # same set as the channel
        risky = [o for o in allcross if not safe_cross(o["contract"], o.get("other_contract"))]
        digital = [o for o in opps if o["strategy"] == "digital_spread"]
        ladder = [o for o in opps if o["strategy"] == "ladder"]
        unlikely = [o for o in hedges + cross + ladder if o.get("fill") == fill.LOW]
        hedges, cross, ladder = ([o for o in x if o.get("fill") != fill.LOW] for x in (hedges, cross, ladder))
        deals = hedges + cross + digital + ladder
        mode = next((o.get("execution", "taker") for o in opps), "maker")
        health = json.loads(run["health"] or "{}")
        stats = json.loads(run["stats"] or "{}")
        spots = json.loads(run["spots"] or "{}")
        _CTX.update(rules=storage.get_rules(db), spots=spots)
        head = _status(run, health)
        best = max(deals, key=lambda o: o["min_profit"], default=None)
        best_apr = max((o["apr"] for o in deals if o["days"] >= 2), default=None)
        kpis = (f"<div class=kpis><div class=kpi><div class=l>Угод зараз</div><div class=v>{len(deals)}</div></div>"
                f"<div class=kpi><div class=l>Найбільше гарантовано</div><div class='v good'>"
                f"{_money(best['min_profit']) if best else '—'}</div></div>"
                f"<div class=kpi><div class=l>Найкращий APR</div><div class=v>{_f(best_apr, '{:.0%}')}</div></div>"
                f"<div class=kpi><div class=l>Перевірено пар</div><div class=v>{stats.get('pairs_checked', 0):,}"
                f"</div></div></div>")
        ticker = "<p class=ticker>" + " · ".join(
            f"{escape(k)} <b>{v:,.6g}</b>" for k, v in spots.items()) + "</p>"
        coins = sorted({o["coin"] for o in deals})
        bar = ("<div class=bar><button class=on onclick='flt(this)' data-c=''>Усі</button>" + "".join(
            f"<button onclick='flt(this)' data-c='{escape(c)}'>{escape(c)}</button>" for c in coins) + "</div>"
            if len(coins) > 1 else "")
        lt = storage.lifetimes(db, 3)
        life = (f"<p class=muted>Час життя угод (3 дні, {lt['n']} завершених): медіана {lt['median_min']:.0f} хв, "
                f"за один скан зникають {lt['single_share']:.0%}.</p>" if lt["n"] else "")
        hist = "".join(
            f"<tr><td class=l>{_ts(h['ts'])}</td><td>{h['n'] or 0}</td><td>{_f(h['best'], '{:.0%}')}</td>"
            f"<td>{json.loads(h['stats'] or '{}').get('contracts', '')}</td></tr>"
            for h in storage.history(db, 1)[:48])
        src_rows = "".join(
            f"<tr><td class=l>{_v(v)}</td><td>{h['n']}</td><td>{_f(h.get('sec'), '{:.0f} с')}</td><td class='l w'>"
            f"{'<span class=good>працює</span>' if h['ok'] else '<span class=bad>' + escape(h['error'][:120]) + '</span>'}"
            f"</td></tr>" for v, h in health.items())
        tech = (f"<p class=muted>Режим: {'лімітні ордери (maker)' if mode == 'maker' else 'маркет (taker)'} · "
                f"контрактів {stats.get('contracts', 0)} · опціонів {stats.get('options', 0):,} · оцінено пар "
                f"{stats.get('pairs_priced', 0)}</p>{life}"
                "<div class=tbl><table><tr><th class=l>Джерело</th><th>Записів</th><th>Час</th><th class=l>Стан</th>"
                f"</tr>{src_rows}</table></div><h4>Останні сканування</h4><div class=tbl><table><tr>"
                f"<th class=l>Час</th><th>Угод</th><th>Кращий APR</th><th>Контрактів</th></tr>{hist}</table></div>")
        secs = nav.sections([("sec-hedge", "Зворотний хедж", len(hedges)),
                             ("sec-cross", "Між майданчиками", len(cross))]
                            + ([("sec-ladder", "Драбина", len(ladder))] if ladder else [])
                            + ([("sec-digital", "Проти спреду", len(digital))] if digital else [])
                            + [("sec-more", "Більше", None)])
        body = (ticker + kpis + live.status() + bar
                + _section("Зворотний хедж", "NO на торкання + опціон", len(hedges), _hedge_rows(hedges),
                           "sec-hedge")
                + _section("Між майданчиками", "Polymarket ↔ Kalshi", len(cross), _pair_rows(cross), "sec-cross")
                + (_section("Драбина рівнів", "один майданчик: легша подія дешевша за важчу", len(ladder),
                            _pair_rows(ladder, ladder=True), "sec-ladder") if ladder else "")
                + (_section("Ставка проти спреду", "Kalshi «вище X» + опціонний спред, та сама експірація",
                            len(digital), _digital_rows(digital), "sec-digital") if digital else "")
                + "<section id=sec-more><h2>Більше</h2>"
                + (_more(f"Лімітка навряд чи виконається <span class=dim>{len(unlikely)}</span>",
                         "<p class=muted>Прибуткові лише за ціною, до якої продавці навряд чи опустяться за добу "
                         f"({fill.PCT[fill.LOW]}). У канал не потрапляють.</p>" + _unlikely(unlikely)) if unlikely else "")
                + _more(f"Майже пройшли <span class=dim>{len(near)}</span>", _near_rows(near[:15]))
                + (_more(f"Ризиковий напрям між майданчиками <span class=dim>{len(risky)}</span>",
                         "<p class=muted>YES Kalshi + NO Polymarket: торкання лише на Binance програє обидві ноги. "
                         "У канал не потрапляють.</p>" + _pair_rows(risky)) if risky else "")
                + (_more(f"Довгі ставки на 2027 рік: прибуткові, але APR нижчий за поріг "
                         f"<span class=dim>{len(longs)}</span>",
                         "<p class=muted>Прибуток у гіршій гілці додатний, але за рік це менше за мінімум у фільтрах. "
                         "Капітал заморожений до дедлайну. У канал не потрапляють.</p>" + _hedge_rows(longs))
                   if longs else "")
                + (_more(f"Опціон закінчується раніше за ставку <span class=dim>{len(stats['almost'])}</span>",
                         _almost(stats["almost"])) if stats.get("almost") else "")
                + _more("Розбіжність волатильності", _vol_gaps(stats.get("vol_gaps", [])))
                + _more("Стан сканера", tech)
                + _more("Як читати", GLOSSARY) + "</section>" + live.block(deals))
    now = datetime.now(UTC).strftime("%d.%m.%Y %H:%M")
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Crypto arb · ставки ↔ опціони</title>
{FONTS}<style>{CSS}{nav.CSS}{live.CSS}</style><script>{JS}{nav.JS}</script></head><body>
{nav.bar("deals", nav.counts(db), head)}{secs}<main data-v={live.version(JS, nav.JS, CSS)}>
{body}
<p class=foot>Згенеровано {now} UTC. Скринінг, не торговий сигнал. Рішення і виконання — вручну.
<a href="../">Турнірний сканер →</a></p>
</main>{live.script()}</body></html>"""


def export(db, out: str | Path) -> Path:
    from . import guide, sim  # noqa: PLC0415
    from .trade import write  # noqa: PLC0415

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(db), encoding="utf-8")
    write(db, out.parent)
    sim.write(db, out.parent)
    guide.write(db, out.parent)
    return out
