"""Live prices of the listed deals, in the reader's browser: every ~3 s (Kalshi ~10 s) the page reads the order
books of the deals it lists, re-prices each plan with the scan's formulas (parity test: test_crypto_arb_live) and
rewrites the numbers in place. A new scan replaces the list in place too: the page never has to be reloaded.

Polymarket, Deribit, OKX, Bybit and Binance are asked directly (public endpoints, no keys). Kalshi refuses other
sites' pages, so its books come through relay/api/book.js: the page carries the relay's host (the owner agreed on
29.12; never the token), a host once typed in the browser counts only without it. The scan still decides WHICH deals are listed; this only says what they are worth now. No orders."""

from __future__ import annotations

import hashlib
import json
import os
import re
from html import escape
from urllib.parse import urlsplit

from . import fees, pricing
from .config import Filters


def _iso(t) -> str:
    return t if isinstance(t, str) else t.isoformat()


def _bet(c: dict, side: str) -> dict:
    return {"v": c["venue"], "id": c["market_id"] if c["venue"] == "kalshi" else c.get("no_token") or "",
            "side": side, "mult": c.get("mult") or 1.0, "rate": c.get("fee_rate") or 0.0,
            "exp": c.get("fee_exponent") or 1.0}


def _net(o: dict) -> float:
    """Bets one coin of the option covers: what it brings at the touch without time value (engine.net_cover_of)."""
    op, q = o["option"], o["option_qty"]
    cov = abs(o["contract"]["level"] - op["strike"])
    fee = pricing.option_sell_fee(op["fee_rate"], op["fee_cap"], cov, o["contract"]["level"], 1.0)
    return min(pricing.net_cover(cov, Filters.touch_exit_haircut, fee), (o["profit_touched"] + o["capital"]) / q)


def spec(o: dict) -> dict | None:
    """What the page needs to re-price a stored opportunity; None for strategies it does not follow."""
    n, le = o["n_contracts"], o.get("leg_exec") or {}
    maker = o.get("execution") == "maker"
    lim = lambda leg, px: round(px, 6) if maker and le.get(leg, "limit") == "limit" else None  # noqa: E731
    if o["strategy"] == "reverse_hedge" and o.get("option") and o["option_qty"] and n:
        c, op, q = o["contract"], o["option"], o["option_qty"]
        if lim("opt", 1.0) is not None:        # hedge_first off: a resting option order, not followed
            return None
        return {"id": o["anchor"], "k": "hedge", "end": _iso(c["window_end"]), "coin": o["coin"], "n": n, "q": q,
                "cov": _net(o), "a": _bet(c, "no"),
                "lim": lim("bet", o["cost_bet"] / n), "plan": o["min_profit"],
                # one coin of the option at the touch, net of the sale fee, as the scan valued it
                "exit": (o["profit_touched"] + o["capital"]) / q, "gap": o.get("uncovered_prob") or 0.0,
                "o": {"v": op["venue"], "id": op["instrument"], "coin": op["coin"], "inv": op["settlement"] == "inverse",
                      "index": op["index"], "unit": op.get("contract_unit") or 1.0, "min": op["min_qty"],
                      "step": op["qty_step"], "rate": op["fee_rate"], "cap": op["fee_cap"]}}
    if o["strategy"] in ("cross_venue", "ladder") and o.get("other_contract") and n:
        return {"id": o["anchor"], "k": "pair", "end": min(_iso(x["window_end"]) for x in (o["contract"], o["other_contract"])), "coin": o["coin"], "n": n, "plan": o["min_profit"],
                "a": _bet(o["contract"], "yes"), "b": _bet(o["other_contract"], "no"),
                "lim": lim("bet", o["cost_bet"] / n), "limb": lim("opt", o["cost_option"] / n)}
    return None


def block(deals: list[dict]) -> str:
    """What the script needs to know about the listed deals."""
    specs = [s for s in map(spec, deals) if s]
    data = json.dumps(specs, ensure_ascii=False).replace("<", "\\u003c")
    return f"<script type='application/json' id=livedata data-relay='{escape(relay_origin(), quote=True)}'>{data}</script>"


def relay_origin() -> str:
    """https://host of RELAY_URL: no path, user or query, so nothing else of the secret can reach the page."""
    u = urlsplit(os.getenv("RELAY_URL") or "")
    ok = u.scheme == "https" and u.hostname and re.fullmatch(r"[a-z0-9.-]+", u.hostname)
    return f"https://{u.hostname}" if ok else ""


