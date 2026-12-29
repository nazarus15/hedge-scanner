"""The trade window (site/arb/trade.html): enter a deal for any share of the signal, then track and manage
the position — all on the site.

The page is static (GitHub Pages). Numbers come from the scan (data built here, embedded in the page and
also written to trade.json, which the open page re-reads). What the owner does — enter, change the amount
or the entry prices, close a part or all — the page writes as an action into actions.json on the repo's
`owner` branch with the owner's GitHub token (kept only in their browser). The next scan applies it
(manage.apply) and publishes the result here. Tracking only: nothing trades.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from html import escape

from . import audit, nav, rules, scenarios, storage, tracking
from .models import option_url, safe_url

log = logging.getLogger(__name__)
REPO = "nazarus15/hedge-scanner"
BRANCH = "owner"
NAMES = {"reverse_hedge": "Зворотний хедж", "cross_venue": "Між майданчиками", "ladder": "Драбина рівнів",
         "digital_spread": "Ставка проти спреду", "mirror_hedge": "Дзеркальний хедж ⚠️",
         "futures_hedge": "Ставка + ф'ючерс ⚠️"}
VENUE = {"polymarket": "Polymarket", "kalshi": "Kalshi", "deribit": "Deribit", "okx": "OKX", "bybit": "Bybit",
         "binance": "Binance"}


def _name(p: dict) -> str:
    c = p["contract"]
    return f"{p['coin']} {'↓' if c['kind'] == 'touch_down' else '↑'}{c['level']:,.6g}"


def _legs(p: dict) -> list[dict]:
    """The orders of the plan, each with a link to where it is placed."""
    out = []
    for i, lg in enumerate(p["legs"]):
        if lg["venue"] in ("polymarket", "kalshi"):
            url = (p.get("other") or {}).get("url") if i == 1 and "other" in p else p["contract"].get("url")
        else:
            url = option_url(lg["venue"], lg["instrument"], p["coin"])
        out.append({"venue": VENUE.get(lg["venue"], lg["venue"]), "instrument": lg["instrument"],
                    "side": lg["side"], "outcome": lg["outcome"], "qty": lg["qty"], "price": lg["limit_price"],
                    "cost": lg["est_cost_usd"], "fee": lg["est_fee_usd"], "url": safe_url(url)})
    return out


def _common(p: dict) -> dict:
    return {
        "name": _name(p), "coin": p["coin"], "strategy": p["strategy"],
        "strategy_ua": NAMES.get(p["strategy"], p["strategy"]),
        "venue": VENUE.get(p["contract"]["venue"], p["contract"]["venue"]),
        "title": p["contract"]["title"], "url": safe_url(p["contract"].get("url")),
        "window_end": p["contract"]["window_end"], "kind": p["contract"]["kind"], "level": p["contract"]["level"],
        "capital": p["capital"], "min_profit": tracking.plan_min(p), "profit_nt": p["profit_not_touched"],
        "profit_t": p["profit_touched"], "apr": p.get("apr", 0.0), "days": p.get("days", 0.0),
        "n": p["n"], "q2": tracking.second_qty(p), "limits": tracking.limits(p), "orders": _legs(p),
        "leg_names": tracking.leg_names(p), "recovery": p.get("recovery_level"), "anchor": p.get("anchor"),
        "execution": p.get("execution"),
    }


def data(db, now: datetime | None = None) -> dict:
    """Everything the trade window shows: the deals of the last 48 h, the positions, applied actions."""
    now = now or datetime.now(UTC)
    run = storage.last_run(db)
    current = set()
    if run:
        current = {o.get("anchor") for o in storage.run_opportunities(db, run["id"]) if o.get("passed")}
    deals = []
    for r in db.execute("SELECT * FROM deals ORDER BY ts DESC").fetchall():
        p = json.loads(r["plan"])
        if datetime.fromisoformat(p["contract"]["window_end"]) <= now:
            continue
        deals.append(_common(p) | {"seen": r["ts"], "live": r["anchor"] in current, "anchor": r["anchor"],
                                   "branches": tracking.branches(p)})
    deals.sort(key=lambda d: (not d["live"], -d["apr"]))
    rows = storage.my_positions(db, 500)
    positions = [_position(db, r, now) for r in rows]
    # the scanner's own positions (auto, simulation): not the owner's, read-only, opened from the sim tab
    others = []
    for r in _others(db):
        try:
            others.append(_position(db, r, now) | {"source": r["source"]})
        except (KeyError, TypeError, ValueError) as e:      # an odd old plan must not stop the export
            log.warning("trade page: position %s skipped: %s", r["id"], e)
    applied = [{"id": a["id"], "ts": a["ts"], "ok": bool(a["ok"]), "result": a["result"]}
               for a in storage.applied_rows(db)]
    return {"generated": storage.iso(now), "scan": run["ts"] if run else None, "repo": REPO, "branch": BRANCH,
            "deals": deals, "positions": positions, "others": others, "summary": tracking.summary(rows), "applied": applied,
            "nav": nav.counts(db)}


def _position(db, r, now: datetime) -> dict:
    st = tracking.stats(r, storage.get_marks(db, r["id"]), now)
    p = st.pop("plan")
    return st | _common(p) | {"signal_capital": p.get("signal_capital"), "mtm": r["mtm"],
                              "option": (p.get("option") or {}).get("instrument"), "invalid": audit.invalid(p)}


def _others(db) -> list:
    return db.execute("SELECT * FROM paper_positions WHERE source != 'manual' AND status != 'cancelled' "
                      "ORDER BY id DESC LIMIT 300").fetchall()


def page(d: dict) -> str:
    from .export import CSS, FONTS  # noqa: PLC0415 - export imports this module

    blob = json.dumps(d, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Мої угоди · Crypto arb</title>
{FONTS}<style>{CSS}{TRADE_CSS}{MODAL_CSS}{nav.CSS}{audit.CSS}</style></head><body>
{nav.bar("mine", d.get("nav"), "<span class=chip id=upd></span><button class='chip set' onclick=settings()>⚙ Доступ</button>")}
<main><div id=toast></div><div id=app></div>
<p class=foot>Трекінг, не торгівля: інструмент нічого не купує і не продає. Рішення і виконання — вручну.</p>
</main><div id=modal hidden></div>
<script id=data type=application/json>{blob}</script><script>{TRADE_JS.replace('/*GH*/', GH_JS)}{nav.JS}</script></body></html>"""


