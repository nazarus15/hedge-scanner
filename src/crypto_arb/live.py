"""Live prices of the listed deals, in the reader's browser: every ~10 s the page reads the order books of
the deals it lists and re-prices each plan with the same formulas as the scan (parity test: test_crypto_arb_live).

Polymarket, Deribit, OKX, Bybit and Binance are asked directly (public endpoints, no keys). Kalshi refuses other
sites' pages, so its books come through relay/api/book.js; the owner enters that address once, it stays in the
browser. The scan still decides WHICH deals are listed; this only says what they are worth now. No orders."""

from __future__ import annotations

import json

from . import fees


def _bet(c: dict, side: str) -> dict:
    return {"v": c["venue"], "id": c["market_id"] if c["venue"] == "kalshi" else c.get("no_token") or "",
            "side": side, "mult": c.get("mult") or 1.0, "rate": c.get("fee_rate") or 0.0,
            "exp": c.get("fee_exponent") or 1.0}


def spec(o: dict) -> dict | None:
    """What the page needs to re-price a stored opportunity; None for strategies it does not follow."""
    n, le = o["n_contracts"], o.get("leg_exec") or {}
    maker = o.get("execution") == "maker"
    lim = lambda leg, px: round(px, 6) if maker and le.get(leg, "limit") == "limit" else None  # noqa: E731
    if o["strategy"] == "reverse_hedge" and o.get("option") and o["option_qty"] and n:
        c, op, q = o["contract"], o["option"], o["option_qty"]
        if lim("opt", 1.0) is not None:        # hedge_first off: a resting option order, not followed
            return None
        return {"id": o["anchor"], "k": "hedge", "coin": o["coin"], "n": n, "q": q,
                "cov": abs(o["contract"]["level"] - op["strike"]), "a": _bet(c, "no"),
                "lim": lim("bet", o["cost_bet"] / n), "plan": o["min_profit"],
                # one coin of the option at the touch, net of the sale fee, as the scan valued it
                "exit": (o["profit_touched"] + o["capital"]) / q, "gap": o.get("uncovered_prob") or 0.0,
                "o": {"v": op["venue"], "id": op["instrument"], "coin": op["coin"], "inv": op["settlement"] == "inverse",
                      "index": op["index"], "unit": op.get("contract_unit") or 1.0, "min": op["min_qty"],
                      "step": op["qty_step"], "rate": op["fee_rate"], "cap": op["fee_cap"]}}
    if o["strategy"] in ("cross_venue", "ladder") and o.get("other_contract") and n:
        return {"id": o["anchor"], "k": "pair", "coin": o["coin"], "n": n, "plan": o["min_profit"],
                "a": _bet(o["contract"], "yes"), "b": _bet(o["other_contract"], "no"),
                "lim": lim("bet", o["cost_bet"] / n), "limb": lim("opt", o["cost_option"] / n)}
    return None


def block(deals: list[dict]) -> str:
    """The data, the status line and the script for the deals page."""
    specs = [s for s in map(spec, deals) if s]
    data = json.dumps(specs, ensure_ascii=False).replace("<", "\\u003c")
    return (f"<script type='application/json' id=livedata>{data}</script><script>{MATH}{PAGE}</script>")


STATUS = ("<p class=muted id=livebar hidden><span id=livetxt></span> "
          "<button class=cp type=button onclick='liveSet()'>Адреса для Kalshi</button></p>")

CSS = """
.lv{font-size:12px;margin-top:3px;white-space:nowrap}.lv.good{color:var(--good)}.lv.bad{color:var(--bad)}
.lv.off{color:var(--dim)}.lvbox{border:1px solid var(--line);border-radius:8px;padding:9px 12px;margin:0 0 12px;
background:var(--panel)}.lvbox:empty{display:none}#livebar .cp{margin:0 0 0 6px}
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
return {n,q,cap,A,B,g:m-d.gap*(m+cap),pb:b.worst,rest:b.rest,po:o[1]}},
pair(d,ya,na,n){const y=LV.leg(d.a,ya,d.lim,n),o=LV.leg(d.b,na,d.limb,n);if(!y||!o)return null;
const cap=y.cost+y.fee+o.cost+o.fee;return {n,cap,g:n-cap,pb:y.worst,rest:y.rest,po:o.worst,resto:o.rest}},
sizes(d,x,y){const s=new Set();if(d.k==='hedge'){const r=q=>{const v=Math.floor(q/d.o.step+1e-9)*d.o.step;
if(v>=d.o.min-1e-9&&v<=d.q+1e-9)s.add(+v.toFixed(8))};s.add(d.q);let c=0;for(const [,z] of y){c+=z;r(c)}
c=0;for(const [,z] of x){c+=z;r(c/d.cov)}}
else{s.add(d.n);for(const b of [x,y]){let c=0;for(const [,z] of b){c+=z;const v=Math.floor(c+1e-9);if(v>=5&&v<=d.n)s.add(v)}}}
return [...s]},
price(d,x,y){const f=d.k==='hedge'?LV.hedge:LV.pair,full=f(d,x,y,d.k==='hedge'?d.q:d.n);let best=null;
for(const z of LV.sizes(d,x,y)){const r=f(d,x,y,z);if(r&&(!best||r.g>best.g))best=r}
return {full,best}}};
""".replace("__KM__", str(fees.KALSHI_MAKER_K)).replace("__K__", str(fees.KALSHI_K))

