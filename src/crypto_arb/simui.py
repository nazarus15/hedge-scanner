"""Browser side of the simulation page: the settings window and the filters of the position tables."""

from __future__ import annotations

CSS = """
.desk .wide{width:calc(100vw - 56px);max-width:1900px;margin-left:50%;transform:translateX(-50%)}
.wide .tbl{overflow:visible}
.desk .wide table.pos>tbody>tr>td,.desk .wide table.pos>tbody>tr>th{white-space:normal;padding:8px 7px}
.desk .wide table.pos>tbody>tr>td.n{white-space:nowrap}
.desk .wide table.pos>tbody>tr>td.l{min-width:190px}
table.pos th[data-k]{cursor:pointer;user-select:none}table.pos th[data-k]:hover{color:var(--fg)}
table.pos th.up::after{content:" ▲";color:var(--acc)}table.pos th.dn::after{content:" ▼";color:var(--acc)}
.fbox{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:0 0 10px}
.fchips{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.fchips button,.fbtn{font:500 13px Inter,sans-serif;padding:6px 12px;border-radius:999px;cursor:pointer;
background:var(--panel2);color:var(--mute);border:1px solid var(--line)}
.fchips button:hover,.fbtn:hover{color:var(--fg)}
.fchips button.on{background:var(--accbg);color:var(--acc);border-color:rgba(91,157,255,.4)}
.fgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:10px 12px;margin-top:12px}
.fgrid[hidden]{display:none}
.fc>span{display:block;font-size:11px;color:var(--mute);text-transform:uppercase;letter-spacing:.05em;margin-bottom:4px}
.fc .r{display:grid;grid-template-columns:1fr 1fr;gap:5px}
.fc input,.fc select{width:100%;min-width:0;background:var(--bg);color:var(--fg);border:1px solid var(--line);
border-radius:7px;padding:6px 8px;font:13px Inter,sans-serif;color-scheme:dark}
.fc input:focus,.fc select:focus{outline:none;border-color:var(--acc)}.fc.act input,.fc.act select{border-color:var(--acc)}
.fsum{margin-top:10px;font-size:13px;color:var(--mute)}.fsum b{color:var(--fg)}.fsum b.good{color:var(--good)}
.fsum b.bad{color:var(--bad)}
.setbar{display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);
border-radius:12px;padding:12px 16px;margin:12px 0}.setbar .btn{margin:0}.setbar .t{flex:1;min-width:220px}
.setbar .chips{margin-top:6px}
#modal>div.sset{max-width:760px;max-height:calc(100vh - 40px);overflow:auto;padding:0}
.sset .hd,.sset .ft{position:sticky;background:var(--panel);z-index:2;padding:14px 20px;display:flex;gap:10px;align-items:center}
.sset .hd{top:0;border-bottom:1px solid var(--line);justify-content:space-between}.sset .hd h3{margin:0;font-size:17px}
.sset .ft{bottom:0;border-top:1px solid var(--line);flex-wrap:wrap}.sset .ft .btn{margin:0}
.sset .bd{padding:6px 20px 16px}.sset fieldset{border:0;padding:0;margin:16px 0 0}
.sset legend{padding:0;font-weight:600;font-size:14px}.sset .h{color:var(--mute);font-size:12px;margin:2px 0 8px}
.sset .ck{display:flex;flex-wrap:wrap;gap:7px}
.sset .ck label{display:inline-flex;gap:7px;align-items:center;padding:7px 11px;border-radius:8px;cursor:pointer;
border:1px solid var(--line);background:var(--panel2);font-size:13px}.sset .ck label:has(:checked){border-color:var(--acc)}
.sset input[type=checkbox],.sset input[type=radio]{accent-color:var(--acc);width:16px;height:16px;margin:0}
.sset .fgrid{margin-top:0}.sset .fc input{font-size:15px;padding:8px 10px}
.mob .sset .fgrid{grid-template-columns:1fr 1fr}.mob .sset .bd{padding:4px 14px 14px}
"""

