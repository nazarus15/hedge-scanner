"""Static page site/arb/index.html from data/arb.db (no JS framework, renders on GitHub Pages)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from . import storage

CSS = """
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
"""


def _f(x, fmt="{:,.2f}", dash="—"):
    return dash if x is None else fmt.format(x)


def _cls(x):
    return "good" if (x or 0) > 0 else "bad"


def _ts(s: str) -> str:
    return datetime.fromisoformat(s).strftime("%d.%m %H:%M")


def _hedge_rows(opps: list[dict]) -> str:
    rows = []
    for o in opps:
        c, op = o["contract"], o["option"] or {}
        arrow = "↓" if c["kind"] == "touch_down" else "↑"
        legs = "<br>".join(f"{escape(lg['side'])} {escape(lg['outcome'])} {lg['qty']:,.4g} @ {lg['limit_price']:.4g} "
                           f"<small>{escape(lg['venue'])}</small>" for lg in o["legs"])
        notes = "; ".join(o["notes"])
        unc = (f"<span class=warn>{o['uncovered_days']:.1f} дн / {o['uncovered_prob']:.1%}</span>"
               if o["uncovered_days"] > 0 else "—")
        rows.append(
            f"<tr><td class=l><b>{escape(o['coin'])} {arrow}{c['level']:,.6g}</b><br>"
            f"<a href='{escape(c['url'])}' target=_blank>{escape(c['venue'])}</a> "
            f"<small>{escape(c['family'])} до {_ts(c['window_end'])}</small></td>"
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
            f"<td>{_f(o['recovery_level'], '{:,.6g}')}<br><small>{_f(o['recovery_buffer'], '{:+.2%}')}</small></td>"
            f"<td class=l><details><summary>план</summary>{legs}<br><small>{escape(notes)}</small>"
            f"</details></td></tr>")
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
        rows.append(
            f"<tr><td class=l><b>{escape(o['coin'])} {arrow}{c['level']:,.6g}</b> "
            f"{'<span class=warn>ризиковий напрям</span>' if risky else '<span class=good>безпечний напрям</span>'}"
            f"</td><td class=l>YES <a href='{escape(c['url'])}' target=_blank>{escape(c['venue'])}</a> "
            f"{o['cost_bet'] / o['n_contracts']:.3f} + NO <a href='{escape(oc['url'])}' target=_blank>"
            f"{escape(oc['venue'])}</a> {o['cost_option'] / o['n_contracts']:.3f}</td>"
            f"<td>{o['n_contracts']:,.0f}</td><td>{_f(o['capital'], '${:,.0f}')}</td>"
            f"<td class={_cls(o['min_profit'])}>{_f(o['min_profit'], '${:,.2f}')}</td>"
            f"<td class={_cls(o['apr'])}>{_f(o['apr'], '{:.0%}')}</td><td>{o['days']:.1f}</td>"
            f"<td class=l><small>{escape('; '.join(o['notes']))}</small></td></tr>")
    head = ("<tr><th class=l>Рівень</th><th class=l>Ноги</th><th>К-сть</th><th>Капітал</th><th>Прибуток</th>"
            "<th>APR</th><th>Дн.</th><th class=l>Примітки</th></tr>")
    return f"<div class=box><table>{head}{''.join(rows)}</table></div>" if rows else "<p class=muted>Немає.</p>"


def _paper_rows(db) -> str:
    rows = []
    for r in storage.all_positions(db, 100):
        p = json.loads(r["plan"])
        val = r["pnl"] if r["status"] != "open" else r["mtm"]
        inst = (p.get("option") or p.get("other") or {}).get("instrument") or (p.get("other") or {}).get("title", "")
        rows.append(
            f"<tr><td>#{r['id']}</td><td class=l>{escape(p['coin'])} {escape(p['contract']['title'])}<br>"
            f"<small>{escape(inst)}</small></td><td>{_ts(r['opened'])}</td><td>{escape(r['status'])}</td>"
            f"<td>{_f(p['capital'], '${:,.0f}')}</td>"
            f"<td>{_f(min(p['profit_not_touched'], p['profit_touched']), '${:,.2f}')}</td>"
            f"<td class={_cls(val)}>{_f(val, '${:,.2f}')}</td></tr>")
    head = ("<tr><th>#</th><th class=l>Позиція</th><th>Відкрито</th><th>Статус</th><th>Капітал</th>"
            "<th>План мін.</th><th>P&L / MTM</th></tr>")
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
        health = json.loads(run["health"] or "{}")
        stats = json.loads(run["stats"] or "{}")
        spots = json.loads(run["spots"] or "{}")
        pills = "".join(
            f"<span class=pill>{'✅' if h['ok'] else '⛔'} {escape(v)} {h['n']}"
            f"{'' if h['ok'] else ' <small>' + escape(h['error'][:60]) + '</small>'}</span>"
            for v, h in health.items())
        spot_s = " · ".join(f"{escape(k)} {v:,.6g}" for k, v in spots.items())
        hist = "".join(
            f"<tr><td>{_ts(h['ts'])}</td><td>{h['n'] or 0}</td><td>{_f(h['best'], '{:.0%}')}</td>"
            f"<td>{json.loads(h['stats'] or '{}').get('contracts', '')}</td></tr>"
            for h in storage.history(db, 3))
        body = f"""
<p class=muted>Останнє сканування: {_ts(run['ts'])} UTC · контрактів {stats.get('contracts', 0)} ·
опціонів {stats.get('options', 0)} · пар перевірено {stats.get('pairs_checked', 0)}, оцінено
{stats.get('pairs_priced', 0)}</p><div>{pills}</div><p class=muted>{spot_s}</p>
<h2>🛡 Зворотний хедж: NO на торкання + опціон ({len(hedges)})</h2>{_hedge_rows(hedges)}
<h2>🔀 Крос-майданчик Polymarket ↔ Kalshi ({len(cross)})</h2>{_cross_rows(cross)}
<h2>📄 Paper-позиції (симуляція, без реальних ордерів)</h2>{_paper_rows(db)}
<h2>Близькі до порогу (не пройшли фільтри)</h2>{_hedge_rows(near[:15])}
<h2>Історія сканувань (3 дні)</h2><div class=box><table><tr><th>Час</th><th>Знайдено</th>
<th>Кращий APR</th><th>Контрактів</th></tr>{hist}</table></div>"""
    now = datetime.now(UTC).strftime("%d.%m.%Y %H:%M")
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Crypto arb scanner</title>
<style>{CSS}</style></head><body>
<h1>Предікт ↔ опціони: сканер арбітражу</h1>
<p class=muted>NO на «ціна торкнеться H» + пут (K&gt;H) / кол (K&lt;H): гілка A — не торкнулось, B — торкнулось
і опціон продано. Мін. = гірша гілка мінус очікувана втрата у вікні без покриття. H* — рівень, до якого ще можна
продати опціон без збитку. <a href="../">← турнірний сканер</a></p>
{body}
<p class=muted>Згенеровано {now} UTC. Скринінг, не торговий сигнал. Рішення і виконання — вручну.</p>
</body></html>"""


def export(db, out: str | Path) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(db), encoding="utf-8")
    return out
