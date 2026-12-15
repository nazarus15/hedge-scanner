"""One navigation for the site's pages: a sticky top bar with the tabs (deals, my deals, simulation) and
their live counts; on a phone the tabs move to a bottom bar. Long pages add a row of section links that
follows the scroll."""

from __future__ import annotations

from html import escape

from . import storage

ICONS = {   # 20x20 line icons (stroke = currentColor)
    "deals": '<path d="M4 7h11l-3-3M16 13H5l3 3"/>',
    "mine": '<rect x="3" y="6" width="14" height="10" rx="2"/><path d="M7.5 6V4.5h5V6M3 10.5h14"/>',
    "sim": '<path d="M8 3h4M9 3v5l-4.5 7.5A1 1 0 0 0 5.4 17h9.2a1 1 0 0 0 .9-1.5L11 8V3"/><path d="M6.5 12.5h7"/>',
    "out": '<path d="M8 4H4v12h12v-4M11 3h6v6M17 3l-8 8"/>',
}
TABS = (("deals", "./", "Угоди", "1"), ("mine", "trade.html", "Мої угоди", "2"),
        ("sim", "sim.html", "Симуляція", "3"))


def icon(name: str) -> str:
    return (f"<svg class=ic viewBox='0 0 20 20' fill=none stroke=currentColor stroke-width=1.7 "
            f"stroke-linecap=round stroke-linejoin=round aria-hidden=true>{ICONS[name]}</svg>")


def counts(db) -> dict:
    """{'deals', 'mine', 'sim'}: deals shown now, the owner's open positions, open simulations."""
    from .channel import safe_cross  # noqa: PLC0415

    run = storage.last_run(db)
    deals = 0
    if run:
        for o in storage.run_opportunities(db, run["id"]):
            s = o.get("strategy")
            if s == "reverse_hedge" and o.get("passed"):
                deals += 1
            elif s == "cross_venue" and safe_cross((o.get("contract") or {}).get("venue", "")):
                deals += 1
            elif s in ("digital_spread", "ladder"):
                deals += 1
    live = ("open", "pending")
    mine = sum(1 for r in storage.my_positions(db, 500) if r["status"] in live)
    sim = sum(1 for r in storage.sim_positions(db, 1000) if r["status"] in live)
    return {"deals": deals, "mine": mine, "sim": sim}


def bar(active: str, n: dict | None = None, right: str = "") -> str:
    """The top bar. `active`: deals | mine | sim. `right`: page chips (status, settings)."""
    n = n or {}
    tabs = "".join(
        f"<a class='t{' on' if k == active else ''}' href='{href}' data-k={key}"
        f"{' aria-current=page' if k == active else ''} title='{label} (клавіша {key})'>{icon(k)}"
        f"<span class=lb>{label}</span>"
        + (f"<b class=cnt>{n[k]}</b>" if n.get(k) else "") + "</a>"
        for k, href, label, key in TABS)
    return (f"<nav class=topnav><div class=in><a class=brand href='./'><span class=logo>◆</span>"
            f"<span>Crypto arb</span></a><div class=tabsm role=tablist>{tabs}</div>"
            f"<div class=right>{right}<a class=ext href='../' title='Турнірний сканер'>{icon('out')}"
            f"<span class=lb>Турніри</span></a></div></div></nav>"
            f"<nav class=botnav aria-label='Вкладки'>{tabs}</nav>")


def sections(items: list[tuple[str, str, int | None]]) -> str:
    """A sticky row of in-page links [(id, title, count)]; the visible section is highlighted."""
    links = "".join(f"<a href='#{escape(i)}' data-s='{escape(i)}'>{escape(t)}"
                    + (f" <span>{c}</span>" if c is not None else "") + "</a>" for i, t, c in items)
    return f"<div class=secnav><div class=in>{links}</div></div>"


CSS = """
body{padding-top:0}
.topnav{position:sticky;top:0;z-index:50;background:rgba(10,13,19,.82);backdrop-filter:saturate(1.4) blur(12px);
-webkit-backdrop-filter:saturate(1.4) blur(12px);border-bottom:1px solid var(--line)}
.topnav .in{max-width:1320px;margin:0 auto;padding:0 20px;height:56px;display:flex;align-items:center;gap:18px}
.brand{display:flex;align-items:center;gap:8px;color:var(--fg);font-weight:700;font-size:15px;letter-spacing:-.01em;
white-space:nowrap}.brand:hover{text-decoration:none}
.logo{display:grid;place-items:center;width:26px;height:26px;border-radius:8px;background:var(--accbg);color:var(--acc);
font-size:13px}
.tabsm{display:flex;gap:4px;height:100%}
.tabsm .t{position:relative;display:flex;align-items:center;gap:8px;padding:0 14px;color:var(--mute);font-weight:500;
font-size:14px;border-radius:8px;margin:8px 0;transition:background .15s,color .15s}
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
.secnav .in{max-width:1320px;margin:0 auto;padding:8px 20px;display:flex;gap:6px;overflow-x:auto;scrollbar-width:none}
.secnav .in::-webkit-scrollbar{display:none}
.secnav a{flex:none;padding:5px 11px;border-radius:999px;border:1px solid var(--line);color:var(--mute);font-size:13px;
white-space:nowrap}.secnav a span{color:var(--dim);font-weight:600;margin-left:2px}
.secnav a:hover{color:var(--fg);text-decoration:none;border-color:var(--dim)}
.secnav a.on{background:var(--accbg);border-color:transparent;color:var(--acc)}.secnav a.on span{color:var(--acc)}
section[id],div[id^=sec-]{scroll-margin-top:112px}
.ptitle{font-size:20px;margin:18px 0 6px;letter-spacing:-.01em}
@media (max-width:760px){
.topnav .in{padding:0 12px;height:50px}.secnav{top:50px}.secnav .in{padding:8px 10px}
.tabsm{display:none}
.botnav{position:fixed;left:0;right:0;bottom:0;z-index:60;display:grid;grid-template-columns:repeat(3,1fr);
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
(function(){const keys={'1':'./','2':'trade.html','3':'sim.html'};
addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey||/INPUT|TEXTAREA|SELECT/.test((e.target||{}).tagName||''))return;
const h=keys[e.key];if(h){location.href=h}});
addEventListener('DOMContentLoaded',()=>{const links=[...document.querySelectorAll('.secnav a')];if(!links.length)return;
const m=new Map(links.map(a=>[a.dataset.s,a]));const seen=new Map();
const io=new IntersectionObserver(es=>{es.forEach(e=>seen.set(e.target.id,e.isIntersecting?e.boundingClientRect.top:null));
let best=null,top=1e9;seen.forEach((t,id)=>{if(t!==null&&Math.abs(t)<top){top=Math.abs(t);best=id}});
if(best){links.forEach(a=>a.classList.toggle('on',a.dataset.s===best));const a=m.get(best);
a&&a.parentElement.scrollTo({left:a.offsetLeft-24,behavior:'smooth'})}},{rootMargin:'-120px 0px -55% 0px'});
m.forEach((_,id)=>{const el=document.getElementById(id);el&&io.observe(el)})})})();
"""