PAGE = """
(function(){
const D=JSON.parse(document.getElementById('livedata').textContent),bar=document.getElementById('livebar'),
txt=document.getElementById('livetxt'),KEY='arb_kalshi_relay',EVERY=10000,H={},C={},TTL={kalshi:20000},IDLE=600000;let seen=Date.now(),last=0;
if(!bar||!D.length)return;bar.hidden=false;
const num=x=>+x,asc=b=>b.filter(l=>l[0]>0&&l[1]>0).sort((a,b)=>a[0]-b[0]);
const usd=x=>(x>=0?'+':'−')+'$'+Math.abs(x).toFixed(2),NAME={kalshi:'Kalshi',polymarket:'Polymarket',deribit:'Deribit',
okx:'OKX',bybit:'Bybit',binance:'Binance'};
const relay=()=>localStorage.getItem(KEY)||'';
window.liveSet=function(){const v=prompt('Адреса твого проєкту на Vercel (Domains), наприклад https://….vercel.app',relay());
if(v===null)return;if(!v.trim()){localStorage.removeItem(KEY);tick();return}
let u;try{u=new URL(/^https?:/.test(v.trim())?v.trim():'https://'+v.trim())}catch(e){u=null}
if(!u||u.protocol!=='https:'){alert('Потрібна адреса, що починається з https://');return}
localStorage.setItem(KEY,u.origin);H.kalshi=null;tick()};
async function get(v,url){const m=C[url];if(m&&Date.now()-m.t<(TTL[v]||5000))return m.j;const h=H[v];if(h&&h.until>Date.now())throw new Error(h.why);
const c=new AbortController(),t=setTimeout(()=>c.abort(),8000);
try{const r=await fetch(url,{signal:c.signal,cache:'no-store',credentials:'omit'});if(!r.ok)throw new Error('HTTP '+r.status);
const j=await r.json();H[v]=null;C[url]={t:Date.now(),j};return j}
catch(e){const n=(h?h.n:0)+1,why=NAME[v]+' не відповідає';H[v]={n,why,until:Date.now()+Math.min(300000,15000*Math.pow(2,n-1))};throw new Error(why)}
finally{clearTimeout(t)}}
async function bet(l){if(l.v==='kalshi'){if(!relay()){const e=new Error('для Kalshi додай адресу вгорі');throw e}
const j=await get('kalshi',relay()+'/api/book?t='+encodeURIComponent(l.id)),o=j.orderbook_fp||{};
return asc(((l.side==='no'?o.yes_dollars:o.no_dollars)||[]).map(x=>[+(1-num(x[0])).toFixed(6),num(x[1])]))}
if(!l.id)throw new Error('немає ідентифікатора ринку');
const j=await get('polymarket','https://clob.polymarket.com/book?token_id='+encodeURIComponent(l.id));
return l.side==='no'?asc((j.asks||[]).map(x=>[+(num(x.price)*l.mult).toFixed(6),num(x.size)/l.mult]))
:asc((j.bids||[]).map(x=>[+(1-num(x.price)*l.mult).toFixed(6),num(x.size)/l.mult]))}
async function opt(o){const id=encodeURIComponent(o.id);let j;
if(o.v==='deribit'){j=(await get(o.v,'https://www.deribit.com/api/v2/public/get_order_book?depth=20&instrument_name='+id)).result;
if(j.index_price&&(o.inv||j.index_price>0))o.index=j.index_price;
return asc((j.asks||[]).map(x=>[num(x[0])*(o.inv?o.index:1),num(x[1])]))}
if(o.v==='okx'){if(o.inv){const i=await get(o.v,'https://www.okx.com/api/v5/market/index-tickers?instId='+encodeURIComponent(o.coin)+'-USD');
const p=num(((i.data||[])[0]||{}).idxPx);if(p>0)o.index=p}
j=(await get(o.v,'https://www.okx.com/api/v5/market/books?sz=20&instId='+id)).data[0];
return asc((j.asks||[]).map(x=>[num(x[0])*(o.inv?o.index:1),num(x[1])*o.unit]))}
if(o.v==='bybit'){j=(await get(o.v,'https://api.bybit.com/v5/market/orderbook?category=option&limit=25&symbol='+id)).result;
return asc((j.a||[]).map(x=>[num(x[0]),num(x[1])]))}
j=await get(o.v,'https://eapi.binance.com/eapi/v1/depth?limit=20&symbol='+id);
return asc((j.asks||[]).map(x=>[num(x[0])/o.unit,num(x[1])*o.unit]))}
function show(d,cls,short,long){const r=document.getElementById(d.id);if(!r)return;const p=r.querySelector('.pill');if(!p)return;
let s=r.querySelector('.lv');if(!s){s=document.createElement('div');p.parentNode.insertBefore(s,p.nextSibling)}
s.className='lv '+cls;s.textContent=short;const det=r.nextElementSibling,ol=det&&det.querySelector('ol.steps');if(!ol)return;
let b=det.querySelector('.lvbox');if(!b){b=document.createElement('div');b.className='lvbox';ol.parentNode.insertBefore(b,ol)}
b.textContent=long}
const q=x=>(+x.toFixed(4)).toLocaleString('en-US'),px=x=>x>=100?x.toFixed(2):(+x.toPrecision(4)).toString();
function plan(d,r){const w=(p,rest)=>(rest?'лімітка ':'не дорожче ')+px(p);
return d.k==='hedge'?`NO ${q(r.n)} (${w(r.pb,r.rest)}) + опціон ${q(r.q)} ${d.coin} (не дорожче $${px(r.po)})`
:`YES ${q(r.n)} (${w(r.pb,r.rest)}) + NO ${q(r.n)} (${w(r.po,r.resto)})`}
async function one(d){try{const x=await bet(d.a),y=d.k==='hedge'?await opt(d.o):await bet(d.b),{full,best}=LV.price(d,x,y);
d.at=Date.now();const t=new Date().toLocaleTimeString('uk-UA'),fu=full?`Повний план зараз: ${usd(full.g)}.`:'На повний план у стаканах уже не вистачає обсягу.';
if(!best||best.g<=0)show(d,'bad','● зараз невигідно'+(best?' '+usd(best.g):''),`${t} · Зараз ця угода невигідна. ${fu}`);
else show(d,'good','● зараз '+usd(best.g),`${t} · Найвигідніше зараз: ${plan(d,best)}. Капітал $${best.cap.toFixed(0)}, гарантовано ${usd(best.g)}. ${fu}`);
return true}catch(e){show(d,'off',d.at?'○ ціни застаріли':'○ дані скану',e.message+': показано дані останнього скану.');return false}}
let busy=false;async function tick(){const now=Date.now();if(busy||document.hidden||(now-seen>IDLE&&now-last<60000))return;busy=true;last=now;let ok=0;
try{for(const d of D){if(await one(d))ok++;await new Promise(r=>setTimeout(r,250))}}finally{busy=false}
txt.textContent=(ok?'● ':'○ ')+`Ціни наживо: ${ok} з ${D.length} угод, ${Date.now()-seen>IDLE?'раз на хвилину (сторінка без дії)':'кожні '+EVERY/1000+' с, Kalshi — кожні '+TTL.kalshi/1000+' с'}.`+
(!relay()&&D.some(d=>d.a.v==='kalshi'||(d.b&&d.b.v==='kalshi'))?' Для угод із Kalshi додай адресу:':'')}
['pointerdown','pointermove','keydown','scroll','touchstart'].forEach(e=>addEventListener(e,()=>{seen=Date.now()},{passive:true}));
tick();setInterval(tick,EVERY);document.addEventListener('visibilitychange',()=>{if(!document.hidden)tick()});
})();
"""

# A new scan is on the page within a minute: reload when the published file changed and nothing is open.
RELOAD = """
(function(){let tag=null;setInterval(async()=>{if(document.hidden)return;try{
const r=await fetch(location.pathname,{method:'HEAD',cache:'no-store'}),t=r.headers.get('etag')||r.headers.get('last-modified');
if(!r.ok||!t)return;if(tag===null){tag=t;return}
if(t!==tag&&!document.querySelector('tr.row.open,details.more[open],#modal:not([hidden])'))location.reload()}catch(e){}},60000)})();
"""
