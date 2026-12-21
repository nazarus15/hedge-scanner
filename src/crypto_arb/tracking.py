"""Positions the owner entered: statistics and the plan changes the owner can make (pure functions).

A position is a paper_positions row (source 'manual') plus its marks (one per scan). Shared by the page
(data for the trade window), the actions the page writes and the bot's replies.
"""

from __future__ import annotations

import json
from datetime import datetime

LIVE = ("open", "pending")
STATUS = {
    "open": "відкрита",
    "pending": "очікує лімітів",
    "closed_manual": "закрита вручну",
    "closed": "розрахована",
    "touched": "торкнулось",
    "not_touched": "не торкнулось",
    "cancelled": "скасована",
    "unfilled": "угода не склалась",
    "early": "закрито достроково",
    "invalid": "недійсна (помилка даних)",
}


# monitor events are stored in English (logs); the owner reads them in Ukrainian
EVENTS = [
    ("touched: option sold at ", "торкнулось — опціон продати (оцінка за bid "),
    ("touched: no bid: option valued at intrinsic ",
     "торкнулось — bid не було, опціон оцінено за внутрішньою вартістю "),
    ("touched with one leg filled", "торкнулось, коли виконалась лише одна нога"),
    ("resolved NO", "розрахунок: не торкнулось, NO = $1"),
    ("resolved", "розрахунок"),
    ("uncovered", "опціон сплив, ставка ще відкрита — вікно без покриття"),
    ("near", "ціна за 2 % від рівня — готуйся продати опціон"),
    ("settled (estimate at spot ", "розрахунок (оцінка за спотом "),
    ("limits filled", "обидва ліміти виконані"),
    ("monitor error: ", "помилка оцінки: "),
]


def event_ua(e: str) -> str:
    for en, ua in EVENTS:
        if e.startswith(en):
            rest = e[len(en) :]
            return ua + rest + (")" if ua.endswith("(оцінка за bid ") else "")
    return e


def limits(p: dict) -> dict:
    """Entry prices of the two legs: the maker limits, or (older taker plans) the legs' own prices."""
    if p.get("limits"):
        return p["limits"]
    lg = p.get("legs") or []
    return {"bet": lg[0]["limit_price"] if lg else None, "opt": lg[1]["limit_price"] if len(lg) > 1 else None}


def plan_min(p: dict) -> float:
    return p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"]))


def realized(p: dict) -> float:
    """P&L already taken by partial closes (kept in the plan)."""
    return p.get("realized", 0.0)


def total(row) -> float | None:
    """Result of the whole position: the part closed earlier + the rest (live estimate or final P&L)."""
    p = json.loads(row["plan"])
    rest = row["mtm"] if row["status"] in LIVE else row["pnl"]
    return None if rest is None and not realized(p) else (rest or 0.0) + realized(p)


def leg_names(p: dict) -> tuple[str, str]:
    """Human names of the two tracked legs (the second one of a spread is long minus short)."""
    if p["strategy"] == "digital_spread":
        return f"{p['legs'][0].get('outcome', 'YES')} Kalshi", "спред опціонів"
    if "other" in p:
        return "YES", "NO (інший ринок)"
    if p["strategy"] == "futures_hedge":
        f = p.get("perp") or {}
        return "YES", f"{'лонг' if f.get('side') == 'long' else 'шорт'} {f.get('inst', 'ф`ючерс')}"
    if p["strategy"] == "mirror_hedge":
        return "YES", "продано " + (p.get("option") or {}).get("instrument", "опціон")
    return "NO", (p.get("option") or {}).get("instrument", "опціон")


def second_qty(p: dict) -> float:
    return p["q"] if "other" not in p else p["n"]


def branches(p: dict) -> list[tuple[str, float]]:
    """What the position pays at the end in each outcome (the part closed earlier included)."""
    got = realized(p)
    if p["strategy"] == "futures_hedge":
        return [
            ("нічого не рухається: ставка згорає (найгірше)", p["profit_not_touched"] + got),
            ("торкнеться: ставка платить, ф'ючерс у мінусі (≈ 0)", p["profit_touched"] + got),
            ("ціна йде від рівня: RR 1.0 — ф'ючерс окупив ставку, ставку продано", got),
        ]
    if p["strategy"] == "mirror_hedge":
        return [
            ("не торкнеться: опціон згорає, премія лишається", p["profit_not_touched"] + got),
            ("торкнеться: YES виграв, опціон викуплено (найгірша модель)", p["profit_touched"] + got),
        ]
    if p["strategy"] == "reverse_hedge":
        return [
            ("не торкнеться до дедлайну", p["profit_not_touched"] + got),
            ("торкнеться, опціон продано за планом", p["profit_touched"] + got),
        ]
    return [("за будь-якого результату", plan_min(p) + got)]


