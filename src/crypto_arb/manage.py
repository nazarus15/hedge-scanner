"""What the owner does with a position from the trade page: enter (any part of the signal), change the
amount, set the real entry prices, close a part, close it all, add a note.

The page writes these as actions into actions.json on the repo's `owner` branch; each scan applies the new
ones (apply). Every action has the page's own id, so it is applied once. Tracking only: nothing trades.
"""

from __future__ import annotations

import json
import math
from datetime import datetime

from . import simcfg, storage, tracking
from .execution import PaperExecutor, scale_plan


class Refused(ValueError):
    """The action cannot be applied (unknown deal or position, already closed, bad numbers)."""


def _usd(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _live(db, ref) -> dict:
    row = position(db, ref)
    if row["status"] not in tracking.LIVE:
        raise Refused(f"позиція #{row['id']} уже закрита")
    return row


def position(db, ref):
    """A position of the owner by the page's id (cid) or the number (#id)."""
    row = storage.by_cid(db, str(ref)) if not str(ref).isdigit() else storage.get_position(db, int(ref))
    if row is None or row["source"] != "manual":
        raise Refused(f"немає позиції {ref}")
    return row


def enter(
    db,
    anchor: str,
    now: datetime,
    amount: float | None = None,
    bet: float | None = None,  # noqa: PLR0913
    opt: float | None = None,
    cid: str | None = None,
    chat: str | None = None,
) -> tuple[int, str]:
    """Open a tracked position from the deal as the page showed it, for `amount` $ (any share of it)."""
    if cid and storage.by_cid(db, cid):
        return storage.by_cid(db, cid)["id"], "уже відкрита"
    deal = storage.get_deal(db, anchor)
    if deal is None:
        raise Refused(f"угоди {anchor} не було на сайті останні 48 год")
    if amount is not None and amount <= 0:
        raise Refused("сума має бути більшою за нуль")
    plan = json.loads(deal["plan"])
    full = plan["capital"]
    pid = PaperExecutor(db).open_manual(plan, deal["key"], now, chat, amount, cid)
    # share of the signal, before the owner's own prices change the cost
    share = json.loads(storage.get_position(db, pid)["plan"])["scale"] / plan.get("scale", 1.0)
    if bet is not None or opt is not None:
        p, _ = tracking.reprice(json.loads(storage.get_position(db, pid)["plan"]), bet, opt)
        storage.update_plan(db, pid, p)
    p = json.loads(storage.get_position(db, pid)["plan"])
    p["signal_capital"] = full
    storage.update_plan(db, pid, p)
    storage.update_position(db, pid, now=now, event=f"зайшов на ${p['capital']:,.2f} ({share:.0%} сигналу)")
    return (
        pid,
        f"відкрито #{pid}: ${p['capital']:,.2f} ({share:.0%} сигналу), план {_usd(tracking.plan_min(p))}",
    )


def amount(db, ref, capital: float, now: datetime) -> str:
    """The amount really put in: the plan is re-scaled (both ways)."""
    row = _live(db, ref)
    if capital <= 0:
        raise Refused("сума має бути більшою за нуль")
    p = json.loads(row["plan"])
    new = scale_plan(p, capital, up=True) | {"filled": p["filled"]}
    k = new["scale"] / p.get("scale", 1.0)
    storage.rescale_position(db, row["id"], new, now, f"сума ${p['capital']:,.2f} → ${new['capital']:,.2f}")
    if row["mtm"] is not None:
        storage.update_position(db, row["id"], mtm=row["mtm"] * k, now=now)
    return f"#{row['id']}: капітал ${new['capital']:,.2f}, план {_usd(tracking.plan_min(new))}"


def prices(db, ref, bet: float | None, opt: float | None, now: datetime) -> str:
    """Entry prices really paid per unit of each leg."""
    row = _live(db, ref)
    if bet is None and opt is None:
        raise Refused("не вказано жодної ціни")
    p, delta = tracking.reprice(json.loads(row["plan"]), bet, opt)
    storage.update_plan(db, row["id"], p)
    storage.update_position(
        db,
        row["id"],
        mtm=(row["mtm"] - delta) if row["mtm"] is not None else None,
        now=now,
        event=f"ціни входу: ставка {p['limits']['bet']:.4g}, друга нога {p['limits']['opt']:.4g} "
        f"({-delta:+.2f} до плану скану)",
    )
    return f"#{row['id']}: ціни входу оновлено, план {_usd(tracking.plan_min(p))}"


def close(db, ref, now: datetime, pnl: float | None = None) -> str:
    """Close what is left: at the current estimate, or at the P&L really got for it."""
    row = _live(db, ref)
    real = pnl is not None
    rest = pnl if real else (row["mtm"] or 0.0)
    got = tracking.realized(json.loads(row["plan"]))
    storage.update_position(
        db,
        row["id"],
        status="closed_manual",
        pnl=rest,
        now=now,
        event=f"закрито, P&L {rest:+.2f} ({'фактичний' if real else 'за оцінкою'})",
    )
    return f"#{row['id']} закрито: {_usd(rest + got)} ({'фактично' if real else 'за оцінкою'})"


def reduce(db, ref, pct: float, now: datetime, pnl: float | None = None) -> str:
    """Close pct % of what is left: at the estimate, or at the P&L really got for that part."""
    row = _live(db, ref)
    if not 0 < pct <= 100:
        raise Refused("частка має бути від 1 до 100 %")
    if pct >= 100:
        return close(db, ref, now, pnl)
    f = pct / 100.0
    p = json.loads(row["plan"])
    part = pnl if pnl is not None else (row["mtm"] or 0.0) * f
    new = scale_plan(p, p["capital"] * (1 - f)) | {"filled": p["filled"]}
    new["realized"] = tracking.realized(p) + part
    new["closed_capital"] = p.get("closed_capital", 0.0) + p["capital"] * f
    storage.rescale_position(
        db,
        row["id"],
        new,
        now,
        f"закрито {pct:g}%, P&L {part:+.2f} ({'фактичний' if pnl is not None else 'за оцінкою'})",
    )
    if row["mtm"] is not None:
        storage.update_position(db, row["id"], mtm=row["mtm"] * (1 - f), now=now)
    return f"#{row['id']}: закрито {pct:g}% за {_usd(part)}, лишилось ${new['capital']:,.2f}"


def note(db, ref, text: str, now: datetime) -> str:
    row = position(db, ref)
    storage.update_position(db, row["id"], event="📝 " + text.strip()[:300], now=now)
    return f"#{row['id']}: нотатку додано"


def _f(x) -> float | None:
    """A number from the page. NaN/inf are refused: one would spread through the plan, and the trade page's
    JSON.parse fails on the NaN that Python writes for it."""
    if x in (None, ""):
        return None
    v = float(x)
    if not math.isfinite(v):
        raise Refused(f"не число: {x}")
    return v


def _px(bet: float | None, opt: float | None) -> None:
    if bet is not None and not 0 < bet < 1:
        raise Refused("ціна ставки має бути між 0 і 1")
    if opt is not None and opt <= 0:
        raise Refused("ціна другої ноги має бути більшою за нуль")


def apply_one(db, a: dict, now: datetime) -> tuple[str, str]:
    """Apply one page action. Returns (position ref, result text); raises Refused."""
    kind, ref = a.get("kind"), a.get("cid") or a.get("pid")
    if kind == "enter":
        _px(_f(a.get("bet")), _f(a.get("opt")))
        pid, text = enter(
            db, a["anchor"], now, _f(a.get("amount")), _f(a.get("bet")), _f(a.get("opt")), cid=a.get("cid")
        )
        return str(pid), text
    if kind == "sim_settings":
        return "sim", simcfg.save(db, a.get("settings"))
    if not ref:
        raise Refused("дія без позиції")
    if kind == "amount":
        return ref, amount(db, ref, _f(a["amount"]), now)
    if kind == "prices":
        _px(_f(a.get("bet")), _f(a.get("opt")))
        return ref, prices(db, ref, _f(a.get("bet")), _f(a.get("opt")), now)
    if kind == "reduce":
        return ref, reduce(db, ref, _f(a["pct"]), now, _f(a.get("pnl")))
    if kind == "close":
        return ref, close(db, ref, now, _f(a.get("pnl")))
    if kind == "note":
        return ref, note(db, ref, str(a.get("text", "")), now)
    raise Refused(f"невідома дія {kind}")


def apply(db, actions: list[dict], now: datetime) -> list[tuple[str, bool, str]]:
    """Apply the page's actions not applied yet, in the order written. Returns (id, ok, result)."""
    done = storage.applied_ids(db)
    out = []
    for a in sorted(actions, key=lambda x: str(x.get("ts", ""))):
        aid = str(a.get("id") or "")
        if not aid or aid in done:
            continue
        try:
            _, text = apply_one(db, a, now)
            ok = True
        except (Refused, KeyError, TypeError, ValueError) as e:
            text, ok = f"не застосовано: {e}", False
        storage.mark_applied(db, aid, now, ok, text)
        out.append((aid, ok, text))
    return out


def load_actions(path) -> list[dict]:
    """actions.json from the `owner` branch (a list); a missing or broken file is no actions."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return [a for a in data if isinstance(a, dict)] if isinstance(data, list) else []
