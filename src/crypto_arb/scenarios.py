"""How a deal can close: every settlement scenario of its strategy with the P&L in USD.

Works on an opportunity dict (Opportunity.to_dict, a stored run) and on a trade plan (execution.plan_of), so
the channel post, the deals page and the trade window show the same numbers. The values are the engine's own
branches (pricing.branches, cross.price_cross, r2.price) re-read from the record, nothing new is estimated:
  reverse_hedge  A not touched = n - capital; B touched, option sold = q*exit - sell fee - capital;
                 sold late at H* (recovery_level) = 0 by definition of H*; touched after the option expired:
                 the NO is lost and nothing covers it = -capital.
  cross_venue    either leg pays $1 a contract: n - capital; with different price sources a touch seen by one
                 source only pays both legs (safe direction: 2n - capital) or neither (-capital).
  ladder         A (easier) and B on one venue: neither or both touched -> one leg pays (n - capital); only
                 A touched -> both pay (2n - capital).
  futures_hedge  YES + perp toward the barrier (futhedge.py), NOT an arbitrage: touched -> B ~ 0; the price
                 runs away to RR 1.0 -> the perp has paid for the bet, the bet is sold (>= 0, up to n - cost);
                 nothing moves -> A = -(bet cost + fees).
  digital_spread NO + call spread (YES + put spread): beyond X the spread pays q*w >= n; on the bet's side of
                 the strikes the bet pays n; between X and the short strike both pay (n + q*w - capital).
"""

from __future__ import annotations

from datetime import datetime
from html import escape

from .models import TOUCH_DOWN


def _date(x) -> str:
    if not x:
        return "?"
    d = x if isinstance(x, datetime) else datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return f"{d:%d.%m}"


def _lvl(x: float) -> str:
    return f"{x:,.6g}"


def _row(icon: str, name: str, pnl: float, note: str = "", hi: float | None = None) -> dict:
    return {"icon": icon, "name": name, "pnl": round(pnl, 2), "hi": None if hi is None else round(hi, 2),
            "note": note}


def _when(t: datetime) -> str:
    """dd.mm HH:MM UTC: the deadlines of a pair can differ by an hour on the same date."""
    return f"{t:%d.%m %H:%M} UTC"