def checks(db, now: datetime | None = None) -> dict:
    """{anchor: {'checks'}, 'p<id>': {'checks', 'verify'}}: the conditions of every deal of the window and
    of the owner's positions, and how each closed position settled (read by the page when opened)."""
    now = now or datetime.now(UTC)
    run = storage.last_run(db)
    spots = json.loads(run["spots"] or "{}") if run else {}
    out = {}
    for r in db.execute("SELECT anchor, plan FROM deals").fetchall():
        p = json.loads(r["plan"])
        if datetime.fromisoformat(p["contract"]["window_end"]) > now:
            out[r["anchor"]] = {"checks": rules.check(p, None, spots.get(p["coin"]), now),
                                "scen": _scen(p)}
    for r in [*storage.my_positions(db, 500), *_others(db)]:
        p = json.loads(r["plan"])
        live = r["status"] in tracking.LIVE
        v = json.loads(r["verify"]) if r["verify"] else None
        try:
            out[f"p{r['id']}"] = {"checks": rules.check(p, None, spots.get(p["coin"]) if live else None, now),
                                  "verify": v, "scen": _scen(p),
                                  "audit": None if live or r["status"] == "cancelled" else
                                  audit.report(r, p, storage.get_marks(db, r["id"]), v)}
        except (KeyError, TypeError, ValueError) as e:      # an odd old plan must not stop the export
            log.warning("checks: position %s skipped: %s", r["id"], e)
    return out


def _scen(p: dict) -> dict | None:
    """Settlement scenarios of the plan at its capital (the page scales them by the amount entered)."""
    try:
        return {"cap": p["capital"], "rows": scenarios.of(p)}
    except (KeyError, TypeError, ValueError):
        return None