def status() -> str:
    """The status line; the address is asked for only when the page does not have it."""
    return STATUS if not relay_origin() else STATUS.partition("<button")[0] + "</p>"


def script() -> str:
    """After <main>: stays when a new scan replaces what is inside it."""
    return f"<script>{MATH}{PAGE}</script>"


def version(*js: str) -> str:
    """Changes with the page's code: an open page with older code reloads once instead of swapping the list."""
    return hashlib.sha1("".join((MATH, PAGE, *js)).encode()).hexdigest()[:10]


STATUS = ("<p class=muted id=livebar hidden><span id=livetxt></span> "
          "<button class=cp type=button onclick='liveSet()'>Адреса для Kalshi</button></p>")

CSS = """
.lv{font-size:12px;margin-top:3px;white-space:nowrap}.lv.good{color:var(--good)}.lv.bad{color:var(--bad)}
.lv.off{color:var(--dim)}.lvbox{border:1px solid var(--line);border-radius:8px;padding:9px 12px;margin:0 0 12px;
background:var(--panel)}.lvbox:empty{display:none}#livebar .cp{margin:0 0 0 6px}
#livetxt.on{color:var(--good)}@keyframes fup{from{background:rgba(46,204,113,.45)}}@keyframes fdn{from{background:rgba(255,92,92,.45)}}
.fup{animation:fup 1.2s ease-out}.fdn{animation:fdn 1.2s ease-out}
@media (prefers-reduced-motion:reduce){.fup,.fdn{animation:none}}
"""

# Pure functions, the same arithmetic as engine.price_pair / cross.price_cross (taker walk + a fixed limit leg).
MATH = """
const LV={K:__K__,KM:__KM__,
costOf(b,q){let c=0,w=0,l=q;for(const [p,s] of b){if(l<=1e-9)break;const d=Math.min(l,s);c+=d*p;l-=d;w=p}
return l>1e-9?null:[c,w]},
kfee(n,p,k){return n>0?Math.ceil(k*n*p*(1-p)*100-1e-9)/100:0},
bfee(l,n,p,lim){return l.v==='kalshi'?LV.kfee(n,p,lim?LV.KM:LV.K):(lim||l.rate<=0?0:n*l.rate*Math.pow(p*(1-p),l.exp))},
leg(l,book,lim,n){const best=book.length?book[0][0]:null;
if(lim!=null&&(best==null||best>lim+1e-9))return {cost:n*lim,fee:LV.bfee(l,n,lim,true),worst:lim,rest:true};
const c=LV.costOf(book,n);return c&&{cost:c[0],fee:LV.bfee(l,n,c[0]/n,false),worst:c[1],rest:false}},
hedge(d,no,ask,q){let n=q*d.cov;n=d.a.v==='kalshi'?Math.floor(n+1e-9):Math.floor(n*100+1e-9)/100;
if(q>=d.q-1e-9)n=d.n;n=Math.min(n,d.n);if(n<=0||(d.a.v==='polymarket'&&n<5))return null;
const b=LV.leg(d.a,no,d.lim,n),o=LV.costOf(ask,q);if(!b||!o)return null;
const f=q*Math.min(d.o.rate*d.o.index,d.o.cap*o[0]/q),cap=b.cost+b.fee+o[0]+f,A=n-cap,B=q*d.exit-cap,m=Math.min(A,B);
return {n,q,ca:b.cost,cb:o[0],fa:b.fee,fb:f,cap,A,B,g:m-d.gap*(m+cap),pb:b.worst,rest:b.rest,po:o[1]}},
pair(d,ya,na,n){const y=LV.leg(d.a,ya,d.lim,n),o=LV.leg(d.b,na,d.limb,n);if(!y||!o)return null;
const cap=y.cost+y.fee+o.cost+o.fee;return {n,ca:y.cost,cb:o.cost,fa:y.fee,fb:o.fee,cap,g:n-cap,pb:y.worst,rest:y.rest,po:o.worst,resto:o.rest}},
sizes(d,x,y){const s=new Set();if(d.k==='hedge'){const r=q=>{const v=Math.floor(q/d.o.step+1e-9)*d.o.step;
if(v>=d.o.min-1e-9&&v<=d.q+1e-9)s.add(+v.toFixed(8))};s.add(d.q);let c=0;for(const [,z] of y){c+=z;r(c)}
c=0;for(const [,z] of x){c+=z;r(c/d.cov)}}
else{s.add(d.n);for(const b of [x,y]){let c=0;for(const [,z] of b){c+=z;const v=Math.floor(c+1e-9);if(v>=5&&v<=d.n)s.add(v)}}}
return [...s]},
price(d,x,y){const f=d.k==='hedge'?LV.hedge:LV.pair,full=f(d,x,y,d.k==='hedge'?d.q:d.n);let best=null;
for(const z of LV.sizes(d,x,y)){const r=f(d,x,y,z);if(r&&(!best||r.g>best.g))best=r}
return {full,best}}};
""".replace("__KM__", str(fees.KALSHI_MAKER_K)).replace("__K__", str(fees.KALSHI_K))

