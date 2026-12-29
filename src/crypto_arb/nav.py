"""One navigation for the site's pages: a sticky top bar with the tabs (deals, my deals, simulation) and
their live counts; on a phone the tabs move to a bottom bar. Long pages add a row of section links that
follows the scroll."""

from __future__ import annotations

from html import escape

from . import storage
from .models import safe_cross

ICONS = {   # 20x20 line icons (stroke = currentColor)
    "deals": '<path d="M4 7h11l-3-3M16 13H5l3 3"/>',
    "mine": '<rect x="3" y="6" width="14" height="10" rx="2"/><path d="M7.5 6V4.5h5V6M3 10.5h14"/>',
    "sim": '<path d="M8 3h4M9 3v5l-4.5 7.5A1 1 0 0 0 5.4 17h9.2a1 1 0 0 0 .9-1.5L11 8V3"/><path d="M6.5 12.5h7"/>',
    "guide": '<path d="M10 5.5C8.5 4.3 6 4 3 4v11c3 0 5.500.3 7 1.500 1.500-1.200 4-1.500 7-1.500V4c-3 0-5.500.3-7 1.500zM10 5.500v11"/>',
    "out": '<path d="M8 4H4v12h12v-4M11 3h6v6M17 3l-8 8"/>',
}
TABS = (("deals", "./", "Угоди", "1"), ("mine", "trade.html", "Мої угоди", "2"),
        ("sim", "sim.html", "Симуляція", "3"), ("guide", "guide.html", "Гайд", "4"))


def icon(name: str) -> str:
    return (f"<svg class=ic viewBox='0 0 20 20' fill=none stroke=currentColor stroke-width=1.7 "
            f"stroke-linecap=round stroke-linejoin=round aria-hidden=true>{ICONS[name]}</svg>")


def counts(db) -> dict:
    """{'deals', 'mine', 'sim'}: deals shown now, the owner's open positions, open simulations."""
    run = storage.last_run(db)
    deals = 0
    if run:
        for o in storage.run_opportunities(db, run["id"]):
            s = o.get("strategy")
            if o.get("fill") == "low":       # listed apart, folded
                continue
            if s == "reverse_hedge" and o.get("passed"):
                deals += 1
            elif s == "cross_venue" and safe_cross(o.get("contract") or {}, o.get("other_contract")):
                deals += 1
            elif s in ("digital_spread", "ladder"):
                deals += 1
    live = ("open", "pending")
    mine = sum(1 for r in storage.my_positions(db, 500) if r["status"] in live)
    sim = sum(1 for r in storage.sim_positions(db, 1000) if r["status"] in live)
    return {"deals": deals, "mine": mine, "sim": sim}


def bar(active: str, n: dict | None = None, right: str = "") -> str:
    """The top bar. `active`: deals | mine | sim | guide. `right`: page chips (status, settings)."""
    n = n or {}
    tabs = "".join(
        f"<a class='t{' on' if k == active else ''}' href='{href}' data-k={key}"
        f"{' aria-current=page' if k == active else ''} title='{label} (клавіша {key})'>{icon(k)}"
        f"<span class=lb>{label}</span>"
        + (f"<b class=cnt>{n[k]}</b>" if n.get(k) else "") + "</a>"
        for k, href, label, key in TABS)
    return (f"<script>{EARLY}</script><nav class=topnav><div class=in><a class=brand href='./'><span class=logo>◆</span>"
            f"<span>Crypto arb</span></a><div class=tabsm role=tablist>{tabs}</div>"
            f"<div class=right>{right}<button class=vsw onclick='vsw()' title='Мобільна / повна версія'>"
            f"<span class=vm>📱</span><span class=vd>🖥</span></button>"
            f"<a class=ext href='../' title='Турнірний сканер'>{icon('out')}"
            f"<span class=lb>Турніри</span></a></div></div></nav>"
            f"<nav class=botnav aria-label='Вкладки'>{tabs}</nav>")


# The mobile version: chosen by the switch in the top bar (remembered), else by the screen width. On a phone
# the full version is the desktop layout zoomed out (viewport 1100 px); on a computer the mobile one is a
# narrow column. Mobile: tables become cards (each cell labelled with its column), wide blocks fit the screen.
EARLY = ("(function(){var v=localStorage.getItem('view'),m=v?v==='m':innerWidth<=760;"
         "document.documentElement.classList.add(m?'mob':'desk');"
         "if(!m&&innerWidth<=760){var t=document.querySelector('meta[name=viewport]');"
         "var k=Math.min(screen.width,innerWidth)/1100;"
         "t&&t.setAttribute('content','width=1100,initial-scale='+k.toFixed(3)+',minimum-scale='+k.toFixed(3))}})();")