JS = r"""
const D=JSON.parse(document.getElementById('simdata').textContent);let draft=null;
/*GH*/
const usd=x=>(x<0?'−$':'+$')+Math.abs(x).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const fcls=x=>x>0?'good':x<0?'bad':'';
// ---- filters and sorting of a position table ----
function FT(id){const box=document.getElementById('f-'+id),tb=document.querySelector('#t-'+id+' tbody');if(!box||!tb)return;
const cols=D.cols[id],rows=[...tb.querySelectorAll('tr.row')].map(r=>({r,d:r.nextElementSibling,f:JSON.parse(r.dataset.f)}));
const KEY='simf_'+id;let st={f:{},s:'',o:1,open:false};try{st=Object.assign(st,JSON.parse(LS[KEY]||'{}'))}catch(e){}
const save=()=>{try{LS[KEY]=JSON.stringify(st)}catch(e){}};
const ctl=c=>{const v=st.f[c.k]||{};if(c.t==='text')return`<input data-k="${c.k}" data-p=q placeholder="пошук" value="${esc(v.q||'')}">`;
if(c.t==='sel'){const vals=[...new Set(rows.map(x=>x.f[c.k]).filter(x=>x!==''&&x!=null))].sort();
return`<select data-k="${c.k}" data-p=q><option value="">усі</option>${c.k==='ver'?`<option value="*" ${v.q==='*'?'selected':''}>✅ усі перевірені</option>`:''}${vals.map(x=>`<option ${v.q===x?'selected':''}>${esc(x)}</option>`).join('')}</select>`}
const ty=c.t==='date'?'date':'number';return`<div class=r><input type=${ty} step=any data-k="${c.k}" data-p=a placeholder="від" title="від" value="${esc(v.a??'')}"><input type=${ty} step=any data-k="${c.k}" data-p=b placeholder="до" title="до" value="${esc(v.b??'')}"></div>`};
const CH=D.chips[id];
box.innerHTML=`<div class=fchips>${CH.map((c,i)=>`<button data-c=${i}>${esc(c.l)}</button>`).join('')}<button data-x=open>⚙ Фільтри по колонках</button><button data-x=reset hidden>✕ Скинути</button></div>
<div class=fgrid></div><div class=fsum></div>`;
const grid=box.querySelector('.fgrid'),q=s=>box.querySelector(s);
const draw=()=>{grid.innerHTML=cols.map(c=>`<label class=fc data-c="${c.k}"><span>${esc(c.l)}</span>${ctl(c)}</label>`).join('')
+`<label class=fc><span>Сортувати за</span><select data-sort><option value="">як є (нові зверху)</option>${cols.map(c=>`<option value="${c.k}" ${st.s===c.k?'selected':''}>${esc(c.l)}</option>`).join('')}</select></label>`
+`<label class=fc><span>Порядок</span><select data-ord><option value=1 ${st.o>0?'selected':''}>за зростанням ▲</option><option value=-1 ${st.o<0?'selected':''}>за спаданням ▼</option></select></label>`};
const on=v=>v&&((v.q??'')!==''||(v.a??'')!==''||(v.b??'')!=='');
const ok=x=>cols.every(c=>{const v=st.f[c.k];if(!on(v))return true;const y=x.f[c.k];
if(c.t==='text')return x.f.txt.includes(String(v.q).toLowerCase().trim());
if(c.t==='sel')return v.q==='*'?x.f.vd===1:y===v.q;
if(y==null||y==='')return false;if(c.t==='date'){const d=y.slice(0,10);return(!v.a||d>=v.a)&&(!v.b||d<=v.b)}
return((v.a??'')===''||y>=+v.a)&&((v.b??'')===''||y<=+v.b)});
const same=c=>JSON.stringify(Object.fromEntries(Object.entries(st.f).filter(e=>on(e[1])).sort()))===JSON.stringify(Object.fromEntries(Object.entries(c.f).sort()));
function apply(){let n=0,pnl=0,plan=0,cap=0,win=0;const act=Object.values(st.f).some(on);
rows.forEach(x=>{const s=ok(x);x.r.hidden=!s;if(!s){x.d.hidden=true;x.r.classList.remove('open')}else{n++;pnl+=x.f.pnl||0;plan+=x.f.gplan||0;cap+=x.f.cap||0;win+=(x.f.pnl||0)>0}});
const l=st.s?[...rows].sort((a,b)=>{const p=a.f[st.s],r=b.f[st.s];if(p==null||p==='')return 1;if(r==null||r==='')return-1;
return(typeof p==='number'?p-r:String(p).localeCompare(String(r),'uk'))*st.o}):rows;l.forEach(x=>tb.append(x.r,x.d));
tb.querySelectorAll('th[data-k]').forEach(h=>{h.classList.toggle('up',h.dataset.k===st.s&&st.o>0);h.classList.toggle('dn',h.dataset.k===st.s&&st.o<0)});
grid.querySelectorAll('.fc[data-c]').forEach(e=>e.classList.toggle('act',!!on(st.f[e.dataset.c])));grid.hidden=!st.open;
box.querySelectorAll('[data-c].on').forEach(b=>b.classList.remove('on'));CH.forEach((c,i)=>q(`button[data-c="${i}"]`).classList.toggle('on',same(c)));
q('[data-x=open]').classList.toggle('on',st.open);q('[data-x=reset]').hidden=!act&&!st.s;
q('.fsum').innerHTML=`Показано <b>${n}</b> з ${rows.length} · ${id==='open'?'зараз':'ПнЛ'} <b class=${fcls(pnl)}>${usd(pnl)}</b>${id==='open'?` · план арбітражних <b>${usd(plan)}</b>`:` · у плюсі <b>${win}</b>`} · капітал <b>$${Math.round(cap).toLocaleString('en-US')}</b>`;save()}
box.addEventListener('input',e=>{const t=e.target;if(t.dataset.k){st.f[t.dataset.k]=Object.assign({},st.f[t.dataset.k],{[t.dataset.p]:t.value})}
else if('sort' in t.dataset)st.s=t.value;else if('ord' in t.dataset)st.o=+t.value;apply()});
box.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.c!=null)st.f=JSON.parse(JSON.stringify(CH[+b.dataset.c].f));
else if(b.dataset.x==='open')st.open=!st.open;else{st.f={};st.s='';st.o=1}draw();apply()});
tb.querySelectorAll('th[data-k]').forEach(h=>h.onclick=()=>{if(st.s===h.dataset.k){if(st.o>0)st.o=-1;else{st.s='';st.o=1}}else{st.s=h.dataset.k;st.o=1}draw();apply()});
draw();apply()}
// ---- settings of the simulation ----
const S=D.settings,NUM=[['Термін угоди, днів',[['days_min','Від'],['days_max','До (макс. 400)']]],
['Капітал сигналу, $',[['cap_min','Від'],['cap_max','До (0 = без межі)']],'Скільки грошей потребує вся угода. Менші й більші сигнали пропускаються.'],
['Мінімальний результат',[['profit_min','Прибуток, $'],['roi_min','За строк, %'],['apr_min','APR, % річних']],'Гарантований прибуток арбітражних угод. На ризикові типи не діє.'],
['Ризик',[['dist_min','Відстань до рівня, % від'],['loss_max','Макс. збиток ризикових, $'],['max_level','Угод на один рівень']],'Збиток: гірший випадок «Ставка + ф\'ючерс» і дзеркального хеджу; 0 = без межі.'],
['Скільки тримати одночасно',[['max_open','Відкритих угод'],['max_total','Капітал разом, $']],'0 = без межі. Коли місць мало, першими беруться угоди з більшим APR.']];
function boxes(k,opts,sel){return`<div class=ck>${opts.map(o=>`<label><input type=checkbox name="${k}" value="${esc(o[0])}" ${sel.includes(o[0])?'checked':''}>${esc(o[1])}</label>`).join('')}</div>`}
function simForm(v){v=v||draft||S.now;const f=(k,l)=>`<label class=fc><span>${l}</span><input type=number min=0 step=any name="${k}" value="${esc(v[k])}"></label>`;
$('#modal').hidden=false;$('#modal').innerHTML=`<div class=sset><form onsubmit="saveSim();return false"><div class=hd><h3>Налаштування симуляції</h3><button type=button class=fbtn onclick="closeSim()">✕</button></div><div class=bd>
<fieldset><div class=ck><label><input type=checkbox name=on ${v.on?'checked':''}>Відкривати нові угоди автоматично</label></div></fieldset>
<fieldset><legend>Типи угод</legend><div class=h>⚠️ — не арбітраж, можливий збиток.</div>${boxes('types',S.types,v.types)}</fieldset>
<fieldset><legend>Скільки вкладати в угоду</legend><div class=ck><label><input type=radio name=mode value=0 ${v.size?'':'checked'}>Весь обсяг сигналу</label><label><input type=radio name=mode value=1 ${v.size?'checked':''}>Фіксована сума</label></div>
<div class=fgrid style="margin-top:8px">${f('size','Сума, $')}</div><div class=h>Якщо сигнал менший за суму, береться весь сигнал.</div></fieldset>
${NUM.map(g=>`<fieldset><legend>${g[0]}</legend>${g[2]?`<div class=h>${g[2]}</div>`:''}<div class=fgrid>${g[1].map(x=>f(x[0],x[1])).join('')}</div></fieldset>`).join('')}
<fieldset><legend>Монети</legend>${boxes('coins',S.coins.map(c=>[c,c]),v.coins.length?v.coins:S.coins)}</fieldset>
<fieldset><legend>Майданчики ставок</legend>${boxes('bets',S.bets,v.bets)}</fieldset>
<fieldset><legend>Біржі опціонів</legend>${boxes('options',S.options,v.options)}</fieldset>
<fieldset><legend>Дострокове закриття</legend><div class=h>Діє на всі відкриті симуляції, крім «Ставка + ф'ючерс».</div><div class=ck><label><input type=checkbox name=early_close ${v.early_close?'checked':''}>Закривати, коли продати зараз вигідніше за план</label></div><div class=fgrid style="margin-top:8px">${f('early_gain','Вигідніше щонайменше на, $')}</div></fieldset>
</div><div class=ft><button class='btn go'>Зберегти</button><button type=button class=btn onclick="simForm(S.def)">Стандартні</button><span class=muted>Діє з наступного скану, на нові угоди.</span></div></form></div>`;
const F=$('#modal form');F.size.addEventListener('input',()=>{F.mode.value=+F.size.value>0?'1':'0'})}
function readForm(){const F=$('#modal form'),v={},all=n=>[...F.querySelectorAll(`[name="${n}"]:checked`)].map(x=>x.value);
v.on=F.on.checked;v.early_close=F.early_close.checked;['types','bets','options','coins'].forEach(k=>v[k]=all(k));
F.querySelectorAll('input[type=number]').forEach(i=>v[i.name]=+i.value||0);if(F.mode.value==='0')v.size=0;
const e=!v.types.length?'Обери хоча б один тип угод':!v.coins.length?'Обери хоча б одну монету':!v.bets.length?'Обери хоча б один майданчик ставок':F.mode.value==='1'&&!v.size?'Вкажи суму на угоду':v.days_max>400||v.days_max<.25?'Термін «до» — від 0.25 до 400 днів':v.days_min>v.days_max?'Термін «від» більший за «до»':v.cap_max&&v.cap_min>v.cap_max?'Капітал «від» більший за «до»':v.max_level<1?'Угод на один рівень: щонайменше 1':'';
if(v.coins.length===S.coins.length)v.coins=[];return[v,e]}
function closeSim(){draft=null;closeM()}
async function saveSim(){const[v,e]=readForm();if(e)return toast('⚠️ '+e);draft=v;if(await act({kind:'sim_settings',settings:v}))closeSim()}
function render(){const a=queue().filter(x=>x.kind==='sim_settings').pop(),done=a&&D.applied.includes(a.id);
if(done)saveQ(queue().filter(x=>x.id!==a.id));$('#simwait').hidden=!a||done;if(draft&&LS[TOK]&&$('#modal').hidden)simForm(draft)}
async function poll(){const a=queue().filter(x=>x.kind==='sim_settings').pop();if(!a)return;try{const r=await fetch('trade.json?t='+Date.now(),{cache:'no-store'});if(!r.ok)return;
const m=((await r.json()).applied||[]).find(x=>x.id===a.id);if(!m)return;saveQ(queue().filter(x=>x.id!==a.id));toast((m.ok?'✅ ':'⚠️ ')+esc(m.result),9000);if(m.ok)setTimeout(()=>location.reload(),2500);else render()}catch(e){}}
FT('open');FT('closed');render();setInterval(poll,60000);
$('#modal').addEventListener('click',e=>{if(e.target.id==='modal')closeSim()});
"""