PAGE = r"""
(function(){
const bar=document.getElementById('livebar');if(!bar)return;
const KEY='arb_kalshi_relay',EVERY=3000,TTL={kalshi:10000},IDLE=600000,GAP=220,H={},C={},Q={},$=(s,r)=>(r||document).querySelector(s);
let D=[],seen=Date.now(),last=0,okAt=0,okN=0,why=[],shown=[],gen=0;
const num=x=>+x,NAME={kalshi:'Kalshi',polymarket:'Polymarket',deribit:'Deribit',okx:'OKX',bybit:'Bybit',binance:'Binance'};
const asc=b=>b.filter(l=>l[0]>0&&l[1]>0).sort((a,b)=>a[0]-b[0]),desc=b=>asc(b).reverse();
const fx=(x,d)=>x.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const sg=(x,n)=>x.toLocaleString('en-US',{maximumSignificantDigits:n}),usd=x=>(x>=0?'+':'−')+'$'+fx(Math.abs(x),2),u0=x=>'$'+fx(x,0);
const left=d=>d<2?fx(d*24,0)+' год':fx(d,1)+' дн',relay=()=>(document.getElementById('livedata')||{dataset:{}}).dataset.relay||localStorage.getItem(KEY)||'';
function load(){const e=document.getElementById('livedata');D=e?JSON.parse(e.textContent):[];gen++}
window.liveSet=function(){const v=prompt('Адреса твого проєкту на Vercel (Domains), наприклад https://….vercel.app',relay());
if(v===null)return;if(!v.trim()){localStorage.removeItem(KEY);tick(1);return}
let u;try{u=new URL(/^https?:/.test(v.trim())?v.trim():'https://'+v.trim())}catch(e){u=null}
if(!u||u.protocol!=='https:'){alert('Потрібна адреса, що починається з https://');return}
localStorage.setItem(KEY,u.origin);H.kalshi=null;tick(1)};
// one request at a time per venue, GAP ms apart (under 5 a second); a venue that fails is left alone for a while
function get(v,url){const m=C[url];if(m&&Date.now()-m.t<(TTL[v]||2500))return m.p;
const p=(Q[v]||Promise.resolve()).then(()=>ask(v,url));C[url]={t:Date.now(),p};
Q[v]=p.catch(()=>{}).then(()=>new Promise(r=>setTimeout(r,GAP)));p.catch(()=>{delete C[url]});return p}
async function ask(v,url){const h=H[v];if(h&&h.until>Date.now())throw new Error(h.why);
const c=new AbortController(),t=setTimeout(()=>c.abort(),8000);
try{const r=await fetch(url,{signal:c.signal,cache:'no-store',credentials:'omit'});if(!r.ok){const e=new Error('HTTP '+r.status);e.http=r.status;throw e}
const j=await r.json();H[v]=null;return j}
catch(e){const w=NAME[v]+' не відповідає ('+(e.http?'код '+e.http:e.name==='AbortError'?'понад 8 с':'з’єднання заблоковано')+')';
if(e.http===400||e.http===404)throw new Error(w);const n=(h?h.n:0)+1;   // that market only, not the venue
H[v]={n,why:w,until:Date.now()+Math.min(60000,5000*Math.pow(2,n-1))};throw new Error(w)}
finally{clearTimeout(t)}}
async function bet(l){const no=l.side==='no';
if(l.v==='kalshi'){if(!relay())throw new Error('Kalshi: потрібна адреса');
const o=(await get('kalshi',relay()+'/api/book?t='+encodeURIComponent(l.id))).orderbook_fp||{},y=o.yes_dollars||[],n=o.no_dollars||[];
return {asks:asc((no?y:n).map(x=>[+(1-num(x[0])).toFixed(6),num(x[1])])),bids:desc((no?n:y).map(x=>[num(x[0]),num(x[1])]))}}
if(!l.id)throw new Error('немає ідентифікатора ринку');
const j=await get('polymarket','https://clob.polymarket.com/book?token_id='+encodeURIComponent(l.id));
const f=(b,inv)=>(b||[]).map(x=>{const p=num(x.price)*l.mult;return [+(inv?1-p:p).toFixed(6),num(x.size)/l.mult]});
return no?{asks:asc(f(j.asks)),bids:desc(f(j.bids))}:{asks:asc(f(j.bids,1)),bids:desc(f(j.asks,1))}}
async function opt(o){const id=encodeURIComponent(o.id);let j;
if(o.v==='deribit'){j=(await get(o.v,'https://www.deribit.com/api/v2/public/get_order_book?depth=20&instrument_name='+id)).result;
if(j.index_price>0)o.index=j.index_price;return asc((j.asks||[]).map(x=>[num(x[0])*(o.inv?o.index:1),num(x[1])]))}
if(o.v==='okx'){if(o.inv){const i=await get(o.v,'https://www.okx.com/api/v5/market/index-tickers?instId='+encodeURIComponent(o.coin)+'-USD');
const p=num(((i.data||[])[0]||{}).idxPx);if(p>0)o.index=p}
j=(await get(o.v,'https://www.okx.com/api/v5/market/books?sz=20&instId='+id)).data[0];
return asc((j.asks||[]).map(x=>[num(x[0])*(o.inv?o.index:1),num(x[1])*o.unit]))}
if(o.v==='bybit'){j=(await get(o.v,'https://api.bybit.com/v5/market/orderbook?category=option&limit=25&symbol='+id)).result;
return asc((j.a||[]).map(x=>[num(x[0]),num(x[1])]))}
j=await get(o.v,'https://eapi.binance.com/eapi/v1/depth?limit=20&symbol='+id);
return asc((j.asks||[]).map(x=>[num(x[0])/o.unit,num(x[1])*o.unit]))}
// ---- drawing: only text that changed is touched, and it blinks once
const val=t=>parseFloat(t.replace(/−/g,'-').replace(/[^0-9.-]/g,''));
function put(el,t,keep){if(!el)return;let n=el;if(keep){n=[...el.childNodes].find(x=>x.nodeType===3);if(!n)return}
const old=n.textContent;if(old===t)return;n.textContent=t;const a=val(old),b=val(t);el.classList.remove('fup','fdn');
if(a!==b&&!isNaN(a)&&!isNaN(b)){void el.offsetWidth;el.classList.add(b>a?'fup':'fdn')}}
function tone(el,c){if(el){el.classList.remove('good','bad','muted');if(c)el.classList.add(c)}}
function cells(r){const h=[...r.closest('table').querySelector('tr').children].map(x=>x.textContent.trim()),m={};
h.forEach((n,i)=>{if(n)m[n]=r.children[i]});return m}
function step(li,qty,avg,cost,worst,sign,rest){const tag=li&&li.querySelector('.tag'),n=tag&&tag.previousSibling;if(!n||n.nodeType!==3)return;
n.textContent=n.textContent.replace(/[\d.,]+( [A-Z0-9]+)? × \$?[\d.,]+/,(_,c)=>`${qty}${c||''} × ${avg}`);
const s=li.querySelector('span.muted'),t='= '+u0(cost)+(!rest&&worst>cost.avg*1.002?`, середня ціна; лімітка не вище ${sign}${sg(worst,4)}`:'');
if(s)put(s,t)}
function book(el,lv,take,ours,osz,pf,sf){const tb=el&&el.querySelector('table');if(!tb||!lv.length)return;const h=tb.querySelector('tr');
let l=take||0,c=0,cu=0,tk=0,mine=ours!=null,out=[];const row=(cls,t)=>{const r=document.createElement('tr');r.className=cls;
t.forEach(x=>{const d=document.createElement('td');d.textContent=x;r.append(d)});out.push(r)};
const my=()=>{row('ours',[pf(ours),sf(osz),u0(ours*osz),'◀ наш ліміт','','']);mine=false};
for(const [p,s] of lv.slice(0,15)){if(mine&&p<ours-1e-12)my();const g=l>1e-12?Math.min(s,l):0;l-=g;c+=s;cu+=p*s;tk+=p*g;
row(g?(g>=s-1e-9?'take':'part'):'',[pf(p),sf(s),u0(p*s),sf(c),u0(cu),g?sf(g)+' · '+u0(p*g):''])}
if(mine)my();tb.tBodies[0]?tb.tBodies[0].replaceChildren(h,...out):tb.replaceChildren(h,...out);
const sm=[...el.querySelectorAll('small')].pop();if(sm)sm.textContent=`Разом у показаних рівнях: ${sf(c)} = ${u0(cu)}`+(tk?` · угода бере ${u0(tk)}`:'');
const w=el.querySelector('p.warn');if(w)w.remove()}
function state(d,cls,short,long){const r=document.getElementById(d.id),p=r&&r.querySelector('.pill');if(!p)return;
let s=r.querySelector('.lv');if(!s){s=document.createElement('div');p.parentNode.insertBefore(s,p.nextSibling)}
s.className='lv '+cls;s.textContent=short;const det=r.nextElementSibling,ol=det&&det.querySelector('ol.steps');if(!ol)return;
let b=det.querySelector('.lvbox');if(!b){b=document.createElement('div');b.className='lvbox';ol.parentNode.insertBefore(b,ol)}
b.textContent=long}
function draw(d,r,x,y){const row=document.getElementById(d.id);if(!row)return;const c=cells(row),h=d.k==='hedge',pa=r.ca/r.n,pb=r.cb/(h?r.q:r.n);
const days=Math.max((Date.parse(d.end)-Date.now())/864e5,1e-6),roi=r.g/r.cap,apr=roi*365/days;
if(h){put(c['NO'],fx(pa,3),1);put(c['Не торкн.'],usd(r.A));tone(c['Не торкн.'],r.A>0?'good':'bad');put(c['Торкн.'],usd(r.B));tone(c['Торкн.'],r.B>0?'good':'bad')}
else{const sub=(k,p)=>{const e=c[k]&&c[k].querySelector('.sub');if(e)put(e,e.textContent.replace(/^[\d.]+/,fx(p,3)))};sub('YES',pa);sub('NO',pb);put(c['К-сть'],fx(r.n,0))}
put(c['Капітал'],u0(r.cap));const p=row.querySelector('.pill');put(p,usd(r.g));tone(p,r.g>0?'good':'bad');
put(c['За строк'],fx(roi*100,2)+'%');tone(c['За строк'],roi>=.03?'good':roi>=.01?'':'muted');
if(days>=2){put(c['APR'],fx(apr*100,0)+'%');tone(c['APR'],apr>=.5?'good':apr>=.2?'':'muted')}put(c['Строк'],left(days));
const det=row.nextElementSibling;if(!det)return;const li=det.querySelectorAll('ol.steps>li'),A=Object.assign(new Number(r.ca),{avg:pa}),B=Object.assign(new Number(r.cb),{avg:pb});
step(li[0],h?fx(r.n,2):fx(r.n,0),fx(pa,3),A,r.pb,'',r.rest);step(li[1],h?sg(r.q,6).replace(/,/g,''):fx(r.n,0),h?'$'+fx(pb,2):fx(pb,3),B,r.po,h?'$':'',!!r.resto);
row.dataset.plan=row.dataset.plan.split('\n')[0].replace(/: [^:]*$/,': '+usd(r.g))+'\n'+[...li].map((e,i)=>`${i+1}. ${e.textContent.replace(/\s+/g,' ').trim()}`).join('\n');
const pl=det.querySelectorAll('table.plan')[0];if(pl){const t=pl.querySelectorAll('tr'),leg=(i,q,w,cost,fee)=>{const k=t[i]&&t[i].children;
if(k&&k.length===7){put(k[3],sg(q,4));put(k[4],String(+w.toPrecision(6)));put(k[5],'$'+fx(cost,2));put(k[6],'$'+fx(fee,2))}};
leg(1,r.n,r.pb,r.ca,r.fa);leg(2,h?r.q:r.n,h&&d.o.inv?r.po/d.o.index:r.po,r.cb,r.fb)}
if(h)det.querySelectorAll('.scen tr').forEach(t=>{const k=t.querySelector('td.num'),n=t.children[1]?t.children[1].textContent:'';
const v=/^Не торкнулось/.test(n)?r.A:/продано одразу/.test(n)?r.B:null;if(k&&v!==null)put(k,usd(v))});
const bk=det.querySelectorAll('.books>.book'),p3=v=>fx(v,3),s2=v=>fx(v,2),s0=v=>fx(v,0);
if(h){book(bk[0],x.asks,r.rest?null:r.n,null,0,p3,s2);book(bk[1],x.bids,null,r.rest?pa:null,r.n,p3,s2);
book(bk[2],y,r.q,null,0,v=>'$'+fx(v,2),v=>sg(v,4));const sm=bk[2]&&bk[2].querySelectorAll('small');
if(sm&&sm.length>1)sm[0].textContent=`наживо · мін. лот ${d.o.min} · ціни в $ за 1 ${d.coin}`}
else{book(bk[0],x.asks,r.rest?null:r.n,null,0,p3,s0);book(bk[1],y.asks,r.resto?null:r.n,null,0,p3,s0)}}
async function one(d){const g=gen;try{const [x,y]=await Promise.all([bet(d.a),d.k==='hedge'?opt(d.o):bet(d.b)]);if(g!==gen)return 0;
const {full,best}=LV.price(d,x.asks,d.k==='hedge'?y:y.asks),r=best&&best.g>0?best:full||best,t=new Date().toLocaleTimeString('uk-UA');d.at=Date.now();
if(!r){state(d,'bad','● немає обсягу',`${t} · У стаканах зараз немає обсягу для цієї угоди.`);return 1}
draw(d,r,x,y);if(r.g<=0)state(d,'bad','● зараз невигідно',`${t} · Наживо: зараз ця угода невигідна. В останньому скані було ${usd(d.plan)}.`);
else state(d,'good','● наживо',`${t} · Наживо: ціни, кількість і стакани нижче — на цю мить`+(r.n<d.n-1e-6?', розмір менший за план скану, бо так вигідніше':'')+`. В останньому скані було ${usd(d.plan)}.`);
return 1}catch(e){if(g===gen){why.push(e.message);state(d,'off',d.at?'○ ціни застаріли':'○ дані скану',e.message+(d.at?': ціни нижче вже не оновлюються.':': нижче дані останнього скану.'))}return 0}}
async function spots(){await Promise.all([...document.querySelectorAll('.ticker b')].map(async b=>{
const k=(b.previousSibling&&b.previousSibling.textContent||'').replace(/[^A-Z0-9]/g,'');if(!k)return;
try{const j=await get('okx','https://www.okx.com/api/v5/market/ticker?instId='+k+'-USDT'),v=num(((j.data||[])[0]||{}).last);if(v>0)put(b,sg(v,6))}catch(e){}}))}
function kpi(){const rows=[...document.querySelectorAll('#sec-hedge tr.row,#sec-cross tr.row,#sec-ladder tr.row,#sec-digital tr.row')],v=document.querySelectorAll('.kpis .v');
if(!rows.length||v.length<3)return;const g=Math.max(...rows.map(r=>val((r.querySelector('.pill')||{}).textContent||'')).filter(x=>!isNaN(x)));
if(isFinite(g)){put(v[1],usd(g));tone(v[1],g>0?'good':'bad')}
const a=Math.max(...rows.map(r=>val((cells(r)['APR']||{}).textContent||'')).filter(x=>!isNaN(x)));if(isFinite(a))put(v[2],fx(a,0)+'%')}
let busy=0,again=0;async function tick(force){if(busy&&force)again=1;const now=Date.now();if(busy||document.hidden||(!force&&now-seen>IDLE&&now-last<60000))return;busy=1;last=now;why=[];
try{spots();const n=(await Promise.all(D.map(one))).reduce((a,b)=>a+b,0);okN=n;if(n){okAt=Date.now();kpi()}}finally{busy=0}shown=why;clock();if(again){again=0;tick(1)}}
function clock(){const t=document.getElementById('livetxt');if(!t)return;const w=[...new Set(shown)],s=okAt?Math.round((Date.now()-okAt)/1000):null;
t.textContent=!D.length?'○ Угод зараз немає: нова з’явиться тут сама.':(okN?'● ':'○ ')+`Наживо ${okN} з ${D.length}`+(s===null?'':s<2?' · щойно':` · ${s} с тому`)+(w.length?' · '+w.join(', '):'');
t.className=okN?'on':'';document.getElementById('livebar').hidden=false;
document.querySelectorAll('[data-ts]').forEach(e=>{const m=(Date.now()-Date.parse(e.dataset.ts))/60000;e.textContent=m<1?'щойно':m<120?Math.floor(m)+' хв тому':Math.floor(m/60)+' год тому'})}
// ---- a new scan: the list is swapped in place; open deals, filter, sorting and scroll stay as they were
function swap(doc){const M=$('main'),N=$('main',doc);if(!M||!N)return;if(N.dataset.v!==M.dataset.v){location.reload();return}
const open=[...M.querySelectorAll('tr.row.open[id]')].map(r=>r.id),head=e=>e.querySelector('summary').firstChild.textContent.trim();
const det=new Set([...M.querySelectorAll('details.more[open]')].map(head)),cond=new Set([...M.querySelectorAll('details.cond[open]')].map(e=>e.closest('tr.det').previousElementSibling.id));
const f=$('.bar button.on',M),coin=f?f.dataset.c:'',sorts=[...M.querySelectorAll('section[id] th[data-d]')].map(h=>[h.closest('section').id,[...h.parentNode.children].indexOf(h),h.dataset.d]).filter(x=>x[0]!=='sec-more');
const an=[...M.querySelectorAll('tr.row[id],section[id]')].find(e=>e.offsetParent&&e.getBoundingClientRect().bottom>120),at=an&&an.getBoundingClientRect().top;
M.innerHTML=N.innerHTML;['.tabsm','.botnav','.secnav'].forEach(s=>{const a=$(s),b=$(s,doc);if(a&&b)a.innerHTML=b.innerHTML});
const chips=[...document.querySelectorAll('.topnav .chip')],nc=[...doc.querySelectorAll('.topnav .chip')];chips.forEach((c,i)=>{if(nc[i])c.replaceWith(nc[i])});
sorts.forEach(([s,i,d])=>{const t=$('#'+s+' table'),h=t&&t.querySelector('tr').children[i];if(h){h.dataset.d=d==='1'?'-1':'1';srt(h)}});
const b=[...M.querySelectorAll('.bar button')].find(x=>x.dataset.c===coin);if(coin&&b)flt(b);
open.forEach(id=>{const r=document.getElementById(id);if(r&&!r.hidden&&r.nextElementSibling.hidden)tg(r)});
M.querySelectorAll('details.more').forEach(e=>{if(det.has(head(e)))e.open=true});cond.forEach(id=>{const r=document.getElementById(id),e=r&&r.nextElementSibling.querySelector('details.cond');if(e)e.open=true});
const to=an&&an.id&&document.getElementById(an.id);if(to)scrollBy({top:to.getBoundingClientRect().top-at,behavior:'instant'});
if(window.secSpy)secSpy();load();clock();tick(1)}
const ts=d=>($('[data-ts]',d)||{dataset:{}}).dataset.ts;let tag=null;async function fresh(){if(document.hidden)return;try{const r=await fetch(location.pathname,{method:'HEAD',cache:'no-store'}),t=r.headers.get('etag')||r.headers.get('last-modified');
if(!r.ok||!t)return;if(tag===null){tag=t;if(Date.now()-Date.parse(ts(document))<6e5)return}else if(t===tag)return;
const m=document.getElementById('modal');if((m&&!m.hidden)||String(getSelection()))return;
const g=await fetch(location.pathname,{cache:'no-store'});if(!g.ok)return;const doc=new DOMParser().parseFromString(await g.text(),'text/html');tag=t;if(ts(doc)!==ts(document))swap(doc)}catch(e){}}
['pointerdown','pointermove','keydown','scroll','touchstart'].forEach(e=>addEventListener(e,()=>{seen=Date.now()},{passive:true}));
load();clock();tick(1);fresh();setInterval(tick,EVERY);setInterval(clock,1000);setInterval(fresh,20000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){seen=Date.now();tick(1);fresh()}});
})();
"""