def of(d: dict) -> list[dict]:
    """[{icon, name, pnl, hi (upper bound or None), note}] — the expected cases first, the bad ones last."""
    c = d["contract"]
    st = d["strategy"]
    n = float(d.get("n", d.get("n_contracts")) or 0.0)
    q = float(d.get("q", d.get("option_qty")) or 0.0)
    cap = float(d.get("capital") or 0.0)
    a, b = float(d["profit_not_touched"]), float(d["profit_touched"])
    up = c.get("kind") != TOUCH_DOWN
    arrow = "↑" if up else "↓"
    lvl, end = _lvl(c["level"]), _date(c.get("window_end"))
    if st == "reverse_hedge":
        opt = d.get("option") or {}
        out = [_row("✅", f"Не торкнулось {arrow}{lvl} до {end}", a,
                    "NO платить $1, опціон згорає (якщо він у грошах на експірації — більше)"),
               _row("✅", f"Торкнулось {arrow}{lvl}, опціон продано одразу", b,
                    f"NO програно, {opt.get('instrument', 'опціон')} продано на торканні")]
        rec = d.get("recovery_level")
        if rec:
            sign = "вище" if not up else "нижче"
            out.append(_row("⚠️", f"Торкнулось, але продав запізно — ціна відійшла до H* {_lvl(rec)}", 0.0,
                            f"при ціні ще {sign} за H* — збиток, до −${cap:,.2f}"))
        unc = float(d.get("uncovered_days") or 0.0)
        if unc > 0:
            pr = d.get("uncovered_prob")
            chance = f" (шанс {pr:.1%})" if pr else ""
            out.append(_row("❌", f"Торкнулось після експірації опціону {_date(opt.get('expiry'))}{chance}",
                            -cap, f"останні {unc:.1f} дн ставка без покриття"))
        return out
    if st == "futures_hedge":
        rr = d.get("recovery_level")
        perp = next((lg for lg in d.get("legs") or [] if lg.get("outcome") == "perp"), {})
        side = "лонг" if perp.get("side") == "buy" else "шорт"
        cost = -a
        out = [_row("✅", f"Торкнулось {arrow}{lvl} до {end}", b,
                    f"YES платить ${n:,.2f}, {side} ф'ючерса закривається зі збитком — разом ≈ 0")]
        if rr:
            out.append(_row("💰", f"Ціна пішла від рівня до {_lvl(rr)} (RR 1.0)", 0.0,
                            "ф'ючерс окупив ставку: його закрито, ставку продано за bid — плюс її залишок",
                            hi=n - cost))
        out.append(_row("❌", f"Ціна стоїть, дедлайн {end} без торкання", a,
                        f"ставка згоряє: −${cost:,.2f}, ф'ючерс ≈ 0; плюс фандинг за час угоди"))
        return out
    if st == "mirror_hedge":
        opt = d.get("option") or {}
        inst = opt.get("instrument", "опціон")
        out = [_row("✅", f"Не торкнулось {arrow}{lvl} до {end}", a,
                    f"YES програє, проданий {inst} згорає — премія лишається"),
               _row("⚠️", f"Торкнулось {arrow}{lvl}, опціон викуплено одразу", b,
                    "найгірша модель: торкання зараз, IV ×1.25; пізніше торкання — більше", hi=a + n),
               _row("💰", f"Торкнулось після експірації опціону {_date(opt.get('expiry'))}", a + n,
                    "YES платить, опціон уже згорів")]
        out.append(_row("❌", "Торкнулось, а викуп запізнився або IV стрибнула вище", b,
                        "кожен $ ціни за страйком — збиток на кількість монет; без викупу — без межі"))
        return out
    if st in ("cross_venue", "ladder"):
        oc = d.get("other") or d.get("other_contract") or {}
        ov = oc.get("venue", "")
        if st == "ladder":
            ol = _lvl(oc.get("level", 0.0))
            return [_row("✅", f"Не торкнулось {arrow}{lvl}", a, f"платить NO {arrow}{ol}"),
                    _row("✅", f"Торкнулось {arrow}{ol}", a, f"платить YES {arrow}{lvl}"),
                    _row("💰", f"Торкнулось {arrow}{lvl}, але не {arrow}{ol}", n - cap + n,
                         "платять обидві ноги")]
        out = [_row("✅", f"Торкнулось {arrow}{lvl} до {end}", a, f"платить YES на {c['venue'].title()}"),
               _row("✅", "Не торкнулось", a, f"платить NO на {ov.title()}")]
        if c.get("source") and oc.get("source") and c["source"] != oc["source"]:
            if c["venue"] == "polymarket":
                out.append(_row("💰", "Шпилька лише на Binance", n - cap + n,
                                "PM рахує торкання, Kalshi — ні: платять обидві ноги"))
            else:
                out.append(_row("❌", "Шпилька лише на Binance", -cap,
                                "NO на Polymarket програє, YES на Kalshi теж: не платить жодна"))
        ye, ne = c.get("window_end"), oc.get("window_end")
        if ye and ne:
            ye, ne = (x if isinstance(x, datetime) else datetime.fromisoformat(str(x)) for x in (ye, ne))
        if ye and ne and abs((ye - ne).total_seconds()) > 60:    # an hour's gap counts too (same date)
            if ye < ne:
                out.append(_row("❌", f"Торкнулось між {_when(ye)} і {_when(ne)}", -cap,
                                "дедлайни різні: YES уже закрився без торкання, а NO програє"))
            else:
                out.append(_row("💰", f"Торкнулось між {_when(ne)} і {_when(ye)}", n - cap + n,
                                "дедлайни різні: NO вже виплатив, а YES ще платить"))
        return out
    if st == "digital_spread":
        lo, sh = d.get("option") or {}, d.get("short") or d.get("short_option") or {}
        w = abs(float(sh.get("strike", 0.0)) - float(lo.get("strike", 0.0)))
        pays = q * w
        when = end if "window_end" in c else "?"
        if lo.get("opt_type") == "call":          # NO(X) + call spread K1 < K2 < X
            k1, k2 = _lvl(min(lo["strike"], sh["strike"])), _lvl(max(lo["strike"], sh["strike"]))
            return [_row("✅", f"Нижче {k1} на {when}", a, "NO платить $1, спред згорає"),
                    _row("✅", f"Вище {lvl}", pays - cap, f"NO програно, спред платить ${pays:,.2f}"),
                    _row("💰", f"Між {k2} і {lvl}", a, "платять і NO, і спред", hi=n + pays - cap)]
        k1, k2 = _lvl(min(lo.get("strike", 0), sh.get("strike", 0))), _lvl(max(lo.get("strike", 0),
                                                                             sh.get("strike", 0)))
        return [_row("✅", f"Вище {k2} на {when}", a, "YES платить $1, спред згорає"),
                _row("✅", f"Нижче {lvl}", pays - cap, f"YES програно, спред платить ${pays:,.2f}"),
                _row("💰", f"Між {lvl} і {k1}", a, "платять і YES, і спред", hi=n + pays - cap)]
    return [_row("✅", "Розрахунок", min(a, b))]


def _money(x: float) -> str:
    if abs(x) < 0.005:
        return "$0.00"
    return f"{'+' if x > 0 else '−'}${abs(x):,.2f}"


def amount(s: dict) -> str:
    return _money(s["pnl"]) + (f" … {_money(s['hi'])}" if s.get("hi") is not None else "")


def text(d: dict) -> list[str]:
    """Telegram lines (HTML): '✅ Не торкнулось ↓55,000 до 01.01 → <b>+$7.27</b>'."""
    try:
        return [f"{s['icon']} {escape(s['name'])} → <b>{amount(s)}</b>" for s in of(d)]
    except (KeyError, TypeError, ValueError):
        return []


def html(d: dict) -> str:
    """A small table for the page."""
    try:
        rows = of(d)
    except (KeyError, TypeError, ValueError):
        return ""
    body = "".join(
        f"<tr><td>{s['icon']}</td><td>{escape(s['name'])}<div class=muted>{escape(s['note'])}</div></td>"
        f"<td class='num {'pos' if s['pnl'] > 0 else 'neg' if s['pnl'] < 0 else ''}'>{amount(s)}</td></tr>"
        for s in rows)
    return f"<div class=scen><b>Сценарії закриття</b><table>{body}</table></div>"