def stats(row, marks: list, now: datetime) -> dict:
    """Everything the trade window shows about one position."""
    p = json.loads(row["plan"])
    cap = p["capital"]
    live = row["status"] in LIVE
    value = total(row)
    got = realized(p)
    cap_in = cap + p.get("closed_capital", 0.0)  # everything put in, the closed part included
    series = [m for m in marks if m["mtm"] is not None]
    vals = [m["mtm"] + got for m in series]
    spots = [m["spot"] for m in marks if m["spot"]]
    spot = spots[-1] if spots else None
    lvl = p["contract"]["level"]
    down = p["contract"]["kind"] == "touch_down"
    dist = ((spot - lvl) / lvl if down else (lvl - spot) / lvl) if spot else None
    opened = datetime.fromisoformat(row["opened"])
    end = datetime.fromisoformat(p["contract"]["window_end"])
    closed = datetime.fromisoformat(row["closed"]) if row["closed"] else None
    held = ((closed or now) - opened).total_seconds() / 86400.0
    term = max((end - opened).total_seconds() / 86400.0, 1e-9)
    pm = plan_min(p) + got
    last = marks[-1] if marks else None
    bet_name, opt_name = leg_names(p)
    lim = limits(p)
    legs = [
        {"name": bet_name, "entry": lim["bet"], "now": last["bet"] if last else None, "qty": p["n"]},
        {
            "name": opt_name,
            "entry": lim["opt"],
            "now": last["opt"] if last else None,
            "qty": second_qty(p),
        },
    ]
    if p["strategy"] == "futures_hedge":        # the perp: entry price; a short gains when the price falls
        f = p.get("perp") or {}
        legs[1]["entry"] = f.get("entry")
        legs[1]["sign"] = 1.0 if f.get("side") == "long" else -1.0
    for lg in legs:
        sign = lg.pop("sign", 1.0)
        ok = lg["now"] is not None and lg["entry"] is not None and lg["qty"] is not None
        lg["change"] = (lg["now"] - lg["entry"]) * lg["qty"] * sign if ok else None
    return {
        "plan": p,
        "id": row["id"],
        "cid": row["cid"] if "cid" in row.keys() else None,
        "status": row["status"],
        "status_ua": STATUS.get(row["status"], row["status"]),
        "live": live,
        "opened": row["opened"],
        "closed": row["closed"],
        "capital": cap,
        "capital_in": cap_in,
        "realized": got,
        "value": value,
        "value_pct": value / cap_in if value is not None and cap_in else None,
        "apr_now": value / cap_in * 365.0 / held if value is not None and cap_in and held >= 3 else None,
        "plan_min": pm,
        "plan_pct": pm / cap_in if cap_in else 0.0,
        "plan_apr": plan_min(p) / cap * 365.0 / term if cap else 0.0,
        "of_plan": value / pm if value is not None and pm > 0 else None,
        "best": max(vals) if vals else None,
        "worst": min(vals) if vals else None,
        "path": [[m["ts"], round(v, 4)] for m, v in zip(series, vals, strict=True)],
        "spot_path": [[m["ts"], m["spot"]] for m in marks if m["spot"]],
        "spot": spot,
        "level": lvl,
        "dist": dist,
        "down": down,
        "recovery": p.get("recovery_level"),
        "held_days": held,
        "left_days": (end - now).total_seconds() / 86400.0 if live else 0.0,
        "elapsed": min(max(held / term, 0.0), 1.0),
        "branches": branches(p),
        "legs": legs,
        "events": [dict(e, event=event_ua(e["event"])) for e in json.loads(row["events"] or "[]")],
        "marks": len(marks),
    }


def summary(rows) -> dict:
    """All the owner's positions together."""
    live = [r for r in rows if r["status"] in LIVE]
    done = [r for r in rows if r["status"] not in LIVE and r["status"] != "cancelled"]
    return {
        "open": len(live),
        "capital": sum(json.loads(r["plan"])["capital"] for r in live),
        "now": sum(total(r) or 0.0 for r in live),
        "plan": sum(plan_min(json.loads(r["plan"])) + realized(json.loads(r["plan"])) for r in live),
        "closed": len(done),
        "realized": sum(total(r) or 0.0 for r in done),
        "wins": sum(1 for r in done if (total(r) or 0.0) > 0),
    }


def reprice(p: dict, bet: float | None, opt: float | None) -> tuple[dict, float]:
    """The prices the owner really paid per unit of each leg: the payoffs stay, the cost moves.
    Returns (new plan, extra cost in $; positive = paid more than the scan's prices)."""
    q = dict(p, limits=dict(p["limits"]), legs=[dict(lg) for lg in p["legs"]])
    qty = {"bet": p["n"], "opt": second_qty(p)}
    delta = 0.0
    for i, (leg, px) in enumerate((("bet", bet), ("opt", opt))):
        if px is None:
            continue
        d = (px - p["limits"][leg]) * qty[leg]
        delta += d
        q["limits"][leg] = px
        if i < len(q["legs"]):
            q["legs"][i]["est_cost_usd"] = q["legs"][i]["est_cost_usd"] + d
    q["capital"] = p["capital"] + delta
    q["profit_not_touched"] = p["profit_not_touched"] - delta
    q["profit_touched"] = p["profit_touched"] - delta
    q["min_profit"] = plan_min(p) - delta
    return q, delta


def spark(vals: list[float], w: int = 260, h: int = 56) -> str:
    """Inline SVG of the value path with a zero line (green above, red below)."""
    if len(vals) < 2:
        return ""
    lo, hi = min([*vals, 0.0]), max([*vals, 0.0])
    span = (hi - lo) or 1.0

    def y(v: float) -> float:
        return h - 4 - (v - lo) / span * (h - 8)

    step = w / (len(vals) - 1)
    pts = " ".join(f"{i * step:.1f},{y(v):.1f}" for i, v in enumerate(vals))
    color = "var(--good)" if vals[-1] >= 0 else "var(--bad)"
    return (
        f"<svg class=spark viewBox='0 0 {w} {h}' width={w} height={h} preserveAspectRatio=none>"
        f"<line x1=0 x2={w} y1={y(0):.1f} y2={y(0):.1f} stroke='var(--line)' stroke-dasharray='3 3'/>"
        f"<polyline points='{pts}' fill=none stroke='{color}' stroke-width=2/></svg>"
    )
