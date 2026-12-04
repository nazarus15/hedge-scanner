/* hedge-scanner dashboard: vanilla JS, no dependencies, charts are inline SVG drawn below.
   Read-only: only GET requests to /api/*; in an exported report the data is embedded (window.__DATA__). */
"use strict";

const SEP = "\u0001";
const EMBED = window.__DATA__ || null;
const state = { tab: "scanner", tournament: "", participant: "", sort: { key: "ev", dir: -1 },
  verdict: "", scannerTournament: "", overview: null };

// ------------------------------------------------------------------ data access

async function api(name, params = {}) {
  if (EMBED) {
    const key = Object.values(params).join(SEP);
    const hit = (EMBED[name] || {})[key];
    if (hit === undefined) throw new Error("немає даних у знімку");
    return hit;
  }
  const qs = new URLSearchParams(params).toString();
  const res = await fetch(`api/${name}${qs ? "?" + qs : ""}`);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

// ------------------------------------------------------------------ DOM + formatting helpers

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false)
    n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return n;
}
const SVGNS = "http://www.w3.org/2000/svg";
function sv(tag, attrs = {}, text) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
}
const isNum = (x) => typeof x === "number" && isFinite(x);
const probTick = (v, step) => prob(v, step !== undefined && step < 0.01 ? 1 : 0);
const pct = (x, d = 1) => isNum(x) ? `${x > 0 ? "+" : ""}${(x * 100).toFixed(d)}%` : "—";
const prob = (x, d = 1) => isNum(x) ? `${(x * 100).toFixed(d)}%` : "—";
const num = (x, d = 3) => isNum(x) ? x.toFixed(d) : "—";
const usd = (x) => isNum(x) ? `$${x.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : "—";
const signCls = (x) => isNum(x) ? (x > 0 ? "pos" : x < 0 ? "neg" : null) : null;
function when(ts, withYear = false) {
  if (!ts) return "—";
  const d = new Date(ts);
  if (isNaN(d)) return String(ts);
  return d.toLocaleString("uk-UA", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
    ...(withYear ? { year: "numeric" } : {}) });
}
function verdictClass(v) {
  if (!v) return "";
  if (v.startsWith("🟢") || v.startsWith("💰")) return "good";
  if (v.startsWith("🟡")) return "warn";
  if (v.startsWith("🔴") || v.startsWith("⛔")) return "crit";
  return "";
}
// a verdict already starts with its own icon (🟢/🟡/🔴/⏳/⛔): no extra status dot then
const badge = (text, cls) => el("span", { class: `badge ${cls || ""} ${/^[\p{L}\p{N}]/u.test(text || "") ? "" : "nodot"}` }, text || "—");
const statusColor = { good: "var(--good)", warn: "var(--warn)", crit: "var(--crit)", "": "var(--ink-2)" };

function select(label, options, value, onchange) {
  const s = el("select", { onchange: (e) => onchange(e.target.value) },
    options.map(([v, t]) => el("option", { value: v, selected: v === value ? "" : null }, t)));
  return el("label", {}, label, s);
}
function table(head, rows) {
  return el("div", { class: "tablewrap" }, el("table", {},
    el("thead", {}, el("tr", {}, head.map(([t, cls]) => el("th", { class: cls }, t)))),
    el("tbody", {}, rows)));
}
const td = (v, cls) => el("td", { class: cls }, v);
const tile = (label, value, cls) => el("div", { class: "tile" }, el("div", { class: "label" }, label),
  el("div", { class: `value ${cls || ""}` }, value));
const empty = (t) => el("p", { class: "empty" }, t);

// ------------------------------------------------------------------ tooltip

const tip = document.getElementById("tooltip");
function showTip(evt, title, rows) {
  tip.replaceChildren(el("div", { class: "t" }, title),
    ...rows.map(([key, label, value]) => el("div", { class: "row" },
      el("span", {}, key, label), el("b", {}, value))));
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let x = evt.clientX + 14, y = evt.clientY + 14;
  if (x + r.width > innerWidth - 8) x = evt.clientX - r.width - 14;
  if (y + r.height > innerHeight - 8) y = evt.clientY - r.height - 14;
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
}
const hideTip = () => { tip.hidden = true; };
const lineKey = (color, cls = "") => el("i", { class: `key ${cls}`, style: `border-color:${color};background:${cls ? color : ""}` });

// ------------------------------------------------------------------ charts (inline SVG)

function niceTicks(lo, hi, count = 4) {
  const span = hi - lo || Math.abs(hi) || 1;
  const raw = span / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
  const ticks = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + step * 1e-9; t += step) ticks.push(+t.toFixed(10));
  return ticks;
}
function timeTicks(x0, x1, maxTicks = 6) {
  /* ticks on whole hours / local midnights, so labels never repeat */
  const H = 3600e3, DAY = 24 * H;
  const steps = [H, 3 * H, 6 * H, 12 * H, DAY, 2 * DAY, 7 * DAY, 14 * DAY, 30 * DAY];
  const step = steps.find((s) => (x1 - x0) / s <= maxTicks) || steps[steps.length - 1];
  const d = new Date(x0); d.setHours(0, 0, 0, 0);
  let t = d.getTime();
  while (t < x0) t += step;
  const out = [];
  for (; t <= x1; t += step) out.push(t);
  return { ticks: out, daily: step >= DAY };
}

/* series: [{name, color, pts: [[x, y|null]], band?: [[x, lo, hi]], kind: "line"|"ref", step?: bool}]
   markers: [{x, y, cls, label}] — verdict changes etc. Hover: crosshair snaps to nearest x. */
function lineChart(host, { series, markers = [], yFmt = (v) => num(v, 2), height = 240, yPad = 0.06,
  yInclude = [] }) {
  const legend = el("div", { class: "legend" });
  const drawn = series.filter((s) => s.pts.some((p) => isNum(p[1])) || (s.band || []).length);
  if (!drawn.length) { host.append(empty("Немає даних для графіка.")); return; }
  if (drawn.length > 1) {
    for (const s of drawn) {
      legend.append(el("span", {}, lineKey(s.color, s.kind === "ref" ? "ref" : ""), s.name));
      if (s.band && s.band.length) legend.append(el("span", {}, lineKey(s.color, "band"), `${s.bandName || "bid–ask"}`));
    }
    if (markers.length) legend.append(el("span", {}, lineKey("var(--ink-2)", "dot"), "зміна вердикту"));
    host.append(legend);
  }
  const W = Math.max(320, host.clientWidth || 640), H = height;
  const m = { l: 46, r: 86, t: 10, b: 24 };
  const xs = [], ys = [...yInclude];
  for (const s of drawn) {
    for (const [x, y] of s.pts) { xs.push(x); if (isNum(y)) ys.push(y); }
    for (const [x, lo, hi] of s.band || []) { xs.push(x); if (isNum(lo)) ys.push(lo); if (isNum(hi)) ys.push(hi); }
  }
  for (const mk of markers) { xs.push(mk.x); if (isNum(mk.y)) ys.push(mk.y); }
  let x0 = Math.min(...xs), x1 = Math.max(...xs);
  if (x0 === x1) { x0 -= 3600e3; x1 += 3600e3; }
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = (y1 - y0 || Math.abs(y1) || 1) * yPad; y0 -= pad; y1 += pad;
  const X = (x) => m.l + (x - x0) / (x1 - x0) * (W - m.l - m.r);
  const Y = (y) => m.t + (1 - (y - y0) / (y1 - y0)) * (H - m.t - m.b);
  const svg = sv("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img" });
  const yt = niceTicks(y0, y1).filter((t) => t >= y0 && t <= y1);
  const yStep = yt.length > 1 ? yt[1] - yt[0] : 1;
  for (const t of yt) {   // yFmt gets the tick step so narrow ranges get more decimals
    svg.append(sv("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }));
    svg.append(sv("text", { x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }, yFmt(t, yStep)));
  }
  svg.append(sv("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b }));
  const tt = timeTicks(x0, x1, W < 500 ? 3 : 6);
  for (const t of tt.ticks) {
    const d = new Date(t);
    const midnight = d.getHours() === 0 && d.getMinutes() === 0;
    const lab = tt.daily || midnight ? d.toLocaleDateString("uk-UA", { day: "2-digit", month: "2-digit" })
      : d.toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
    svg.append(sv("text", { x: X(t), y: H - 6, "text-anchor": "middle" }, lab));
  }
  for (const s of drawn) {   // bands under lines: series hue at ~12% opacity
    const b = (s.band || []).filter((p) => isNum(p[1]) && isNum(p[2]));
    if (b.length < 2) continue;
    const d = b.map((p, i) => `${i ? "L" : "M"}${X(p[0])},${Y(p[2])}`).join("") +
      b.slice().reverse().map((p) => `L${X(p[0])},${Y(p[1])}`).join("") + "Z";
    svg.append(sv("path", { d, fill: s.color, "fill-opacity": 0.12, stroke: "none" }));
  }
  const ends = [];
  for (const s of drawn) {
    let d = "", pen = false, prevY = null;
    for (const [x, y] of s.pts) {
      if (!isNum(y)) { pen = false; continue; }
      if ((s.kind === "ref" || s.step) && pen) d += `L${X(x)},${Y(prevY)}`; // step: value holds until the next one
      d += `${pen ? "L" : "M"}${X(x)},${Y(y)}`; pen = true; prevY = y;
    }
    if (s.kind === "ref" && pen) d += `L${W - m.r},${Y(prevY)}`;
    svg.append(sv("path", { d, class: s.kind === "ref" ? "ref" : "line", stroke: s.kind === "ref" ? null : s.color }));
    const valid = s.pts.filter((p) => isNum(p[1]));
    const last = valid[valid.length - 1];
    if (valid.length === 1 && s.kind !== "ref") svg.append(sv("circle", { class: "dot", cx: X(last[0]), cy: Y(last[1]), r: 4, fill: s.color }));
    if (last) ends.push({ y: Y(last[1]), text: `${s.short || s.name} ${yFmt(last[1])}` });
  }
  ends.sort((a, b) => a.y - b.y);
  let lastY = -1e9;
  for (const e of ends) {   // direct end labels; a colliding one is left to the legend + tooltip
    if (e.y - lastY < 13) continue;
    svg.append(sv("text", { class: "endlabel", x: W - m.r + 6, y: e.y + 4 }, e.text));
    lastY = e.y;
  }
  for (const mk of markers) {
    const cy = isNum(mk.y) ? Y(mk.y) : m.t + 4;
    svg.append(sv("circle", { class: "dot", cx: X(mk.x), cy, r: 5, fill: statusColor[mk.cls] || statusColor[""] }));
  }
  // hover layer
  const cross = sv("line", { class: "cross", y1: m.t, y2: H - m.b, visibility: "hidden" });
  svg.append(cross);
  const allX = [...new Set(xs)].sort((a, b) => a - b);
  const hit = sv("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" });
  hit.addEventListener("pointermove", (evt) => {
    const r = svg.getBoundingClientRect();
    const px = (evt.clientX - r.left) * (W / r.width);
    const xv = x0 + (px - m.l) / (W - m.l - m.r) * (x1 - x0);
    const nx = allX.reduce((a, b) => Math.abs(b - xv) < Math.abs(a - xv) ? b : a, allX[0]);
    cross.setAttribute("x1", X(nx)); cross.setAttribute("x2", X(nx)); cross.setAttribute("visibility", "visible");
    const rows = [];
    for (const s of drawn) {
      const valid = s.pts.filter((p) => isNum(p[1]));
      const near = s.kind === "ref" ? valid.filter((p) => p[0] <= nx).pop()   // step: value in force at nx
        : s.step ? valid.filter((p) => p[0] <= nx).pop() : valid.find((p) => p[0] === nx);
      if (near) {
        rows.push([lineKey(s.color, s.kind === "ref" ? "ref" : ""), s.name, yFmt(near[1])]);
      }
      const bn = (s.band || []).find((p) => p[0] === nx);
      if (bn && isNum(bn[1]) && isNum(bn[2])) rows.push([lineKey(s.color, "band"), "bid / ask", `${yFmt(bn[1])} / ${yFmt(bn[2])}`]);
    }
    for (const mk of markers.filter((k) => k.x === nx)) rows.push([lineKey(statusColor[mk.cls] || statusColor[""], "dot"), "вердикт", mk.label]);
    showTip(evt, when(nx, true), rows);
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  svg.append(hit);
  host.append(svg);
}

function sparkline(values, w = 120, h = 28) {
  const pts = values.filter((p) => isNum(p[1]));
  const svg = sv("svg", { class: "spark", width: w, height: h, viewBox: `0 0 ${w} ${h}` });
  if (!pts.length) return svg;
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (x0 === x1) { x0 -= 1; x1 += 1; }
  if (y1 - y0 < 0.02) { const c = (y0 + y1) / 2; y0 = c - 0.01; y1 = c + 0.01; }
  const X = (x) => 4 + (x - x0) / (x1 - x0) * (w - 8), Y = (y) => 4 + (1 - (y - y0) / (y1 - y0)) * (h - 8);
  svg.append(sv("path", { class: "line", fill: "none", d: pts.map((p, i) => `${i ? "L" : "M"}${X(p[0])},${Y(p[1])}`).join("") }));
  const l = pts[pts.length - 1];
  svg.append(sv("circle", { cx: X(l[0]), cy: Y(l[1]), r: 2.5, fill: "var(--s1)" }));
  return svg;
}

function scatter(host, { points, xFmt, yFmt, xLabel, yLabel, height = 260 }) {
  /* points: [{x, y, color, label}] with a y = x diagonal (calibration / reliability). */
  if (!points.length) { host.append(empty("Немає кошиків.")); return; }
  const W = Math.max(320, host.clientWidth || 480), H = height, m = { l: 46, r: 16, t: 24, b: 36 };
  const X = (x) => m.l + x * (W - m.l - m.r), Y = (y) => m.t + (1 - y) * (H - m.t - m.b);
  const svg = sv("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img" });
  for (const t of [0, 0.25, 0.5, 0.75, 1]) {
    svg.append(sv("line", { class: "gridline", x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }));
    svg.append(sv("text", { x: m.l - 6, y: Y(t) + 4, "text-anchor": "end" }, yFmt(t)));
    svg.append(sv("text", { x: X(t), y: H - m.b + 14, "text-anchor": "middle" }, xFmt(t)));
  }
  svg.append(sv("line", { class: "ref", x1: X(0), y1: Y(0), x2: X(1), y2: Y(1) }));
  svg.append(sv("text", { x: (m.l + W - m.r) / 2, y: H - 4, "text-anchor": "middle" }, xLabel));
  svg.append(sv("text", { x: 4, y: 10 }, yLabel));
  for (const p of points) {
    const g = sv("g", { tabindex: 0 });
    g.append(sv("circle", { cx: X(p.x), cy: Y(p.y), r: 12, fill: "transparent" }));
    g.append(sv("circle", { class: "dot", cx: X(p.x), cy: Y(p.y), r: 5, fill: p.color }));
    g.addEventListener("pointermove", (e) => showTip(e, p.label, p.rows));
    g.addEventListener("pointerleave", hideTip);
    svg.append(g);
  }
  host.append(svg);
}

// ------------------------------------------------------------------ F1 scanner

const SCAN_COLS = [
  ["tournament", "Турнір"], ["participant", "Учасник"], ["matches_left", "n", "num"],
  ["yes_pm_bid", "YES PM", "num"], ["p_title", "p", "num"], ["p_source", "Джерело p"],
  ["m_ratio", "m vs потрібна", "num"], ["roi_if_wins", "ROI якщо виграє", "num"], ["ev", "EV", "num"],
  ["ev_per_day", "EV/день", "num"], ["verdict", "Вердикт"], ["notes", "Примітки"],
];

async function viewScanner(root) {
  const data = await api("scanner");
  const rows = data.rows.map((r) => ({ ...r,
    m_ratio: isNum(r.overvaluation) && isNum(r.required) ? r.overvaluation / r.required : null }));
  const tours = [...new Set(rows.map((r) => r.tournament))].sort();
  const verdicts = [...new Set(rows.map((r) => r.verdict))].sort();
  const body = el("div");
  const filters = el("div", { class: "filters" },
    select("Турнір", [["", "усі"], ...tours.map((t) => [t, t])], state.scannerTournament,
      (v) => { state.scannerTournament = v; draw(); }),
    select("Вердикт", [["", "усі"], ...verdicts.map((v) => [v, v])], state.verdict,
      (v) => { state.verdict = v; draw(); }),
    el("span", { class: "muted" }, `Останній скан: ${when(data.last_scan, true)}`));
  root.append(filters, body);
  function draw() {
    const { key, dir } = state.sort;
    const shown = rows.filter((r) => (!state.scannerTournament || r.tournament === state.scannerTournament)
      && (!state.verdict || r.verdict === state.verdict))
      .sort((a, b) => {
        const x = a[key], y = b[key];
        if (x === null || x === undefined) return 1;
        if (y === null || y === undefined) return -1;
        return (typeof x === "number" ? x - y : String(x).localeCompare(String(y), "uk")) * dir;
      });
    if (!shown.length) { body.replaceChildren(empty("Сигналів немає — запустіть `python -m hedge_scanner scan`.")); return; }
    const head = el("tr", {}, SCAN_COLS.map(([k, t, cls]) => el("th", {
      class: `sortable ${cls || ""}`, "aria-sort": k === key ? (dir > 0 ? "ascending" : "descending") : null,
      onclick: () => { state.sort = { key: k, dir: k === key ? -dir : (cls ? -1 : 1) }; draw(); },
    }, t, k === key ? (dir > 0 ? " ▲" : " ▼") : "")));
    const trs = shown.map((r) => {
      const notes = [...(r.notes || [])];
      if (isNum(r.max_budget)) notes.push(`глибина NO ≤1¢: ${Math.round(r.max_budget).toLocaleString("uk-UA")} шт`);
      if (r.ts !== data.last_scan) notes.push(`скан ${when(r.ts)}`);
      return el("tr", {},
        td(r.tournament),
        td(el("span", {}, el("button", { class: "linkish", title: "Історія цін",
          onclick: () => go("history", r.tournament, r.participant) }, r.participant),
          r.url ? el("a", { href: r.url, target: "_blank", rel: "noopener", title: "ринок" }, " ↗") : null)),
        td(r.matches_left ?? "—", "num"), td(num(r.yes_pm_bid), "num"), td(prob(r.p_title), "num"),
        td(r.p_source || "—"),
        td(isNum(r.overvaluation) ? `${num(r.overvaluation)} / ${num(r.required)}` : `— / ${num(r.required)}`, "num"),
        td(pct(r.roi_if_wins), `num ${signCls(r.roi_if_wins) || ""}`), td(pct(r.ev), `num ${signCls(r.ev) || ""}`),
        td(pct(r.ev_per_day, 3), "num"), td(badge(r.verdict, verdictClass(r.verdict))),
        td(notes.join("; "), "notes"));
    });
    body.replaceChildren(el("div", { class: "tablewrap" }, el("table", {}, el("thead", {}, head), el("tbody", {}, trs))));
  }
  draw();
}

// ------------------------------------------------------------------ F2 history

async function tournamentPicker(root, onchange) {
  const tours = (state.overview || {}).tournaments || [];
  if (!tours.length) { root.append(empty("У базі ще немає турнірів.")); return null; }
  if (!tours.includes(state.tournament)) state.tournament = tours[0];
  const row = el("div", { class: "filters" }, select("Турнір", tours.map((t) => [t, t]), state.tournament,
    (v) => { state.tournament = v; state.participant = ""; render(); }));
  root.append(row);
  return row;
}

const T = (ts) => Date.parse(ts);

async function viewHistory(root) {
  const row = await tournamentPicker(root);
  if (!row) return;
  const parts = await api("participants", { tournament: state.tournament });
  if (!parts.length) { root.append(empty("Немає учасників.")); return; }
  if (!parts.includes(state.participant)) {
    const scan = await api("scanner");
    const best = scan.rows.filter((r) => r.tournament === state.tournament && parts.includes(r.participant))
      .sort((a, b) => (b.ev ?? -9) - (a.ev ?? -9))[0];
    state.participant = best ? best.participant : parts[0];
  }
  row.append(select("Учасник", parts.map((p) => [p, p]), state.participant, (v) => { state.participant = v; render(); }));
  const h = await api("history", { tournament: state.tournament, participant: state.participant });
  const markers = h.verdict_changes.map((s) => ({ x: T(s.ts), cls: verdictClass(s.verdict), label: s.verdict,
    y: isNum(s.overvaluation) ? s.overvaluation : null }));
  const c1 = el("div", { class: "card" }, el("h3", {}, "Ціна YES на Polymarket vs незалежна p (Kalshi без маржі)"),
    el("p", { class: "sub" }, "Лінія PM — bid (саме за ним рахується NO), смуга — bid–ask. p Kalshi — devig по всьому полю " +
      "на момент знімка (двосторонні котирування, спред ≤ 5¢, сума поля 0.90–1.25), як у сканері."));
  const c2 = el("div", { class: "card" }, el("h3", {}, "Переоцінка m = YES / p vs потрібна ∏(1+v)"),
    el("p", { class: "sub" }, "Перевага є лише там, де m вище потрібної. Точки — зміни вердикту сканера."));
  root.append(el("div", { class: "grid2" }, c1, c2));
  lineChart(c1, { yFmt: probTick, series: [
    { name: "PM YES (bid)", short: "PM", color: "var(--s1)", pts: h.pm.map((r) => [T(r.ts), r.bid ?? r.last]),
      band: h.pm.map((r) => [T(r.ts), r.bid, r.ask]) },
    { name: "Kalshi p (devig)", short: "p", color: "var(--s2)", pts: h.kalshi.map((r) => [T(r.ts), r.p]) },
  ] });
  lineChart(c2, { yFmt: (v) => num(v, 2), markers, yInclude: [1], series: [
    { name: "m = YES / p", short: "m", color: "var(--s1)", pts: h.m.map((r) => [T(r.ts), r.m]) },
    { name: "потрібна ∏(1+v)", short: "поріг", color: "var(--ink-2)", kind: "ref",
      pts: h.required.map((r) => [T(r.ts), r.required]) },
  ] });
  // table view: every plotted value reachable without hovering
  const byTs = new Map();
  const at = (ts) => byTs.get(ts) || byTs.set(ts, { ts }).get(ts);
  h.pm.forEach((r) => Object.assign(at(r.ts), { pm_bid: r.bid, pm_ask: r.ask }));
  h.kalshi.forEach((r) => Object.assign(at(r.ts), { k_bid: r.bid, k_ask: r.ask, p: r.p }));
  h.m.forEach((r) => Object.assign(at(r.ts), { m: r.m }));
  const rows = [...byTs.values()].sort((a, b) => T(b.ts) - T(a.ts)).map((r) => el("tr", {},
    td(when(r.ts, true)), td(num(r.pm_bid), "num"), td(num(r.pm_ask), "num"), td(num(r.k_bid), "num"),
    td(num(r.k_ask), "num"), td(prob(r.p), "num"), td(num(r.m), "num")));
  const sigRows = h.signals.slice().reverse().map((s) => el("tr", {}, td(when(s.ts, true)),
    td(badge(s.verdict, verdictClass(s.verdict))), td(num(s.yes_pm_bid), "num"), td(prob(s.p_title), "num"),
    td(s.p_source || "—"), td(num(s.overvaluation), "num"), td(num(s.required), "num"), td(pct(s.roi_if_wins), "num")));
  root.append(el("div", { class: "card" },
    el("h3", {}, `${h.participant} · ${h.tournament}`),
    el("p", { class: "sub" }, `PM: ${h.pm_market ? h.pm_market.market_id : "—"} · Kalshi: ${h.kalshi_market ? h.kalshi_market.market_id : "—"} · знімків: ${byTs.size}`),
    el("details", {}, el("summary", {}, "Таблиця знімків"),
      table([["Час"], ["PM bid", "num"], ["PM ask", "num"], ["Kalshi bid", "num"], ["Kalshi ask", "num"], ["p", "num"], ["m", "num"]], rows)),
    el("details", {}, el("summary", {}, `Сигнали сканера (${h.signals.length})`),
      table([["Час"], ["Вердикт"], ["YES PM", "num"], ["p", "num"], ["Джерело"], ["m", "num"], ["потрібна", "num"], ["ROI", "num"]], sigRows))));
}

// ------------------------------------------------------------------ F3 matches

const RESULT = { yes: ["✅ так", "good"], no: ["❌ ні", "crit"], void: ["↩ анульовано", ""] };

async function viewMatches(root) {
  if (!await tournamentPicker(root)) return;
  const events = await api("matches", { tournament: state.tournament });
  if (!events.length) { root.append(empty("Матчевих ринків Kalshi для цього турніру ще немає (вони з'являються після `snapshot`).")); return; }
  const rows = [];
  for (const ev of events) {
    ev.sides.forEach((s, i) => {
      const q = s.last || {};
      const res = RESULT[s.result];
      rows.push(el("tr", {},
        td(i === 0 ? el("span", {}, el("b", {}, ev.title || ev.event_id), ev.title ? el("br") : null, ev.title ? el("span", { class: "muted" }, ev.event_id) : null) : ""),
        td(i === 0 ? when(ev.starts_at) : ""),
        td(el("span", {}, s.in_field ? el("b", {}, s.side) : s.side, s.opponent ? el("span", { class: "muted" }, ` vs ${s.opponent}`) : null)),
        td(num(q.bid, 2), "num"), td(num(q.ask, 2), "num"), td(when(q.ts), "num"),
        td(sparkline(s.series.map((p) => [T(p.ts), p.mid]))),
        td(res ? badge(res[0], res[1]) : el("span", { class: "muted" }, "—"))));
    });
  }
  root.append(table([["Подія"], ["Старт"], ["Сторона (YES)"], ["bid", "num"], ["ask", "num"], ["котирування", "num"],
    ["mid у часі"], ["Результат"]], rows));
}

// ------------------------------------------------------------------ F4 positions

const STATE_UA = { planned: ["план", ""], no_bought: ["NO куплено", "warn"], rolling: ["перекат", "warn"],
  won: ["виграно", "good"], lost: ["програно", "crit"], closed_early: ["закрито достроково", ""] };
const ACTION_UA = { open: "відкрито", no_buy: "куплено NO", bet: "ставка на матч", result: "результат матчу",
  close: "закрито достроково" };

function eventText(e) {
  const d = e.details || {};
  const bits = [];
  if (d.budget) bits.push(`бюджет ${d.budget} шт`);
  if (d.no_price) bits.push(`NO ${d.no_price} × ${d.no_shares}`);
  if (d.ticker) bits.push(`${d.ticker} @ ${d.price}, ставка ${usd(d.stake)}`);
  if (d.result) bits.push(d.result === "won" ? "виграв" : "програв");
  if (d.final) bits.push("фінал");
  if (isNum(e.round_no)) bits.push(`раунд ${e.round_no}`);
  if (isNum(e.bank)) bits.push(`банк ${usd(e.bank)}`);
  if (isNum(e.pnl)) bits.push(`P&L ${usd(e.pnl)}`);
  return bits.join(" · ");
}

async function viewPositions(root) {
  const ps = await api("positions");
  if (!ps.length) { root.append(empty("Журнал порожній. Позиції вносяться вручну: `python -m hedge_scanner position open …`.")); return; }
  for (const p of ps.slice().sort((a, b) => (b.open - a.open) || (b.id - a.id))) {
    const [st, cls] = STATE_UA[p.state] || [p.state, ""];
    const card = el("div", { class: "card" },
      el("h3", {}, `#${p.id} · ${p.participant} · ${p.tournament} `, badge(st, cls)),
      el("div", { class: "tiles" }, tile("Бюджет B (NO шт)", p.no_shares ?? p.budget ?? "—"),
        tile("Ціна NO", num(p.no_price, 3)), tile("Поточний банк", usd(p.bank)),
        tile("Раунд", p.round_no || "—"), tile("P&L", usd(p.pnl), signCls(p.pnl)),
        tile("Відкрито", when(p.opened_at)), p.closed_at ? tile("Закрито", when(p.closed_at)) : null));
    const bankPts = p.events.filter((e) => isNum(e.bank)).map((e) => [T(e.ts), e.bank]);
    const chart = el("div");
    card.append(el("div", { class: "grid2" },
      el("div", {}, el("p", { class: "sub" }, "Хронологія"), el("ul", { class: "timeline" },
        p.events.map((e) => el("li", {}, el("span", { class: "when" }, when(e.ts, true)),
          el("b", {}, ACTION_UA[e.action] || e.action), " ", el("span", { class: "muted" }, eventText(e)))))),
      bankPts.length > 1 ? el("div", {}, el("p", { class: "sub" }, "Вільний банк після кожної події, $ (ставка, що чекає результату, вже списана)"), chart) : null));
    root.append(card);
    if (bankPts.length > 1) lineChart(chart, { height: 180, yFmt: (v) => `$${Math.round(v)}`,
      series: [{ name: "банк", short: "банк", color: "var(--s1)", step: true, pts: bankPts }] });
  }
}

