"""After a position closes: check what it settled at and on what conditions.

For each closed position the check gathers (through `src`, see collectors/settle.Sources):
  * the venue's official result of the bet (and of the second market for pairs);
  * the coin's price path over the bet window from an independent source — did it touch, when, how far;
  * the price each option settled at (Deribit delivery / OKX exercise, else a spot estimate);
and recomputes the P&L from these facts. Paper positions (sim / auto) take the checked P&L once the
facts are final; the owner's own positions only get the report (their P&L is what they entered).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from . import storage
from .models import TOUCH_DOWN

RECHECK_MIN = 30          # a non-final check is repeated at most this often
KEEP_DAYS = 30            # positions closed earlier are not checked any more
EDGE = 0.002              # extreme within 0.2 % of the level: venues may disagree, it is not an error
DONE = ("touched", "not_touched", "closed")
VERSION = 2               # an older final check is made again (2: expired option at a late touch)


def _t(x) -> datetime | None:
    if not x:
        return None
    d = x if isinstance(x, datetime) else datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def payoff(opt: dict, q: float, s: float) -> float:
    k = float(opt["strike"])
    return q * (max(k - s, 0.0) if opt["opt_type"] == "put" else max(s - k, 0.0))


def _spread(lo: dict, sh: dict, q: float, s: float) -> float:
    k1, k2 = float(lo["strike"]), float(sh["strike"])
    if lo["opt_type"] == "call":
        return q * min(max(s - k1, 0.0), k2 - k1)
    return q * min(max(k1 - s, 0.0), k1 - k2)


def _yn(x: bool | None) -> str:
    return {True: "Yes (торкнулось)", False: "No (не торкнулось)", None: "ще не розраховано"}[x]


def _px(x) -> str:
    return "—" if x is None else f"{x:,.6g}"


def _when(d) -> str:
    d = _t(d)
    return d.strftime("%d.%m %H:%M UTC") if d else "—"


def verify(row, plan: dict, src, now: datetime) -> dict:  # noqa: PLR0912, PLR0915 - one report, step by step
    c, coin = plan["contract"], plan["coin"]
    down = c["kind"] == TOUCH_DOWN
    level = float(c["level"])
    n, q, cap = plan["n"], plan["q"], plan["capital"]
    strategy = plan["strategy"]
    manual = (row["source"] if "source" in row.keys() else "auto") == "manual"
    closed_at = _t(row["closed"]) or now
    notes, lines = [], []
    # the screener's own P&L, before any check replaced it: a check is made from it, so a repeated check
    # gives the same result (it added $1 x n to an already corrected P&L once more)
    prev = json.loads(row["verify"] or "null") if "verify" in row.keys() else None
    eng0 = prev["pnl_engine"] if prev and prev.get("pnl_engine") is not None else row["pnl"]
    out = {"ts": storage.iso(now), "ver": VERSION, "final": False, "strategy": strategy, "level": level,
           "pnl_engine": eng0, "pnl_check": None, "plan_min": plan.get("min_profit")}

    st = src.status(c["venue"], c["market_id"])
    won = st.get("yes_won") if st.get("closed") else None
    out["venue"] = {"name": c["venue"], "closed": bool(st.get("closed")), "yes_won": won}
    lines.append(f"Біржа ({c['venue']}): {_yn(won)}.")

    ws, we = _t(c.get("window_start")) or _t(row["opened"]), _t(c["window_end"])
    end = min(we, now - timedelta(minutes=1))
    path = None
    if strategy != "digital_spread" and ws and end > ws:
        try:
            path = src.path(coin, ws, end, level, down)
        except Exception as e:  # noqa: BLE001 - the report goes on without the path
            notes.append(f"ціни за вікно недоступні: {e}"[:160])
    if path:
        touched = path.get("touch_ts") is not None
        ext = path.get("low") if down else path.get("high")
        gap = None if ext is None else ((ext - level) / level if down else (level - ext) / level)
        out["path"] = {k: (storage.iso(v) if isinstance(v, datetime) else v) for k, v in path.items()} | {
            "touched": touched, "gap": gap}
        lines.append(f"Ціна {coin} за вікно {_when(ws)} → {_when(end)} ({path.get('source')}): "
                     f"мін {_px(path.get('low'))}, макс {_px(path.get('high'))}; рівень {_px(level)}.")
        if touched:
            lines.append(f"Перший дотик {_when(path['touch_ts'])} за {_px(path.get('touch_px'))}.")
            if row["status"] == "touched" and not manual:
                lag = (closed_at - _t(path["touch_ts"])).total_seconds() / 60
                if lag > 0:
                    lines.append(f"Скринер помітив дотик через {lag:.0f} хв (скан кожні ~5 хв) — "
                                 "опціон продано за bid того скану.")
        elif gap is not None:
            lines.append(f"Не торкнулось: найближче {_px(ext)} — {gap:.2%} до рівня.")
        if won is not None:
            agree = won == touched
            out["agree"] = agree
            if not agree:
                if (c.get("source") or c["venue"]) in ("cf_rti_trimmed", "kalshi") and touched and not won:
                    notes.append("Kalshi рахує обрізане середнє CF: сирий прокол рівня без утримання не "
                                 "зараховується — розбіжність пояснюється правилами.")
                    out["agree"] = None
                elif gap is not None and abs(gap) < EDGE:
                    notes.append("Екстремум у межах 0,2 % від рівня: різні біржі могли показати різне — "
                                 "розбіжність не помилка.")
                    out["agree"] = None
                else:
                    notes.append("Результат біржі не збігається з незалежною ціною — перевір вручну.")

    opt = plan.get("option")
    settle = None
    if opt and _t(opt["expiry"]) <= now:
        try:
            s, source, est = src.settle(opt, coin)
        except Exception as e:  # noqa: BLE001
            s, source, est = None, f"недоступно: {e}"[:120], True
        if s is not None:
            settle = s
            pay = (_spread(opt, plan["short"], q, s) if strategy == "digital_spread" and plan.get("short")
                   else payoff(opt, q, s))
            out["option"] = {"instrument": opt.get("instrument"), "expiry": opt["expiry"], "price": s,
                             "source": source, "estimate": est, "payoff": pay}
            lines.append(f"Опціон {opt.get('instrument')}: розрахунок {_px(s)} ({source}) → "
                         f"виплата ${pay:,.2f}.")

    # P&L from the facts (paper positions)
    chk, final = None, False
    exp_before = opt is not None and _t(opt["expiry"]) <= closed_at
    if strategy == "digital_spread":
        side = plan["legs"][0]["outcome"]
        if won is not None and settle is not None:
            bet = n * float(won if side == "YES" else not won)
            chk, final = bet + out["option"]["payoff"] - cap, not out["option"]["estimate"]
            final = final or now - _t(opt["expiry"]) > timedelta(days=2)
            lines.append(f"Ставка {side}: біржа {'Yes' if won else 'No'} → ${bet:,.2f}.")
    elif strategy == "mirror_hedge":
        eng = eng0 or 0.0
        if won is not None:
            if row["status"] == "touched":
                chk, final = (eng, True) if won else (eng - n, True)
                if not won:
                    notes.append("Скринер вважав ринок торкнутим (YES bid ≥ 0,98), але біржа розрахувала No: "
                                 "YES не заплатив — P&L менший.")
            else:
                m = plan.get("mirror") or {}
                kept = q * m.get("bid", 0.0) - plan["legs"][1]["est_fee_usd"]
                yes = plan["legs"][0]["est_cost_usd"] + plan["legs"][0]["est_fee_usd"]
                short = out["option"]["payoff"] if settle is not None else (m.get("settled") or 0.0)
                chk = n * float(won) + kept - yes - short
                if won:
                    notes.append("Скринер не бачив торкання, а біржа розрахувала Yes: YES заплатив $1 — "
                                 "P&L більший (опціон не викуповувався).")
                if settle is not None:
                    lines.append(f"Проданий опціон на експірації: −${short:,.2f}.")
                final = settle is not None or not exp_before
    elif strategy == "futures_hedge":
        eng = eng0 or 0.0
        if won is not None:
            final = True
            if row["status"] == "touched":
                chk = eng if won else eng - n
                if not won:
                    notes.append("Скринер вважав ринок торкнутим, а біржа розрахувала No: YES не заплатив — "
                                 "P&L менший.")
            elif row["status"] == "not_touched":
                chk = eng + n if won else eng
                if won:
                    notes.append("Біржа розрахувала Yes, а скринер не бачив торкання: YES заплатив $1 — "
                                 "P&L більший.")
            else:
                chk = eng                       # closed at RR 1.0: the bet was sold, the result is fixed
    elif "other" in plan:
        o = plan["other"]
        st2 = src.status(o["venue"], o["market_id"])
        won2 = st2.get("yes_won") if st2.get("closed") else None
        out["other"] = {"name": o["venue"], "closed": bool(st2.get("closed")), "yes_won": won2}
        lines.append(f"Друга нога ({o['venue']}): {_yn(won2)}.")
        if won is not None and won2 is not None:
            chk, final = n * float(won) + n * float(not won2) - cap, True
            if won and won2:
                notes.append("Торкнулось на обох: виграв YES, програв NO — як і в плані.")
            elif not won and won2:
                notes.append("Обидві ноги програли: дотик зарахований лише там, де стоїть NO.")
    elif won is not None:
        eng = eng0 or 0.0
        held = (plan.get("filled") or {}).get("opt", True)
        if won:
            chk = eng if row["status"] == "touched" else eng - n
            if exp_before and held and settle is not None:
                # the option expired before the screener booked the touch (the market left the scan and
                # settled late): it paid its settlement value, not the 0 bid of an expired instrument
                # (#188, #189: booked -$402 / -$459 as "option sold at 0.00")
                chk = out["option"]["payoff"] - cap
                notes.append("Опціон експірувався раніше, ніж скринер зафіксував дотик: рахується його "
                             "виплата на експірації.")
            final = True
        else:
            if row["status"] == "touched":
                chk = eng + n
                notes.append("Скринер вважав ринок торкнутим (YES bid ≥ 0,98), але біржа розрахувала No: NO "
                             "заплатило $1 — P&L більший.")
            elif exp_before and held and settle is not None:
                chk = n + out["option"]["payoff"] - cap
            else:
                chk = eng
            final = settle is not None or not exp_before
    out["final"] = final
    if manual:
        out["pnl_check"] = None
        lines.append(f"Твій зафіксований результат: ${row['pnl'] or 0:+,.2f}.")
    else:
        out["pnl_check"] = chk
        if chk is not None:
            eng = eng0 or 0.0
            lines.append(f"P&L скринера ${eng:+,.2f}; за фактами ${chk:+,.2f}"
                         + (f" (план мін. ${plan['min_profit']:+,.2f})." if plan.get("min_profit") is not None
                            else "."))
    out["lines"], out["notes"] = lines, notes
    if not final:
        out["verdict"], out["lvl"] = "⏳ чекає розрахунку біржі", "info"
    elif notes and any("вручну" in x for x in notes):
        out["verdict"], out["lvl"] = "⚠️ розбіжність", "warn"
    else:
        out["verdict"], out["lvl"] = "✅ підтверджено", "ok"
    return out


def due(row, now: datetime) -> bool:
    if row["status"] not in DONE:
        return False
    closed = _t(row["closed"])
    if closed and now - closed > timedelta(days=KEEP_DAYS):
        return False
    v = json.loads(row["verify"] or "null") if "verify" in row.keys() else None
    if not v or v.get("ver", 1) < VERSION:
        return True
    return not v.get("final") and now - _t(v["ts"]) >= timedelta(minutes=RECHECK_MIN)


def run(db, src, now: datetime, limit: int = 10) -> list[str]:
    """Check up to `limit` closed positions; paper ones take the checked P&L. Returns log lines."""
    log = []
    # a check that keeps failing waits RECHECK_MIN, else ten such positions would take every scan's slots
    fails = json.loads(storage.meta_get(db, "verify_fail") or "{}")
    fails = {k: t for k, t in fails.items() if now - _t(t) < timedelta(minutes=RECHECK_MIN)}
    rows = [r for r in db.execute("SELECT * FROM paper_positions WHERE status IN ('touched','not_touched',"
                                  "'closed') ORDER BY closed DESC").fetchall()
            if due(r, now) and str(r["id"]) not in fails]
    for r in rows[:limit]:
        plan = json.loads(r["plan"])
        try:
            v = verify(r, plan, src, now)
        except Exception as e:  # noqa: BLE001 - one position must not stop the others
            log.append(f"#{r['id']}: перевірка не вдалась: {e}"[:200])
            fails[str(r["id"])] = storage.iso(now)
            continue
        storage.set_verify(db, r["id"], v)
        src_kind = r["source"] if "source" in r.keys() else "auto"
        chk = v.get("pnl_check")
        if v["final"] and src_kind != "manual" and chk is not None and abs(chk - (r["pnl"] or 0.0)) > 0.005:
            storage.update_position(db, r["id"], pnl=chk, now=now,
                                    event=f"перевірка: P&L ${r['pnl'] or 0:+.2f} → ${chk:+.2f}")
        log.append(f"#{r['id']}: {v['verdict']}")
    storage.meta_set(db, "verify_fail", json.dumps(fails))
    return log