def sections(items: list[tuple[str, str, int | None]]) -> str:
    """A sticky row of in-page links [(id, title, count)]; the visible section is highlighted."""
    links = "".join(f"<a href='#{escape(i)}' data-s='{escape(i)}'>{escape(t)}"
                    + (f" <span>{c}</span>" if c is not None else "") + "</a>" for i, t, c in items)
    return f"<div class=secnav><div class=in>{links}</div></div>"


CSS = """
body{padding-top:0}
.topnav{position:sticky;top:0;z-index:50;background:rgba(10,13,19,.82);backdrop-filter:saturate(1.4) blur(12px);
-webkit-backdrop-filter:saturate(1.4) blur(12px);border-bottom:1px solid var(--line)}
.topnav .in{max-width:1900px;margin:0 auto;padding:0 28px;height:56px;display:flex;align-items:center;gap:18px}
.brand{display:flex;align-items:center;gap:8px;color:var(--fg);font-weight:700;font-size:15px;letter-spacing:-.01em;
white-space:nowrap}.brand:hover{text-decoration:none}
.logo{display:grid;place-items:center;width:26px;height:26px;border-radius:8px;background:var(--accbg);color:var(--acc);
font-size:13px}
.tabsm{display:flex;gap:4px;height:100%}
.tabsm .t{position:relative;display:flex;align-items:center;gap:8px;padding:0 14px;color:var(--mute);font-weight:500;
font-size:14px;border-radius:8px;margin:8px 0;transition:background .15s,color .15s;white-space:nowrap}
.tabsm .t:hover{background:var(--panel2);color:var(--fg);text-decoration:none}
.tabsm .t.on{color:var(--fg);background:var(--panel2)}
.tabsm .t.on::after{content:"";position:absolute;left:12px;right:12px;bottom:-8px;height:2px;border-radius:2px;
background:var(--acc)}
.ic{width:18px;height:18px;flex:none}
.cnt{min-width:20px;height:20px;padding:0 6px;border-radius:10px;background:var(--accbg);color:var(--acc);
font-size:11px;font-weight:700;display:inline-grid;place-items:center}
.t.on .cnt{background:var(--acc);color:#fff}
.topnav .right{margin-left:auto;display:flex;align-items:center;gap:8px}
.botnav{display:none}
.ext{display:flex;align-items:center;gap:6px;color:var(--mute);font-size:13px;padding:6px 10px;border-radius:8px}
.ext:hover{background:var(--panel2);color:var(--fg);text-decoration:none}
.secnav{position:sticky;top:56px;z-index:40;background:rgba(10,13,19,.9);backdrop-filter:blur(10px);
-webkit-backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.secnav .in{max-width:1900px;margin:0 auto;padding:8px 28px;display:flex;gap:6px;overflow-x:auto;scrollbar-width:none}
.secnav .in::-webkit-scrollbar{display:none}
.secnav a{flex:none;padding:5px 11px;border-radius:999px;border:1px solid var(--line);color:var(--mute);font-size:13px;
white-space:nowrap}.secnav a span{color:var(--dim);font-weight:600;margin-left:2px}
.secnav a:hover{color:var(--fg);text-decoration:none;border-color:var(--dim)}
.secnav a.on{background:var(--accbg);border-color:transparent;color:var(--acc)}.secnav a.on span{color:var(--acc)}
section[id],div[id^=sec-]{scroll-margin-top:112px}
.ptitle{font-size:20px;margin:18px 0 6px;letter-spacing:-.01em}
.vsw{display:grid;place-items:center;width:34px;height:30px;border-radius:8px;border:1px solid var(--line);
background:transparent;color:var(--fg);font-size:15px;cursor:pointer;padding:0}.vsw:hover{background:var(--panel2)}
.mob .vsw .vd,.desk .vsw .vm{display:none}
html.mob main{max-width:560px;margin-left:auto;margin-right:auto}
.mob .tbl{background:none;border:0;overflow:visible}
.mob table.scen td:not(.num),.mob .scen td:not(.num){overflow-wrap:anywhere;white-space:normal}.mob .panel{overflow-x:auto}
.mob .tbl table,.mob .tbl tbody,.mob .tbl tr,.mob .tbl td{display:block;width:auto}
.mob .tbl tr:has(>th){display:none}
.mob .tbl tr{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin:0 0 10px;
display:grid;grid-template-columns:1fr 1fr;gap:6px 12px}
.mob .tbl tr>td{padding:0;border:0;text-align:left;white-space:normal;min-width:0;overflow-wrap:anywhere}
.mob .tbl tr>td:first-child{grid-column:1/-1;font-size:15px}
.mob .tbl tr>td[colspan]{grid-column:1/-1}
.mob .tbl td[data-l]::before{content:attr(data-l);display:block;font-size:10.5px;text-transform:uppercase;
letter-spacing:.05em;color:var(--mute);font-weight:500}
.mob .tbl td:empty,.mob .tbl td.tg{display:none}
.mob .tbl tr.det{display:block;margin-top:-6px}.mob .tbl tr.det[hidden]{display:none}
.mob .tbl tr.det>td{display:block}
.mob .detin{width:auto;position:static}
.mob .tbl .book table{display:table;width:100%}.mob .tbl .book tbody{display:table-row-group}
.mob .tbl .book tr,.mob .tbl .book tr:has(>th){display:table-row;background:none;border:0;padding:0}
.mob .tbl .book tr>th,.mob .tbl .book tr>td,.mob .tbl .book tr>td:first-child{display:table-cell;padding:4px 2px;text-align:right;
font-size:10.5px;white-space:nowrap;letter-spacing:0;border-bottom:1px solid var(--line)}
.mob .tbl .book tr:not(.ours)>:nth-child(6){display:none}.mob .tbl .book tr>th{font-size:9px;text-transform:none}.mob .tbl .book{padding:6px}
.mob .tbl .book tr.take td{background:var(--take)}.mob .tbl .book tr.part td{background:var(--part)}.mob .tbl .book tr.ours td{background:var(--ours)}
.mob .kpis{grid-template-columns:1fr 1fr}
.mob main img,.mob main svg,.mob main pre{max-width:100%}
.mob .au-grid{grid-template-columns:1fr 1fr}
@media (min-width:761px) and (max-width:1000px){.topnav .in{gap:8px;padding:0 14px}.tabsm .t{padding:0 7px;gap:5px}
.brand span:last-child,.ext .lb,.topnav .right .src{display:none}.topnav .right{gap:5px}}
@media (max-width:760px){
.topnav .in{padding:0 12px;height:50px}.secnav{top:50px}.secnav .in{padding:8px 10px}
.tabsm{display:none}
.botnav{position:fixed;left:0;right:0;bottom:0;z-index:60;display:grid;grid-template-columns:repeat(4,1fr);
padding:6px 6px calc(6px + env(safe-area-inset-bottom));background:rgba(10,13,19,.94);
backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-top:1px solid var(--line)}
.botnav .t{position:relative;display:flex;flex-direction:column;align-items:center;gap:3px;padding:6px 0;
font-size:11px;font-weight:500;color:var(--mute)}.botnav .t:hover{text-decoration:none}
.botnav .t.on{color:var(--acc)}.botnav .ic{width:22px;height:22px}
.botnav .cnt{position:absolute;top:0;left:calc(50% + 6px);min-width:17px;height:17px;font-size:10px;padding:0 4px}
.ext .lb{display:none}.topnav .right .src{display:none}.brand span:last-child{display:none}
body{padding-bottom:76px}
}
"""