// ------------------------------------------------------------------ F5 analysis

async function viewAnalysis(root) {
  if (!await tournamentPicker(root)) return;
  const a = await api("analysis", { tournament: state.tournament });
  if (!a.available) { root.append(el("div", { class: "card" }, el("h3", {}, a.message || "Аналіз ще недоступний"),
    el("p", { class: "sub" }, "Додай подію до списку стеження (watch add), збери історію (history collect або run), після завершення — settle. Див. docs/HISTORY.md."))); return; }
  const r = a.tournament;
  if (r) {
    const s = r.summary || {};
    root.append(el("div", { class: "card" },
      el("h3", {}, `${r.tournament} `, badge(r.status === "finished" ? "завершено" : "триває", r.status === "finished" ? "good" : "warn")),
      el("p", { class: "sub" }, `Переможець: ${r.winner || "—"}`),
      el("div", { class: "tiles" }, tile("Сигналів", s.signals ?? "—"), tile("Влучних", s.hit ?? "—"),
        tile("Середнє v", prob(s.mean_v, 2)), tile("PM − Kalshi (сер.)", pct(s.pm_minus_kalshi_mean, 2), signCls(s.pm_minus_kalshi_mean)))));
    const grid = el("div", { class: "grid2" });
    root.append(grid);
    for (const p of r.participants || []) {
      const c = el("div", { class: "card" }, el("h3", {}, `${p.name} `, p.won ? badge("переможець", "good") : null),
        el("p", { class: "sub" }, `Сигнали: ${(p.signals || []).map((x) => `${when(x.ts)} ${x.verdict} (ROI ${pct(x.roi_pred)})`).join("; ") || "—"}`));
      grid.append(c);
      const ser = p.series || { ts: [] };
      const ts = (ser.ts || []).map(T);
      lineChart(c, { height: 180, yFmt: probTick, series: [
        { name: "PM YES", short: "PM", color: "var(--s1)", pts: ts.map((x, i) => [x, (ser.pm_yes || [])[i]]) },
        { name: "Kalshi p", short: "p", color: "var(--s2)", pts: ts.map((x, i) => [x, (ser.kalshi_p || [])[i]]) },
      ] });
      const rr = p.realized_roi_if_entered || [];
      if (rr.length) c.append(el("p", { class: "sub" }, `Реалізований ROI при вході: ${rr.map((x) => `${when(x.ts)} ${pct(x.roi)}`).join("; ")}`));
    }
    if ((r.matches || []).length) root.append(el("div", { class: "card" }, el("h3", {}, "Матчі: фактичні витрати v"),
      table([["Подія"], ["Сторона"], ["Суперник"], ["Старт"], ["ask до старту", "num"], ["p fair", "num"], ["v", "num"], ["Виграв"]],
        r.matches.map((m) => el("tr", {}, td(m.event_id), td(m.side), td(m.opponent || "—"), td(when(m.starts_at)),
          td(num(m.ask_pre, 2), "num"), td(num(m.p_fair_pre, 3), "num"), td(prob(m.v, 2), "num"),
          td(m.won === null || m.won === undefined ? "—" : badge(m.won ? "так" : "ні", m.won ? "good" : "crit")))))));
  }
  const cal = a.calibration;
  if (!cal) return;
  const sources = [...new Set((cal.buckets || []).map((b) => b.source))];
  const colors = ["var(--s1)", "var(--s2)", "var(--s3)"];
  const card = el("div", { class: "card" }, el("h3", {}, "Калібрування p (усі завершені події)"),
    el("p", { class: "sub" }, "Точка на діагоналі — p збігається з частотою. Нижче діагоналі — p завищена."));
  const legend = el("div", { class: "legend" }, sources.slice(0, 3).map((s, i) => el("span", {}, lineKey(colors[i], "dot"), s)));
  if (sources.length > 1) card.append(legend);
  const plot = el("div");
  card.append(el("div", { class: "grid2" }, plot, el("div", {},
    el("div", { class: "tiles" }, Object.entries(cal.brier || {}).map(([k, v]) => tile(`Brier · ${k}`, num(v, 3)))),
    table([["Кошик v (ціна)"], ["n", "num"], ["середнє v", "num"]],
      (cal.v_buckets || []).map((b) => el("tr", {}, td(`${b.lo}–${b.hi}`), td(b.n, "num"), td(prob(b.mean_v, 2), "num")))))));
  root.append(card);
  scatter(plot, { xFmt: (v) => prob(v, 0), yFmt: probTick, xLabel: "середня p у кошику", yLabel: "частота",
    points: (cal.buckets || []).filter((b) => sources.indexOf(b.source) < 3).map((b) => ({ x: b.mean_p, y: b.freq,
      color: colors[sources.indexOf(b.source)], label: `${b.source} · ${b.lo}–${b.hi}`,
      rows: [["", "середня p", prob(b.mean_p)], ["", "частота", prob(b.freq)], ["", "n", String(b.n)]] })) });
  root.append(el("div", { class: "card" }, el("h3", {}, "Параметри калібрування"),
    el("details", { open: "" }, el("summary", {}, "Кошики p"), table([["Джерело"], ["Кошик"], ["n", "num"], ["середня p", "num"], ["частота", "num"]],
      (cal.buckets || []).map((b) => el("tr", {}, td(b.source), td(`${b.lo}–${b.hi}`), td(b.n, "num"), td(prob(b.mean_p), "num"), td(prob(b.freq), "num"))))),
    el("details", {}, el("summary", {}, "params"), table([["Ключ"], ["Значення", "num"]],
      Object.entries(cal.params || {}).map(([k, v]) => el("tr", {}, td(k), td(isNum(v) ? v.toFixed(4) : String(v), "num")))))));
}