def write(db, out_dir, now: datetime | None = None) -> None:
    d = data(db, now)
    (out_dir / "trade.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    (out_dir / "checks.json").write_text(json.dumps(checks(db, now), ensure_ascii=False), encoding="utf-8")
    (out_dir / "trade.html").write_text(page(d), encoding="utf-8")


def esc(s: str) -> str:
    return escape(s, quote=True)


MODAL_CSS = """
label.f{display:block;font-size:12px;color:var(--mute);margin:12px 0 5px;text-transform:uppercase;letter-spacing:.05em}
input.i,textarea.i{width:100%;box-sizing:border-box;background:var(--bg);color:var(--fg);border:1px solid var(--line);
border-radius:8px;padding:11px 12px;font:500 16px 'JetBrains Mono',monospace}
input.i:focus,textarea.i:focus{outline:none;border-color:var(--acc)}textarea.i{font:14px Inter,sans-serif;min-height:70px}
#toast{position:fixed;right:16px;bottom:16px;z-index:95;display:flex;flex-direction:column;gap:8px}
#toast div{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:12px 16px;
font-size:14px;max-width:380px;box-shadow:0 8px 30px rgba(0,0,0,.4)}
#modal{position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:90}
#modal[hidden]{display:none}#modal>div{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:22px;max-width:560px;width:92%}
"""

TRADE_CSS = """
a.home{color:inherit;text-decoration:none}.set{cursor:pointer;font:inherit}
.crumbs{margin:14px 0 6px;color:var(--mute);font-size:13px}.crumbs a{color:var(--acc)}
.hero{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;margin:6px 0 14px}
.hero h2{font-size:24px;margin:0;letter-spacing:-.01em}.hero .sub{font-size:13px}
.grid{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(320px,1fr);gap:16px;align-items:start}
@media(max-width:980px){.grid{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:16px}
table.scen{width:100%;border-collapse:collapse;font-size:13px}table.scen td{padding:7px 6px;border-top:1px solid var(--line);vertical-align:top}
table.scen tr:first-child td{border-top:0}table.scen td:first-child{width:22px}table.scen td.num{text-align:right;white-space:nowrap;font-weight:600}
table.scen .pos{color:var(--good)}table.scen .neg{color:var(--bad)}
.panel h3{margin:0 0 12px;font-size:13px;text-transform:uppercase;letter-spacing:.07em;color:var(--mute)}
.kvs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
.kvs.k4{grid-template-columns:repeat(4,minmax(0,1fr))}.kvs.k6{grid-template-columns:repeat(6,minmax(0,1fr))}
@media(max-width:800px){.kvs,.kvs.k4,.kvs.k6{grid-template-columns:repeat(2,1fr)}}
.kv .v{font-size:22px}.big .kv .v{font-size:26px}
input[type=range]{width:100%;accent-color:var(--good);height:28px}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.btn.wide{width:100%;justify-content:center;padding:14px 16px;font-size:16px;margin:14px 0 0}
.btn[disabled]{opacity:.45;cursor:not-allowed}.btn.danger{background:var(--bad);border-color:var(--bad);color:#fff}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}
.tabs button{font:600 14px Inter,sans-serif;padding:9px 14px;border-radius:8px;border:1px solid var(--line);
background:var(--panel2);color:var(--fg);cursor:pointer}.tabs button.on{border-color:var(--acc);color:var(--acc)}
.prev{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-top:12px}
.prev .r{display:flex;justify-content:space-between;padding:3px 0;font-size:14px}
.prev .r b{font-family:'JetBrains Mono',monospace}
.note{font-size:13px;color:var(--mute);margin:8px 0 0}.warnbox{color:var(--warn);font-size:13px;margin-top:8px}
.pending{border:1px dashed var(--warn);border-radius:10px;padding:10px 14px;margin:0 0 14px;color:var(--warn);font-size:14px}
.chart{width:100%;height:auto;display:block}.chart text{fill:var(--mute);font:11px 'JetBrains Mono',monospace}
.tl{list-style:none;padding:0;margin:0}.tl li{padding:7px 0;border-bottom:1px solid var(--line);font-size:14px}
.tl li .t{color:var(--mute);font:12px 'JetBrains Mono',monospace;margin-right:8px}
.plist{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}
.pc{display:block;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;
color:inherit;text-decoration:none}.pc:hover{border-color:var(--acc)}.pc .v{font-size:22px;font-weight:600}
.dl tr{cursor:pointer}.dl tr:hover td{background:var(--panel2)}
.ok{color:var(--good)}.dim2{color:var(--mute)}
"""

# Writing an action to actions.json on the owner branch (also used by the simulation settings, sim.py).
# Needs D = {repo, branch} and render() on the page.
GH_JS = r"""
const LS=localStorage,TOK='arb_gh_token',Q='arb_queue';
const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const queue=()=>JSON.parse(LS[Q]||'[]'),saveQ=q=>LS[Q]=JSON.stringify(q);
function toast(t,ms=5000){const e=document.createElement('div');e.innerHTML=t;$('#toast').appendChild(e);setTimeout(()=>e.remove(),ms)}
const KIND={enter:'зайти',amount:'змінити суму',prices:'ціни входу',reduce:'закрити частково',close:'закрити',note:'нотатка',sim_settings:'налаштування симуляції'};
// ---- GitHub: actions.json on the owner branch ----
const API=`https://api.github.com/repos/${D.repo}/contents/actions.json`;
const b64e=s=>{const u=new TextEncoder().encode(s);let b='';for(let i=0;i<u.length;i+=32768)b+=String.fromCharCode(...u.subarray(i,i+32768));return btoa(b)},b64d=s=>new TextDecoder().decode(Uint8Array.from(atob(s.replace(/\n/g,'')),c=>c.charCodeAt(0)));
async function gh(method,url,body){const r=await fetch(url,{method,headers:{Authorization:'Bearer '+LS[TOK],Accept:'application/vnd.github+json'},body:body?JSON.stringify(body):undefined,cache:'no-store'});return r}
async function readActions(){const r=await gh('GET',API+'?ref='+D.branch+'&t='+Date.now());if(r.status===404)return{list:[],sha:undefined};
if(!r.ok)throw new Error('GitHub '+r.status+(r.status===401?': токен недійсний':r.status===403?': токену бракує прав Contents':''));const j=await r.json();return{list:JSON.parse(b64d(j.content)||'[]'),sha:j.sha}}
async function push(a){for(let i=0;i<3;i++){const{list,sha}=await readActions();const keep=list.filter(x=>Date.now()-new Date(x.ts)<60*864e5).slice(-400);
if(!keep.some(x=>x.id===a.id))keep.push(a);const r=await gh('PUT',API,{message:'trade: '+a.kind+' '+(a.cid||a.pid||a.anchor||''),content:b64e(JSON.stringify(keep,null,1)),branch:D.branch,sha});
if(r.ok)return true;if(r.status!==409&&r.status!==422){const t=await r.text();throw new Error('GitHub '+r.status+' '+t.slice(0,120))}}throw new Error('конфлікт запису, спробуй ще раз')}
async function act(a){if(!LS[TOK]){settings();return false}a.id='a'+Date.now().toString(36)+Math.random().toString(36).slice(2,6);a.ts=new Date().toISOString();
const q=queue();q.push(a);saveQ(q);render();try{await push(a);a.sent=true;saveQ(queue().map(x=>x.id===a.id?a:x));
toast(`✅ ${esc(KIND[a.kind])}: записано. Застосується з наступним сканом (до ~5 хв) — сторінка оновиться сама.`)}catch(e){saveQ(queue().filter(x=>x.id!==a.id));toast('⚠️ Не записано: '+esc(e.message),9000);render();return false}render();return true}
function settings(){const has=!!LS[TOK];$('#modal').hidden=false;$('#modal').innerHTML=`<div><h3 style="margin-top:0">Доступ для керування</h3>
<p>Дії з угодами (зайти, змінити, закрити) сайт записує у файл <code>actions.json</code> гілки <code>${esc(D.branch)}</code> твого репозиторію. Для цього потрібен твій GitHub-токен — він зберігається <b>лише в цьому браузері</b>.</p>
<ol class=note style="color:var(--fg)"><li>GitHub → Settings → Developer settings → <b>Fine-grained tokens</b> → Generate.</li><li>Repository access: <b>Only select repositories</b> → <code>${esc(D.repo)}</code>.</li><li>Permissions → Repository → <b>Contents: Read and write</b>. Більше нічого.</li></ol>
<label class=f>Токен</label><input class=i id=tok type=password placeholder="github_pat_…" value="${has?'••••••••':''}">
<div style="display:flex;gap:8px;margin-top:14px"><button class='btn go' onclick="saveTok()">Зберегти і перевірити</button>${has?`<button class='btn bad' onclick="delete localStorage['${TOK}'];closeM();toast('Токен видалено з браузера')">Видалити</button>`:''}<button class=btn onclick="closeM()">Закрити</button></div>
<p class=note>Репозиторій публічний: записані дії (суми, ціни) видно в ньому, як і цю сторінку.</p></div>`}
function closeM(){$('#modal').hidden=true}
async function saveTok(){const v=$('#tok').value.trim();if(v&&!v.startsWith('••'))LS[TOK]=v;try{await readActions();closeM();toast('✅ Доступ працює');render()}catch(e){toast('⚠️ '+esc(e.message),9000)}}
"""

TRADE_JS = r"""
const D0=JSON.parse(document.getElementById('data').textContent);let D=D0;
/*GH*/
const usd=x=>x==null||isNaN(x)?'—':(x<0?'−':'+')+'$'+Math.abs(x).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const money=x=>x==null?'—':'$'+Number(x).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const pct=(x,d=2)=>x==null||!isFinite(x)?'—':(x*100).toFixed(d)+'%',spct=x=>x==null||!isFinite(x)?'—':(x>=0?'+':'')+(x*100).toFixed(2)+'%';
const num=(x,d=4)=>x==null?'—':Number(x).toLocaleString('en-US',{maximumSignificantDigits:d+2});
const cls=x=>x==null?'':x>0?'good':x<0?'bad':'';
const dt=s=>{if(!s)return'—';const d=new Date(s);return d.toLocaleString('uk-UA',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})};
const ago=s=>{const m=(Date.now()-new Date(s))/6e4;return m<1?'щойно':m<120?Math.round(m)+' хв тому':Math.round(m/60)+' год тому'};
const kv=(l,v,s='',c='')=>`<div class=kv><div class=l>${l}</div><div class='v ${c}'>${v}</div>${s?`<div class=sub>${s}</div>`:''}</div>`;
function appliedMap(){const m={};(D.applied||[]).forEach(a=>m[a.id]=a);return m}
function pendingFor(ref){const m=appliedMap();return queue().filter(a=>!m[a.id]&&(String(a.cid)===String(ref)||String(a.pid)===String(ref)))}
function findPos(ref){return[...D.positions,...(D.others||[])].find(p=>String(p.id)===String(ref)||(p.cid&&p.cid===String(ref)))}
// ---- charts ----
function chart(pts,o={}){if(!pts||pts.length<2)return`<p class=note>Графік з'явиться після кількох сканів.</p>`;const W=640,H=o.h||190,L=58,R=12,T=12,B=24;
const ts=pts.map(p=>new Date(p[0]).getTime()),vs=pts.map(p=>p[1]);let lo=Math.min(...vs),hi=Math.max(...vs);(o.refs||[]).forEach(r=>{if(r.v!=null){lo=Math.min(lo,r.v);hi=Math.max(hi,r.v)}});
if(o.zero){lo=Math.min(lo,0);hi=Math.max(hi,0)}const pad=(hi-lo)*.08||Math.abs(hi)*.01||1;lo-=pad;hi+=pad;const t0=ts[0],t1=ts[ts.length-1]||t0+1;
const x=t=>L+(t-t0)/((t1-t0)||1)*(W-L-R),y=v=>T+(hi-v)/(hi-lo)*(H-T-B),f=o.fmt||(v=>num(v));
let s=`<svg class=chart viewBox="0 0 ${W} ${H}">`;for(let i=0;i<=3;i++){const v=lo+(hi-lo)*i/3;s+=`<line x1=${L} x2=${W-R} y1=${y(v)} y2=${y(v)} stroke="var(--line)" stroke-width=.6 /><text x=${L-6} y=${y(v)+4} text-anchor=end>${f(v)}</text>`}
(o.refs||[]).forEach((r,k)=>{if(r.v==null)return;const lx=k%2?L+6:W-R-4;s+=`<line x1=${L} x2=${W-R} y1=${y(r.v)} y2=${y(r.v)} stroke="${r.c}" stroke-dasharray="5 4"/><text x=${lx} y=${y(r.v)+(k%2?14:-5)} text-anchor=${k%2?'start':'end'} style="fill:${r.c}">${esc(r.l)}</text>`});
const last=vs[vs.length-1],col=o.color||(last>=0?'var(--good)':'var(--bad)');const GAP=2*3600e3;let d='';ts.forEach((t,i)=>{const g=i&&t-ts[i-1]>GAP;if(g){s+=`<rect x=${x(ts[i-1])} y=${T} width=${Math.max(x(t)-x(ts[i-1]),1)} height=${H-T-B} fill="var(--line)" opacity=.35><title>немає даних ${dt(pts[i-1][0])} – ${dt(pts[i][0])}</title></rect>`}d+=(i&&!g?'L':'M')+x(t).toFixed(1)+','+y(vs[i]).toFixed(1)});s+=`<path fill=none stroke="${col}" stroke-width=2.2 d="${d}"/>`;
s+=`<circle cx=${x(t1)} cy=${y(last)} r=3.5 fill="${col}"/><text x=${L} y=${H-6}>${dt(pts[0][0])}</text><text x=${W-R} y=${H-6} text-anchor=end>${dt(pts[pts.length-1][0])}</text></svg>`;return s}
// ---- views ----
function legsTable(legs,s=1){return`<div class=tbl><table><tr><th class=l>Де</th><th class=l>Інструмент</th><th>Дія</th><th>К-сть</th><th>Ціна</th><th>Вартість</th></tr>${legs.map(l=>`<tr><td class=l>${esc(l.venue)}</td><td class=l>${l.url?`<a href="${esc(l.url)}" target=_blank rel=noopener>${esc(l.instrument.length>28?l.outcome:l.instrument)}</a>`:esc(l.instrument)}</td><td>${l.side==='sell'?'продати':'купити'} ${esc(l.outcome)}</td><td>${num(l.qty*s)}</td><td>${num(l.price)}</td><td>${money((l.cost+l.fee)*s)}</td></tr>`).join('')}</table></div>`}
function head(x,extra=''){return`<div class=hero><div><h2>${esc(x.name)} <span class='pill ${extra?'':''}'>${esc(x.strategy_ua)}</span></h2><div class=sub>${x.url?`<a href="${esc(x.url)}" target=_blank rel=noopener>${esc(x.title)}</a>`:esc(x.title)} · ${esc(x.venue)} · дедлайн ${dt(x.window_end)}</div></div>${extra}</div>`}
function viewList(){const s=D.summary,live=D.positions.filter(p=>p.live),done=D.positions.filter(p=>!p.live);const m=appliedMap();
const pend=queue().filter(a=>a.kind==='enter'&&!m[a.id]);let h=`<div class=kpis><div class=kpi><div class=l>Відкрито позицій</div><div class=v>${s.open+pend.length}</div></div><div class=kpi><div class=l>Вкладено</div><div class=v>${money(s.capital)}</div></div>
<div class=kpi><div class=l>Зараз / план</div><div class='v ${cls(s.now)}'>${usd(s.now)} <small class=muted>/ ${usd(s.plan)}</small></div></div><div class=kpi><div class=l>Закрито</div><div class='v ${cls(s.realized)}'>${s.closed?usd(s.realized)+` <small class=muted>${s.wins}/${s.closed} у плюсі</small>`:'—'}</div></div></div>`;
h+=`<section><h2>Мої позиції <span class=n>${live.length+pend.length}</span></h2>`;
if(!live.length&&!pend.length)h+=`<p class=muted>Ще немає. Обери угоду нижче → вкажи суму (можна частину сигналу) → «Зайти».</p>`;
h+=`<div class=plist>`+pend.map(a=>{const d=D.deals.find(x=>x.anchor===a.anchor)||{name:a.anchor};return`<a class=pc href="#/p/${esc(a.cid)}"><b>${esc(d.name)}</b> <span class='pill'>⏳ чекає скану</span><div class=sub>${money(+a.amount)} · записано ${ago(a.ts)}</div></a>`}).join('')
+live.map(p=>`<a class=pc href="#/p/${p.id}"><b>#${p.id} ${esc(p.name)}</b> <span class='pill good'>${esc(p.status_ua)}</span><div class=sub>${esc(p.strategy_ua)} · ${money(p.capital)} · лишилось ${p.left_days.toFixed(1)} дн</div>
<div style="display:flex;justify-content:space-between;margin-top:8px"><div><div class=sub>зараз</div><div class='v ${cls(p.value)}'>${usd(p.value)}</div></div><div style="text-align:right"><div class=sub>план</div><div class='v good'>${usd(p.plan_min)}</div></div></div></a>`).join('')+`</div></section>`;
const drow=d=>`<tr onclick="location.hash='#/d/${d.anchor}'"><td class=l><b>${esc(d.name)}</b><div class=sub>${esc(d.venue)}</div></td><td class=l>${esc(d.strategy_ua)}</td><td>${money(d.capital)}</td><td class=good>${usd(d.min_profit)}</td><td>${pct(d.min_profit/d.capital)}</td><td>${d.days>=2?pct(d.apr,0):'—'}</td><td>${d.days.toFixed(1)} дн</td><td class=l>${d.live?'<span class=ok>у поточному скані</span>':'<span class=dim2>зникла '+ago(d.seen)+'</span>'}</td></tr>`;
const dhead=`<div class=tbl><table class=dl><tr><th class=l>Угода</th><th class=l>Стратегія</th><th>Капітал</th><th>Гарантовано</th><th>За строк</th><th>APR</th><th>Строк</th><th class=l>Стан</th></tr>`;
const dlive=D.deals.filter(d=>d.live),dgone=D.deals.filter(d=>!d.live);
h+=`<section><h2>Угоди <span class=n>${dlive.length}</span> <small class=muted>у поточному скані · натисни, щоб відкрити вікно входу</small></h2>`
+(dlive.length?dhead+dlive.map(drow).join('')+`</table></div>`:`<p class=note>Зараз угод немає — нові з'являться після наступного скану.</p>`)
+(dgone.length?`<details><summary class=muted>Зниклі за 48 год (${dgone.length}) — вхід за останніми цінами, перевір перед угодою</summary>${dhead}${dgone.map(drow).join('')}</table></div></details>`:'')+`</section>`;
if(done.length)h+=`<details class=more><summary>Закриті позиції <span class=dim>${done.length}</span></summary><div><div class=plist>${done.map(p=>`<a class=pc href="#/p/${p.id}"><b>#${p.id} ${esc(p.name)}</b> <span class=pill>${esc(p.status_ua)}</span><div class=sub>${money(p.capital_in)} · ${p.held_days.toFixed(1)} дн</div><div class='v ${cls(p.value)}'>${usd(p.value)} <small class=muted>${spct(p.value_pct)}</small></div></a>`).join('')}</div></div></details>`;
const res=(D.applied||[]).slice(0,8);if(res.length)h+=`<details class=more><summary>Останні дії</summary><div><ul class=tl>${res.map(a=>`<li><span class=t>${dt(a.ts)}</span>${a.ok?'':'⚠️ '}${esc(a.result)}</li>`).join('')}</ul></div></details>`;return h}
function viewDeal(anchor){const d=D.deals.find(x=>x.anchor===anchor);if(!d)return`<p class=crumbs><a href="#/">← усі угоди</a></p><div class=panel>Угоди ${esc(anchor)} немає серед угод останніх 48 год.</div>`;
const mine=D.positions.find(p=>p.anchor===anchor&&p.live);const roi=d.min_profit/d.capital;
let h=`<p class=crumbs><a href="#/">← усі угоди</a></p>`+head(d,d.live?`<span class='pill good'>у поточному скані</span>`:`<span class=pill>зникла зі скану ${ago(d.seen)}</span>`);
if(mine)h+=`<div class=pending style="color:var(--good);border-color:var(--good)">Ти вже в цій угоді: <a href="#/p/${mine.id}">позиція #${mine.id} →</a></div>`;
if(!d.live)h+=`<div class=pending>Ціни — зі скану ${dt(d.seen)}. Перевір стакани перед входом.</div>`;
h+=`<div class=grid><div><div class=panel><h3>Сигнал повністю</h3><div class='kvs k4'>${kv('Гарантовано',usd(d.min_profit),'гірша гілка','good')+kv('За строк',pct(roi),d.days.toFixed(1)+' дн')+kv('APR',d.days>=2?pct(d.apr,0):'—','річних')+kv('Капітал',money(d.capital),'весь обсяг стакану')}</div></div>
<div class=panel><h3>Ноги (повний обсяг)</h3>${legsTable(d.orders)}</div><div class=panel><h3>Сценарії (повний обсяг)</h3>${d.branches.map(b=>`<div class=prev><div class=r><span>${esc(b[0])}</span><b class=${cls(b[1])}>${usd(b[1])}</b></div></div>`).join('')}
${d.recovery?`<p class=note>H* = ${num(d.recovery,6)} — до цього рівня після торкання опціон ще продається без збитку.</p>`:''}</div></div>
<div><div class=panel><h3>Зайти</h3><label class=f>Частка сигналу, %</label><input type=range id=sh min=1 max=100 value=100 oninput="syncShare('p')"><div class=row2><div><label class=f>Частка</label><input class=i id=shp type=number min=1 max=100 step=1 value=100 oninput="syncShare('n')"></div><div><label class=f>Сума, $</label><input class=i id=amt type=number min=1 step=1 value="${Math.floor(d.capital)}" oninput="syncShare('a')"></div></div>
<label class=f>Мої ціни входу (якщо відрізняються)</label><div class=row2><input class=i id=pb type=number step=any placeholder="${esc(d.leg_names[0])}: ${num(d.limits.bet)}" oninput=prev()><input class=i id=po type=number step=any placeholder="${esc(d.leg_names[1].slice(0,18))}: ${num(d.limits.opt)}" oninput=prev()></div>
<div class=prev id=pv></div><button class='btn go wide' id=go onclick="enter('${d.anchor}')" ${mine?'disabled':''}>✅ Зайти</button>
<p class=note>Інструмент нічого не купує: спершу розмісти ордери сам (посилання в «Ногах»), потім натисни «Зайти» — почну вести позицію.</p></div></div></div>`;
setTimeout(()=>{window._d=d;prev()},0);return h}
function syncShare(src){const d=window._d;let s;if(src==='p')s=+$('#sh').value/100;else if(src==='n')s=+$('#shp').value/100;else s=+$('#amt').value/d.capital;
s=Math.max(0,s);if(src!=='p')$('#sh').value=Math.min(100,Math.max(1,Math.round(s*100)));if(src!=='n')$('#shp').value=Math.round(s*1000)/10;if(src!=='a')$('#amt').value=Math.floor(d.capital*s*100)/100;prev()}
function entryCalc(d){const amt=+$('#amt').value||0,s=amt/d.capital,pb=$('#pb').value,po=$('#po').value;let delta=0;
if(pb!=='')delta+=(+pb-d.limits.bet)*d.n*s;if(po!=='')delta+=(+po-d.limits.opt)*d.q2*s;return{s,amt,delta,cap:d.capital*s+delta,g:d.min_profit*s-delta}}
function prev(){const d=window._d;if(!d)return;const c=entryCalc(d),roi=c.g/c.cap;$('#pv').innerHTML=`<div class=r><span>Ноги</span><b>${esc(d.leg_names[0])} ${num(d.n*c.s)} · ${esc(d.leg_names[1].slice(0,14))} ${num(d.q2*c.s)}</b></div>
<div class=r><span>Капітал</span><b>${money(c.cap)}</b></div><div class=r><span>Гарантовано</span><b class=${cls(c.g)}>${usd(c.g)}</b></div><div class=r><span>За строк / APR</span><b>${pct(roi)} · ${d.days>=2?pct(roi*365/d.days,0):'—'}</b></div>
${c.delta?`<div class=r><span>Твої ціни vs скан</span><b class=${cls(-c.delta)}>${usd(-c.delta)}</b></div>`:''}${c.s>1.0001?`<div class=warnbox>Більше, ніж було в стакані на час скану — ціни можуть бути гіршими.</div>`:''}`;$('#go').textContent=`✅ Зайти на ${money(c.amt)}`}
async function enter(anchor){const d=window._d,c=entryCalc(d);if(!(c.amt>0))return toast('Вкажи суму');if(!confirm(`Зайти в ${d.name} на ${money(c.amt)}?\nГарантовано за планом ${usd(c.g)}.`))return;
const cid='c'+Date.now().toString(36);const a={kind:'enter',anchor,amount:c.amt,cid};if($('#pb').value!=='')a.bet=+$('#pb').value;if($('#po').value!=='')a.opt=+$('#po').value;
if(await act(a))location.hash='#/p/'+cid}
function viewPos(ref){const p=findPos(ref),pend=pendingFor(ref);if(!p){const a=queue().find(x=>x.cid===ref&&x.kind==='enter');const res=a&&appliedMap()[a.id];
return`<p class=crumbs><a href="#/">← усі угоди</a></p><div class=panel>${a?(res&&!res.ok?'⚠️ '+esc(res.result):`⏳ Вхід на ${money(+a.amount)} записано ${ago(a.ts)}. Позиція з'явиться після наступного скану (до ~5 хв) — сторінка оновиться сама.`):'Немає такої позиції.'}</div>`}
let h=`<p class=crumbs>${p.source?'<a href="sim.html">← симуляція</a>':'<a href="#/">← усі угоди</a>'}${p.anchor?` · <a href="#/d/${p.anchor}">вікно сигналу</a>`:''}</p>`+head(p,`<div style="text-align:right"><span class='pill ${p.live?'good':cls(p.value)}' style="font-size:14px">#${p.id} · ${esc(p.status_ua)}</span><div class=sub style="margin-top:6px">зайшов ${dt(p.opened)}${p.closed?' · закрито '+dt(p.closed):''}</div></div>`);
if(p.invalid)h+=`<div class=pending style="color:var(--bad);border-color:var(--bad)">⛔ Угода недійсна: ${esc(p.invalid)}. Її результат не входить у статистику.</div>`;
if(pend.length)h+=`<div class=pending>⏳ Чекають скану: ${pend.map(a=>esc(KIND[a.kind])+' ('+ago(a.ts)+')').join(', ')} — застосуються до ~5 хв.</div>`;
h+=`<div class='panel big'><div class='kvs k6'>${kv('Вкладено',money(p.capital_in),p.signal_capital?pct(p.capital_in/p.signal_capital,0)+' сигналу':'')+kv('План',usd(p.plan_min),pct(p.plan_pct)+' за строк','good')+kv(p.live?'Зараз':'Результат',usd(p.value),spct(p.value_pct),cls(p.value))+kv('Від плану',p.of_plan==null?'—':pct(p.of_plan,0),p.best!=null?'max '+usd(p.best)+' · min '+usd(p.worst):'')+kv('Реалізовано',usd(p.realized),p.capital_in>p.capital?'закрито '+money(p.capital_in-p.capital):'частин не закривав',cls(p.realized))+kv('APR',p.apr_now==null?'—':pct(p.apr_now,0),p.apr_now==null?'від 3 дн · план '+pct(p.plan_apr,0):'план '+pct(p.plan_apr,0))}</div>
<div style="margin-top:14px"><div class=sub>${p.held_days.toFixed(1)} дн у позиції${p.live?' · лишилось '+p.left_days.toFixed(1)+' дн':''}</div><span class=prog style="width:100%;height:8px;margin-top:6px;display:block"><i style="width:${(p.elapsed*100).toFixed(0)}%"></i></span></div></div>`;
h+=`<div class=grid><div><div class=panel><h3>Оцінка закриття, $</h3>${chart(p.path,{zero:true,refs:[{v:p.plan_min,l:'план '+usd(p.plan_min),c:'var(--good)'}],fmt:v=>usd(v)})}</div>
<div class=panel><h3>${esc(p.coin)}: ціна і рівень</h3>${p.spot?`<p>Зараз <b>${num(p.spot,6)}</b> · рівень ${num(p.level,6)} · до торкання <b class=${p.dist<.02?'bad':''}>${pct(p.dist,1)}</b>${p.recovery?' · H* '+num(p.recovery,6):''}</p>`:''}${chart(p.spot_path,{color:'var(--acc)',refs:[{v:p.level,l:'рівень',c:'var(--bad)'},{v:p.recovery,l:'H*',c:'var(--warn)'}]})}</div>
<div class=panel><h3>Ноги: вхід → зараз</h3><div class=tbl><table><tr><th class=l>Нога</th><th>К-сть</th><th>Вхід</th><th>Зараз</th><th>Зміна</th></tr>${p.legs.map(l=>`<tr><td class=l>${esc(l.name)}</td><td>${num(l.qty)}</td><td>${num(l.entry)}</td><td>${num(l.now)}</td><td class=${cls(l.change)}>${usd(l.change)}</td></tr>`).join('')}</table></div>
<h3 style="margin-top:16px">Ордери (твій обсяг)</h3>${legsTable(p.orders)}</div>
<div class=panel><h3>Сценарії до кінця</h3>${p.branches.map(b=>`<div class=prev><div class=r><span>${esc(b[0])}</span><b class=${cls(b[1])}>${usd(b[1])}</b></div></div>`).join('')}</div>
<div class=panel><h3>Історія</h3><ul class=tl>${[...p.events].reverse().map(e=>`<li><span class=t>${dt(e.ts)}</span>${esc(e.event)}</li>`).join('')||'<li class=dim2>Подій ще немає.</li>'}</ul></div></div>
<div>${manage(p)}</div></div>`;setTimeout(()=>{window._p=p;if(!p.source)tab(window._tab||'reduce')},0);return h}
function manage(p){if(p.source)return`<div class=panel><h3>${p.source==='sim'?'Симуляція':'Автотрекінг сканера'}</h3><p class=muted>Це позиція сканера, не твоя: ${p.live?'вона веде себе сама':'результат '+`<b class=${cls(p.value)}>${usd(p.value)}</b>`}. Керувати нічим.</p><p><a href="sim.html">← до симуляції</a></p></div>`;
if(!p.live)return`<div class=panel><h3>Керування</h3><p class=muted>Позиція закрита: ${esc(p.status_ua)}, результат <b class=${cls(p.value)}>${usd(p.value)}</b>.</p></div>`;
return`<div class=panel><h3>Керування</h3><div class=tabs>${[['reduce','Закрити частину'],['close','Закрити все'],['amount','Сума'],['prices','Ціни входу'],['note','Нотатка']].map(t=>`<button id=t_${t[0]} onclick="tab('${t[0]}')">${t[1]}</button>`).join('')}</div><div id=tb></div></div>
<div class=panel><h3>Що робити руками</h3><p class=note style="color:var(--fg)">Сайт не торгує. Спершу зміни позицію на біржах, потім відзнач тут — і трекінг піде з новими числами.</p></div>`}
function tab(t){window._tab=t;const p=window._p;if(!p||!p.live)return;document.querySelectorAll('.tabs button').forEach(b=>b.classList.toggle('on',b.id==='t_'+t));const est=p.mtm;let h='';
if(t==='reduce')h=`<label class=f>Яку частину закрив, %</label><input type=range id=rp min=1 max=99 value=50 oninput="$('#rpn').value=this.value;pr()"><input class=i id=rpn type=number min=1 max=99 value=50 oninput="$('#rp').value=this.value;pr()">
<label class=f>Фактичний P&amp;L цієї частини, $ (необов'язково)</label><input class=i id=rpl type=number step=any placeholder="за оцінкою" oninput=pr()><div class=prev id=pp></div><button class='btn wide' onclick="doReduce()">Закрити частину</button>`;
if(t==='close')h=`<p>Поточна оцінка закриття: <b class=${cls(est)}>${usd(est)}</b>${p.realized?' · уже реалізовано '+usd(p.realized):''}</p><label class=f>Фактичний P&amp;L залишку, $ (необов'язково)</label><input class=i id=cpl type=number step=any placeholder="за оцінкою ${usd(est)}">
<button class='btn danger wide' onclick="doClose()">✖ Закрити позицію</button><p class=note>Позицію буде закрито в трекері. Ордери на біржах закрий сам.</p>`;
if(t==='amount')h=`<label class=f>Скільки реально вкладено зараз, $</label><input class=i id=am type=number min=1 step=any value="${p.capital.toFixed(2)}" oninput=pa()><div class=prev id=pa></div><button class='btn wide' onclick="doAmount()">Зберегти суму</button><p class=note>План і оцінка масштабуються пропорційно (докупив — більше, частину не взяв — менше).</p>`;
if(t==='prices')h=`<label class=f>${esc(p.legs[0].name)}: ціна входу за одиницю</label><input class=i id=xb type=number step=any value="${p.legs[0].entry}" oninput=px()><label class=f>${esc(p.legs[1].name)}: ціна входу</label><input class=i id=xo type=number step=any value="${p.legs[1].entry}" oninput=px()><div class=prev id=px></div><button class='btn wide' onclick="doPrices()">Зберегти ціни</button>`;
if(t==='note')h=`<label class=f>Нотатка в історію</label><textarea class=i id=nt placeholder="напр. продав пут по 410 на Deribit"></textarea><button class='btn wide' onclick="doNote()">Додати</button>`;
$('#tb').innerHTML=h;if(t==='reduce')pr();if(t==='amount')pa();if(t==='prices')px()}
function pr(){const p=window._p,f=(+$('#rpn').value||0)/100,pl=$('#rpl').value,part=pl!==''?+pl:(p.mtm||0)*f;$('#pp').innerHTML=`<div class=r><span>Закриваєш капіталу</span><b>${money(p.capital*f)}</b></div><div class=r><span>P&amp;L частини</span><b class=${cls(part)}>${usd(part)}</b></div><div class=r><span>Лишиться в позиції</span><b>${money(p.capital*(1-f))}</b></div><div class=r><span>План залишку</span><b>${usd((p.plan_min-p.realized)*(1-f))}</b></div>`}
function pa(){const p=window._p,a=+$('#am').value||0,k=a/p.capital;$('#pa').innerHTML=`<div class=r><span>Множник</span><b>×${k.toFixed(3)}</b></div><div class=r><span>План</span><b class=good>${usd((p.plan_min-p.realized)*k+p.realized)}</b></div><div class=r><span>Оцінка зараз</span><b>${usd((p.mtm||0)*k+p.realized)}</b></div>`}
function px(){const p=window._p,b=+$('#xb').value,o=+$('#xo').value,d=(b-p.legs[0].entry)*p.legs[0].qty+(o-p.legs[1].entry)*p.legs[1].qty;$('#px').innerHTML=`<div class=r><span>Зміна вартості входу</span><b class=${cls(-d)}>${usd(-d)}</b></div><div class=r><span>Капітал</span><b>${money(p.capital+d)}</b></div><div class=r><span>План</span><b>${usd(p.plan_min-d)}</b></div>`}
const ref=p=>p.cid?{cid:p.cid}:{pid:p.id};
function doReduce(){const p=window._p,v=+$('#rpn').value,pl=$('#rpl').value;if(!(v>0&&v<100))return toast('Частка від 1 до 99 %');if(!confirm(`Закрити ${v}% позиції #${p.id}?`))return;act({kind:'reduce',...ref(p),pct:v,...(pl!==''?{pnl:+pl}:{})})}
function doClose(){const p=window._p,pl=$('#cpl').value;if(!confirm(`Закрити позицію #${p.id} ${pl!==''?'з P&L '+usd(+pl):'за оцінкою '+usd(p.mtm)}?`))return;act({kind:'close',...ref(p),...(pl!==''?{pnl:+pl}:{})})}
function doAmount(){const p=window._p,a=+$('#am').value;if(!(a>0))return toast('Вкажи суму');act({kind:'amount',...ref(p),amount:a})}
function doPrices(){const p=window._p;act({kind:'prices',...ref(p),bet:+$('#xb').value,opt:+$('#xo').value})}
function doNote(){const p=window._p,t=$('#nt').value.trim();if(!t)return;act({kind:'note',...ref(p),text:t})}
function render(){const h=location.hash.slice(1)||'/',[,v,id]=h.split('/');$('#upd').innerHTML=`скан <b>${D.scan?ago(D.scan):'—'}</b>`;
const keep=document.activeElement&&document.activeElement.id;if(keep&&/^(amt|shp|pb|po|rpn|rpl|cpl|am|xb|xo|nt)$/.test(keep)&&render.done)return;
const k=v==='d'?decodeURIComponent(id):v==='p'?'p'+((findPos(decodeURIComponent(id))||{}).id):'';
$('#app').innerHTML=(v==='d'?viewDeal(decodeURIComponent(id)):v==='p'?viewPos(decodeURIComponent(id)):viewList())+(k?cond(k):'');render.done=true}
const ICO={ok:'✅',info:'ℹ️',warn:'⚠️',risk:'⛔'};let CH=null;
function cond(k){if(!CH)return`<div class=panel><p class=note>Завантажую перевірку умов…</p></div>`;const c=CH[k];if(!c)return'';let h='';const v=c.verify;
if(v)h+=`<div class=panel><h3>Перевірка розрахунку · ${esc(v.verdict)}</h3><ul class=checks>${(v.lines||[]).map(x=>`<li>${esc(x)}</li>`).join('')}${(v.notes||[]).map(x=>`<li class=warn>${esc(x)}</li>`).join('')}</ul><p class=note>Перевірено ${dt(v.ts)}</p></div>`;
const a=c.audit;if(a)h+=`<div class=panel><h3>Статистика угоди</h3><div class=au-grid>${a.stats.map(x=>`<div class=au-s><div class=l>${esc(x[0])}</div><div class="v ${x[2]}">${esc(x[1])}</div></div>`).join('')}</div></div><div class=panel><h3>Аналітика: що сталося і чому</h3><ol class=story>${a.story.map(x=>`<li>${esc(x)}</li>`).join('')}</ol></div><div class=panel><h3>Перевірки відкриття і закриття ${a.icon}</h3><ul class=checks>${a.checks.map(x=>`<li class=${x.lvl}><b>${ICO[x.lvl]} ${esc(x.title)}</b> ${esc(x.text)}</li>`).join('')}</ul></div>`;
if(c.scen&&c.scen.rows.length)h+=`<div class=panel><h3>Сценарії закриття · на $${c.scen.cap.toFixed(0)}</h3><table class=scen>${c.scen.rows.map(x=>`<tr><td>${x.icon}</td><td>${esc(x.name)}<div class=note>${esc(x.note)}</div></td><td class="num ${x.pnl>0?'pos':x.pnl<0?'neg':''}">${sgn(x.pnl)}${x.hi!=null?' … '+sgn(x.hi):''}</td></tr>`).join('')}</table><p class=note>Сума пропорційна вкладеному капіталу.</p></div>`;
const n={risk:0,warn:0};c.checks.forEach(x=>{if(x.lvl in n)n[x.lvl]++});
return h+`<div class=panel><h3>Умови і правила · ${n.risk} ризиків, ${n.warn} застережень</h3><ul class=checks>${c.checks.map(x=>`<li class=${x.lvl}><b>${ICO[x.lvl]} ${esc(x.title)}</b> ${esc(x.text)}</li>`).join('')}</ul></div>`}
function sgn(x){if(Math.abs(x)<.005)return'$0.00';return(x<0?'−$':'+$')+Math.abs(x).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})}
async function loadChecks(){try{const r=await fetch('checks.json?t='+Date.now(),{cache:'no-store'});if(r.ok){CH=await r.json();render.done=false;render()}}catch(e){CH={}}}
async function refresh(){try{const r=await fetch('trade.json?t='+Date.now(),{cache:'no-store'});if(!r.ok)return;const n=await r.json();if(n.generated===D.generated)return;
const m={};(n.applied||[]).forEach(a=>m[a.id]=a);queue().forEach(a=>{if(m[a.id])toast((m[a.id].ok?'✅ ':'⚠️ ')+esc(m[a.id].result),8000)});saveQ(queue().filter(a=>!m[a.id]&&Date.now()-new Date(a.ts)<864e5));
D=n;render.done=false;render()}catch(e){}}
window.addEventListener('hashchange',()=>{render.done=false;window._tab=null;render();scrollTo(0,0)});render();loadChecks();setInterval(refresh,60000);setInterval(loadChecks,300000);
"""