JS = """
function vsw(){const m=document.documentElement.classList.contains('mob');localStorage.setItem('view',m?'d':'m');
location.reload()}
function mobLabels(root){(root||document).querySelectorAll('.tbl table').forEach(t=>{const h=t.querySelector('tr');
if(!h||!h.querySelector('th'))return;const names=[...h.children].map(x=>x.textContent.trim());
t.querySelectorAll('tr').forEach(r=>{if(r===h||r.classList.contains('det')||r.closest('table')!==t||t.closest('.book'))return;let i=0;
[...r.children].forEach(c=>{const n=names[i]||'';if(n&&i>0&&!c.dataset.l)c.dataset.l=n;i+=+(c.getAttribute('colspan')||1)})})})}
addEventListener('DOMContentLoaded',()=>{mobLabels();new MutationObserver(()=>mobLabels()).observe(document.body,
{childList:true,subtree:true})});
(function(){const keys={'1':'./','2':'trade.html','3':'sim.html','4':'guide.html'};
addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey||/INPUT|TEXTAREA|SELECT/.test((e.target||{}).tagName||''))return;
const h=keys[e.key];if(h){location.href=h}});
let io;window.secSpy=()=>{if(io)io.disconnect();const links=[...document.querySelectorAll('.secnav a')];if(!links.length)return;
const m=new Map(links.map(a=>[a.dataset.s,a]));const seen=new Map();
io=new IntersectionObserver(es=>{es.forEach(e=>seen.set(e.target.id,e.isIntersecting?e.boundingClientRect.top:null));
let best=null,top=1e9;seen.forEach((t,id)=>{if(t!==null&&Math.abs(t)<top){top=Math.abs(t);best=id}});
if(best){links.forEach(a=>a.classList.toggle('on',a.dataset.s===best));const a=m.get(best);
a&&a.parentElement.scrollTo({left:a.offsetLeft-24,behavior:'smooth'})}},{rootMargin:'-120px 0px -55% 0px'});
m.forEach((_,id)=>{const el=document.getElementById(id);el&&io.observe(el)})};addEventListener('DOMContentLoaded',secSpy)})();
"""