// ------------------------------------------------------------------ shell

const VIEWS = { scanner: viewScanner, history: viewHistory, matches: viewMatches, positions: viewPositions,
  analysis: viewAnalysis };

function go(tab, tournament, participant) {
  if (tournament) state.tournament = tournament;
  if (participant) state.participant = participant;
  location.hash = tab;
  if (state.tab === tab) render();
}

async function render() {
  const tab = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : "scanner";
  state.tab = tab;
  for (const b of document.querySelectorAll("#tabs button")) b.setAttribute("aria-selected", b.dataset.tab === tab);
  const view = document.getElementById("view");
  view.classList.add("loading");
  hideTip();
  const root = el("div");
  try {
    if (!state.overview) {
      state.overview = await api("overview");
      document.getElementById("stamps").textContent =
        `Останній скан: ${when(state.overview.last_scan, true)} · останній знімок цін: ${when(state.overview.last_snapshot, true)}` +
        (EMBED ? " · статичний знімок" : "");
    }
    view.replaceChildren(root);   // attach first: charts measure their container width
    await VIEWS[tab](root);
  } catch (e) {
    view.replaceChildren(el("p", { class: "error" }, `Помилка: ${e.message}`));
  }
  view.classList.remove("loading");
}

document.getElementById("tabs").addEventListener("click", (e) => {
  const t = e.target.closest("button[data-tab]");
  if (t) go(t.dataset.tab);
});
window.addEventListener("hashchange", render);
render();
