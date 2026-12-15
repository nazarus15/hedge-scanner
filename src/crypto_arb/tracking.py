"""Statistics of one position the owner entered: plan vs now, the price path, each leg, the level.

Pure functions over a paper_positions row and its marks (one per scan), shared by the bot and the page.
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
}


def plan_min(p: dict) -> float:
    return p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"]))


def leg_names(p: dict) -> tuple[str, str]:
    """Human names of the two tracked legs (the second one of a spread is long minus short)."""
    if p["strategy"] == "digital_spread":
        return f"{p['legs'][0].get('outcome', 'YES')} Kalshi", "спред опціонів"
    if "other" in p:
        return "YES", "NO (інший ринок)"
    return "NO", (p.get("option") or {}).get("instrument", "опціон")


def stats(row, marks: list, now: datetime) -> dict:
    """Everything the bot's /stats and the page's detail show about one position."""
    p = json.loads(row["plan"])
    cap = p["capital"]
    live = row["status"] in LIVE
    value = row["mtm"] if live else row["pnl"]
    vals = [m["mtm"] for m in marks if m["mtm"] is not None]
    spots = [m["spot"] for m in marks if m["spot"]]
    spot = spots[-1] if spots else None
    lvl = p["contract"]["level"]
    down = p["contract"]["kind"] == "touch_down"
    dist = None
    if spot:
        dist = (spot - lvl) / lvl if down else (lvl - spot) / lvl
    opened = datetime.fromisoformat(row["opened"])
    end = datetime.fromisoformat(p["contract"]["window_end"])
    closed = datetime.fromisoformat(row["closed"]) if row["closed"] else None
    held = ((closed or now) - opened).total_seconds() / 86400.0
    term = max((end - opened).total_seconds() / 86400.0, 1e-9)
    pm = plan_min(p)
    last = marks[-1] if marks else None
    bet_name, opt_name = leg_names(p)
    legs = [
        {"name": bet_name, "entry": p["limits"]["bet"], "now": last["bet"] if last else None, "qty": p["n"]},
        {
            "name": opt_name,
            "entry": p["limits"]["opt"],
            "now": last["opt"] if last else None,
            "qty": p["q"] if "other" not in p else p["n"],
        },
    ]
    for lg in legs:
        lg["change"] = (lg["now"] - lg["entry"]) * lg["qty"] if lg["now"] is not None else None
    return {
        "plan": p,
        "id": row["id"],
        "status": row["status"],
        "status_ua": STATUS.get(row["status"], row["status"]),
        "live": live,
        "capital": cap,
        "value": value,
        "value_pct": value / cap if value is not None and cap else None,
        "plan_min": pm,
        "plan_pct": pm / cap if cap else 0.0,
        "of_plan": value / pm if value is not None and pm > 0 else None,
        "best": max(vals) if vals else None,
        "worst": min(vals) if vals else None,
        "path": vals,
        "spot": spot,
        "level": lvl,
        "dist": dist,
        "down": down,
        "recovery": p.get("recovery_level"),
        "held_days": held,
        "left_days": (end - now).total_seconds() / 86400.0 if live else 0.0,
        "elapsed": min(max(held / term, 0.0), 1.0),
        "legs": legs,
        "events": json.loads(row["events"] or "[]"),
        "marks": len(marks),
    }


def summary(rows, now: datetime) -> dict:
    """All the owner's positions together."""
    live = [r for r in rows if r["status"] in LIVE]
    done = [r for r in rows if r["status"] not in LIVE and r["status"] != "cancelled"]
    cap = sum(json.loads(r["plan"])["capital"] for r in live)
    return {
        "open": len(live),
        "capital": cap,
        "now": sum(r["mtm"] or 0.0 for r in live),
        "plan": sum(plan_min(json.loads(r["plan"])) for r in live),
        "closed": len(done),
        "realized": sum(r["pnl"] or 0.0 for r in done),
        "wins": sum(1 for r in done if (r["pnl"] or 0.0) > 0),
    }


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
