"""Audit of a closed position: detailed statistics, checks that it was opened and closed right, and the story
of what happened and why the result differs from the plan. Pure functions over the stored row, its plan, its
marks (one per scan) and its settlement check (verify.py)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from html import escape

from .models import TOUCH_DOWN

STATUS = {"touched": "торкнулось", "not_touched": "не торкнулось", "closed": "розраховано",
          "closed_manual": "закрито вручну", "early": "закрито достроково", "cancelled": "скасовано",
          "unfilled": "угода не склалась (виконану ногу продано)", "invalid": "недійсна (помилка даних)"}
ICON = {"ok": "✅", "info": "ℹ️", "warn": "⚠️", "risk": "❌"}
LEVELS = ("risk", "warn", "info", "ok")
RE_SOLD = re.compile(r"touched: option sold at ([\d.]+)")
RE_INTR = re.compile(r"no bid: option valued at intrinsic ([\d.]+) on spot ([\d.]+)")
RE_BACK = re.compile(r"touched: short option closed for \$([\d.]+)")
RE_LEG = re.compile(r"legging: (\w+) leg bought at market ([\d.e+-]+), \+\$([\d.]+)")
RE_EARLY = re.compile(r"early close: \$(-?[\d.]+) now vs plan \$(-?[\d.]+)")


def _t(x) -> datetime | None:
    if not x:
        return None
    return x if isinstance(x, datetime) else datetime.fromisoformat(str(x).replace("Z", "+00:00"))


def _usd(x: float | None) -> str:
    if x is None:
        return "—"
    return "$0.00" if abs(x) < 0.005 else f"{'+' if x > 0 else '−'}${abs(x):,.2f}"


def _dur(h: float) -> str:
    return f"{h:.1f} год" if h < 48 else f"{h / 24:.1f} дн"


def _px(x: float | None) -> str:
    return "—" if x is None else f"{x:,.6g}"


def _get(row, k, default=None):
    try:
        return row[k]
    except (KeyError, IndexError):
        return default


def _plan_min(p: dict) -> float:
    return p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"]))


def _cover(p: dict) -> float | None:
    o = p.get("option") or {}
    if o.get("strike") is None:
        return None
    k, h = float(o["strike"]), float(p["contract"]["level"])
    return max(k - h, 0.0) if o.get("opt_type") == "put" else max(h - k, 0.0)


def _fees(p: dict) -> float:
    return sum(lg.get("est_fee_usd") or 0.0 for lg in p.get("legs", []))


def invalid(p: dict) -> str | None:
    """Why the deal never existed (its quotes could not be real), or None. Such positions are shown but kept
    out of every total."""
    m = p.get("mirror") or {}
    if p.get("strategy") == "mirror_hedge" and m.get("bid") and m.get("buyback") is not None and m["bid"] >= m["buyback"]:
        return (f"проданий опціон «коштував» ${m['bid']:g}/монета — більше за найгірший викуп на рівні "
                f"${m['buyback']:.4g}: так не буває (котирування в інших одиницях або зламаний стакан)")
    return None


def report(row, p: dict, marks: list | None = None, v: dict | None = None) -> dict:  # noqa: PLR0912, PLR0915 - one report
    """{'stats': [(label, value, cls)], 'checks': [{lvl, title, text}], 'story': [str], 'icon'}."""
    marks = marks or []
    c, st, strategy = p["contract"], _get(row, "status"), p["strategy"]
    events = [e["event"] for e in json.loads(_get(row, "events") or "[]")]
    ev = " | ".join(events)
    opened, closed, end = _t(_get(row, "opened")), _t(_get(row, "closed")), _t(c["window_end"])
    cap, n, q = p["capital"], p["n"], p["q"]
    pnl = (_get(row, "pnl") or 0.0) + p.get("realized", 0.0)
    plan = _plan_min(p)
    a, b = p["profit_not_touched"], p["profit_touched"]
    held_h = (closed - opened).total_seconds() / 3600.0 if opened and closed else None
    down = c["kind"] == TOUCH_DOWN
    lvl = float(c["level"])
    coin = p["coin"]
    path = (v or {}).get("path") or {}
    vals = [m["mtm"] for m in marks if m["mtm"] is not None]
    spots = [m["spot"] for m in marks if m["spot"]]
    legs = [(m.group(1), float(m.group(2)), float(m.group(3))) for m in RE_LEG.finditer(ev)]
    leg_cost = sum(x[2] for x in legs)

    # ---------- statistics ----------
    roi = pnl / cap if cap else 0.0
    stats = [("Відкрито", f"{opened:%d.%m %H:%M}" if opened else "—", ""),
             ("Закрито", f"{closed:%d.%m %H:%M}" if closed else "—", ""),
             ("Тривалість", _dur(held_h) if held_h is not None else "—", ""),
             ("Як закрилась", STATUS.get(st, st or "—"), ""),
             ("Капітал", f"${cap:,.2f}", ""),
             ("План (гарантовано)", _usd(plan), "good")]
    if strategy == "futures_hedge":
        stats += [("План: ціна стоїть", _usd(a), ""), ("План: торкнулось", _usd(b), "")]
        pp = p.get("perp") or {}
        if pp:
            stats += [("Ф'ючерс", f"{pp.get('side', '')} {pp.get('inst', '')} від {_px(pp.get('entry'))}", ""),
                      ("Фандинг сплачено", _usd(-(pp.get("funding") or 0.0)), "")]
    if strategy in ("reverse_hedge", "mirror_hedge"):
        stats += [("План: не торкнулось", _usd(a), ""), ("План: торкнулось", _usd(b), "")]
    stats += [("Результат", _usd(pnl), "good" if pnl > 0 else "bad" if pnl < 0 else ""),
              ("Різниця з планом", _usd(pnl - plan), "good" if pnl >= plan - 0.005 else "bad"),
              ("На капітал", f"{roi:+.2%}", "")]
    if held_h and held_h >= 12:
        stats.append(("APR факт", f"{roi * 8760 / held_h:+.0%}", ""))
    if end and closed:
        early_d = (end - closed).total_seconds() / 86400.0
        stats.append(("До дедлайну лишалось", f"{early_d:.1f} дн" if early_d > 0 else "—", ""))
    lim = p.get("limits") or {}
    if lim:
        stats.append(("Ціни входу", f"ставка {_px(lim.get('bet'))} · друга нога {_px(lim.get('opt'))}", ""))
    if vals:
        stats += [("Найкраща оцінка", _usd(max(vals)), ""), ("Найгірша оцінка", _usd(min(vals)), "")]
    if spots:
        stats.append((f"Спот {coin} за час угоди", f"{min(spots):,.6g} … {max(spots):,.6g}", ""))
    ext = path.get("low") if down else path.get("high")
    if ext is None and spots:
        ext = min(spots) if down else max(spots)
    closest = None
    if ext is not None:
        closest = (ext - lvl) / lvl if down else (lvl - ext) / lvl
        stats.append(("Найближче до рівня", f"{_px(ext)} ({max(closest, 0):.2%} до {_px(lvl)})"
                      if closest > 0 else f"{_px(ext)} — рівень пройдено", ""))

    # ---------- checks: opening ----------
    chk = []

    def add(lvl_, title, text):
        chk.append({"lvl": lvl_, "title": title, "text": text})

    if opened and end:
        add("ok" if opened < end else "risk", "Відкрито до дедлайну",
            f"Вхід {opened:%d.%m %H:%M}, дедлайн {end:%d.%m %H:%M}." if opened < end else
            "Вхід після дедлайну ставки — так відкривати не можна було.")
    legs_sum = sum((lg.get("est_cost_usd") or 0.0) + (lg.get("est_fee_usd") or 0.0) for lg in p.get("legs", []))
    if strategy == "mirror_hedge":
        legs_sum = (p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"] + p["legs"][1]["est_fee_usd"]
                    + (p.get("mirror") or {}).get("margin", 0.0))
    want = legs_sum + leg_cost
    if p.get("realized") is None and abs(want - cap) <= max(0.01, 0.002 * cap):
        add("ok", "Капітал = сума ніг", f"${cap:,.2f} = ноги з комісіями ${legs_sum:,.2f}"
            + (f" + докупівля ${leg_cost:,.2f}" if leg_cost else "") + ".")
    elif p.get("realized") is None:
        add("warn", "Капітал не збігається з ногами", f"У плані ${cap:,.2f}, а ноги дають ${want:,.2f}.")
    if strategy == "mirror_hedge":
        m = p.get("mirror") or {}
        a_want = q * m.get("bid", 0.0) - p["legs"][1]["est_fee_usd"] - p["legs"][0]["est_cost_usd"] - p["legs"][0]["est_fee_usd"]
        a_want -= leg_cost
    elif strategy == "futures_hedge":
        a_want = -(p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]) - 2 * p["legs"][1]["est_fee_usd"]
    else:
        a_want = n - cap
    if p.get("realized") is None:
        ok = abs(a - a_want) <= max(0.01, 0.002 * cap)
        add("ok" if ok else "warn", "Формула плану",
            f"«Не торкнулось» {_usd(a)} = " + ("премія − комісії − YES" if strategy == "mirror_hedge" else
                                                "−(YES + комісії ставки і ф'ючерса)" if strategy == "futures_hedge" else
                                                f"виплата ${n:,.2f} − капітал ${cap:,.2f}")
            + ("." if ok else f", а має бути {_usd(a_want)}."))
    exp = _t((p.get("option") or {}).get("expiry"))
    if strategy == "reverse_hedge" and exp and opened and end and end > opened:
        life_h = (exp - opened).total_seconds() / 3600.0
        share = min(max(life_h * 3600.0 / (end - opened).total_seconds(), 0.0), 1.0)
        if life_h < 6:
            add("risk", "Опціон майже не покривав угоду",
                f"Опціон спливав {exp:%d.%m %H:%M} — через {life_h * 60:.0f} хв після входу; {1 - share:.0%} вікна "
                f"ставки (до {end:%d.%m %H:%M}) без покриття. Такий вхід сканер тепер відкидає (опціон має жити ≥ 6 год "
                "і покривати ≥ 50 % вікна).")
        elif exp < end:
            add("warn" if share < 0.5 else "info", "Покриття вікна опціоном",
                f"Опціон {exp:%d.%m %H:%M} покривав {share:.0%} вікна; останні {(end - exp).total_seconds() / 3600:.0f} год без покриття.")
        else:
            add("ok", "Опціон покривав усе вікно", f"Опціон {exp:%d.%m %H:%M}, ставка до {end:%d.%m %H:%M}.")
    cov = _cover(p)
    if strategy == "reverse_hedge" and cov:
        ratio = q * cov / n if n else 0.0
        add("ok" if ratio >= 0.98 else "warn", "Розмір хеджу",
            f"Опціон {q:g} монет × покриття ${cov:,.2f} = ${q * cov:,.2f} на ${n:,.2f} виплати ставки ({ratio:.0%}).")
    elif strategy in ("cross_venue", "ladder") and len(p.get("legs", [])) == 2:
        q0, q1 = p["legs"][0]["qty"], p["legs"][1]["qty"]
        add("ok" if abs(q0 - q1) < 1e-6 else "warn", "Обидві ноги однакові", f"YES {q0:,.2f} і NO {q1:,.2f} контрактів.")
    elif strategy == "digital_spread" and p.get("short") and p.get("option"):
        w = abs(p["short"]["strike"] - p["option"]["strike"])
        add("ok" if q * w >= n - 1e-6 else "warn", "Спред покриває ставку", f"{q:g} × ширина ${w:,.0f} = ${q * w:,.2f} ≥ ${n:,.2f}.")
    elif strategy == "mirror_hedge":
        bb = (p.get("mirror") or {}).get("buyback", 0.0)
        add("info", "Розмір проданого опціону", f"{q:g} монет × найгірший викуп ${bb:,.2f} = ${q * bb:,.2f} на ${n:,.2f} виплати YES.")
    add("ok" if plan > 0 else "warn", "План був у плюсі на вході", f"Гарантований план {_usd(plan)}.")
    if "touched with one leg filled" in ev:
        add("risk", "Хедж не встиг відкритись",
            "Лімітний ордер на другу ногу не виконався до торкання: позиція була без хеджу.")
    if legs:
        add("warn", "Ліміт виконався не весь", "; ".join(f"нога {x[0]} докуплена маркетом за {x[1]:g} (+${x[2]:,.2f})" for x in legs) + ".")
    elif p.get("execution") == "maker" and "limits filled" in ev:
        add("ok", "Ліміти виконались", "Обидві ноги куплено лімітами за плановими цінами.")

    # ---------- checks: closing ----------
    won = ((v or {}).get("venue") or {}).get("yes_won")
    touched_path = path.get("touched")
    if st == "touched":
        if won is True or touched_path:
            add("ok", "Причина закриття підтверджена", "Рівень справді торкнули" + (" (біржа: Yes)." if won else " (незалежна ціна)."))
        elif won is False:
            add("risk", "Хибне торкання", "Скринер закрив як «торкнулось», а біржа розрахувала No.")
        else:
            add("info", "Причина закриття", "Закрито за ціною YES ≥ 0.98; біржа ще не розрахувала.")
        if path.get("touch_ts") and closed:
            lag = (closed - _t(path["touch_ts"])).total_seconds() / 60.0
            add("ok" if lag <= 15 else "warn", "Швидкість реакції", f"Від першого дотику до закриття {lag:.0f} хв (скан кожні ~5 хв).")
    elif st == "not_touched":
        add("ok" if won is False else "info" if won is None else "risk", "Причина закриття",
            "Біржа розрахувала No — як і закрито." if won is False else
            "Чекає розрахунку біржі." if won is None else "Біржа розрахувала Yes, а закрито як «не торкнулось».")
    elif st == "early":
        m = RE_EARLY.search(ev)
        if m:
            got, pl = float(m.group(1)), float(m.group(2))
            add("ok" if got > pl else "warn", "Дострокове закриття вигідніше за план", f"Продаж давав {_usd(got)} проти плану {_usd(pl)}.")
    elif st == "closed_manual":
        add("info", "Закрито вручну", "Результат — те, що ти вказав або оцінка на момент закриття.")
    if closed and end and st not in {"early", "closed_manual"}:
        late = (closed - end).total_seconds() / 86400.0
        add("ok" if late <= 3 else "warn", "Час закриття",
            "Закрито до дедлайну." if late <= 0 else f"Закрито через {late:.1f} дн після дедлайну (чекали розрахунку біржі).")
    tol = max(0.5, 0.005 * cap)
    if pnl >= plan - tol:
        add("ok", "Результат не гірший за план", f"{_usd(pnl)} проти {_usd(plan)}.")
    else:
        add("warn", "Результат гірший за план", f"{_usd(pnl)} проти {_usd(plan)}: різниця {_usd(pnl - plan)} — див. аналітику.")
    if v and v.get("pnl_check") is not None:
        d = v["pnl_check"] - (_get(row, "pnl") or 0.0)
        add("ok" if abs(d) <= tol else "warn", "P&L з фактів", f"За фактами {_usd(v['pnl_check'])}, скринер {_usd(_get(row, 'pnl'))}"
            + ("." if abs(d) <= tol else f": різниця {_usd(d)}."))
    if v and v.get("agree") is False:
        add("risk", "Біржа і ціна монети розходяться", "Результат біржі не збігається з незалежною ціною — перевір вручну.")
    # ---------- checks: are the numbers real ----------
    bad = invalid(p)
    if bad:
        add("risk", "Угода недійсна — помилка даних", bad[0].upper() + bad[1:] + ". Результат не входить у статистику.")
    if len(vals) >= 2:
        jump = max(abs(b_ - a_) for a_, b_ in zip(vals, vals[1:], strict=False))
        add("ok" if jump <= 0.25 * cap else "warn", "Оцінка без стрибків",
            f"Найбільша зміна між сусідніми сканами {_usd(jump)}" + ("." if jump <= 0.25 * cap else
            " — понад чверть капіталу за 5 хв: перевір котирування цього скану."))
    if st == "early" and closed:
        m = RE_EARLY.search(ev)
        prior = [x for x in marks if x["mtm"] is not None and _t(x["ts"]) and _t(x["ts"]) < closed]
        if m and prior:
            ok2 = prior[-1]["mtm"] - _fees(p) > float(m.group(2))
            add("ok" if ok2 else "warn", "Перевага підтверджена двома сканами",
                f"Скан перед закриттям теж давав {_usd(prior[-1]['mtm'] - _fees(p))} після комісій." if ok2 else
                f"Скан перед закриттям давав лише {_usd(prior[-1]['mtm'] - _fees(p))}: закрито за котируваннями одного скану.")
        elif m:
            add("info", "Перевага підтверджена двома сканами", "Оцінок до закриття не записано (шлях пишеться з 16.12) — підтвердити нема чим.")
    if held_h is not None and held_h < 48 and cap and pnl / cap > 0.5 and strategy != "digital_spread":
        add("warn", "Результат неправдоподібно великий", f"{roi:+.0%} на капітал за {_dur(held_h)} у захищеній угоді — перевір котирування.")
    chk.sort(key=lambda x: LEVELS.index(x["lvl"]))

    # ---------- story ----------
    story = []
    sp0 = spots[0] if spots else None
    dist0 = ((sp0 - lvl) / lvl if down else (lvl - sp0) / lvl) if sp0 else None
    story.append(f"Відкрито {opened:%d.%m %H:%M}" if opened else "Відкрито")
    story[-1] += (f" при спот {coin} {sp0:,.6g} — {dist0:.1%} до рівня {_px(lvl)}." if sp0 and dist0 is not None
                  else f", рівень {_px(lvl)}.")
    if held_h is not None:
        msg = f"Угода тривала {_dur(held_h)}"
        if closest is not None:
            msg += (f"; найближче ціна підійшла на {closest:.2%} до рівня ({_px(ext)})" if closest > 0
                    else f"; ціна пройшла рівень (до {_px(ext)})")
        story.append(msg + ".")
    if legs:
        story.append(f"Ліміт виконався не повністю: друга нога докуплена маркетом, план зменшився на ${leg_cost:,.2f}.")
    if "touched with one leg filled" in ev:
        lost = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
        story.append(f"Ставку куплено, а лімітний ордер на {(p.get('option') or {}).get('instrument', 'другу ногу')} так і не "
                     f"виконався (ринок не дійшов до ліміту {_px((p.get('limits') or {}).get('opt'))}). Рівень торкнули, поки "
                     f"хеджу не було: ставка програла — втрачено ${lost:,.2f}. Так працює ризик лімітних ордерів: "
                     "тоді друга нога докуповувалась маркетом лише через 24 год; тепер — одразу на наступному скані.")
    elif strategy == "reverse_hedge" and st == "touched":
        sold = RE_SOLD.search(ev)
        exit_plan = (b + cap) / q if q else None
        touch = _t(path.get("touch_ts")) or closed
        if exp and touch and exp <= touch:
            story.append(f"Рівень торкнули {touch:%d.%m %H:%M} — вже ПІСЛЯ експірації опціону ({exp:%d.%m %H:%M}): NO програв, "
                         "а опціон уже нічого не вартий — втрачено капітал. Це сценарій «торкнулось після експірації "
                         "опціону», який план враховував лише як очікувану втрату.")
            sold = None
        elif RE_INTR.search(ev) or (sold and float(sold.group(1)) == 0 and pnl + cap > 1.0):
            mi = RE_INTR.search(ev)
            story.append("Рівень торкнули, але в скані не було bid на опціон: його оцінено за внутрішньою вартістю"
                         + (f" {_px(float(mi.group(1)))}/монета при споті {_px(float(mi.group(2)))}" if mi else "")
                         + ". Це оптимістично: глибоко в грошах без покупців реальний продаж буде нижчим.")
            sold = None
        elif sold and float(sold.group(1)) == 0:
            story.append("Опціон «продано» за $0: у скані не було bid, а спот не дав внутрішньої вартості — "
                         "реальний продаж міг дати більше, перевір стакан.")
            sold = None
        if sold:
            px = float(sold.group(1))
            story.append(f"Рівень торкнули — NO програв, опціон продано за ${px:,.2f}/монета"
                         + (f" (план рахував ≈ ${exit_plan:,.2f}): {'дорожче' if px >= exit_plan else 'дешевше'} за план "
                            f"на ${abs(px - exit_plan) * q:,.2f}." if exit_plan else "."))
    elif strategy == "reverse_hedge" and st == "not_touched":
        extra = pnl - a
        story.append(f"Рівень не торкнули — NO заплатив ${n:,.2f}"
                     + (f", а опціон ще мав вартість і дав додатково {_usd(extra)}." if extra > 0.005 else ", опціон згорів — як у плані."))
    elif strategy == "mirror_hedge" and st == "touched":
        back = RE_BACK.search(ev)
        bb = (p.get("mirror") or {}).get("buyback", 0.0) * q
        if back:
            got = float(back.group(1))
            story.append(f"Рівень торкнули — YES виграв ${n:,.2f}, проданий опціон викуплено за ${got:,.2f} "
                         f"(найгірша модель ${bb:,.2f}): {'дешевше' if got <= bb else 'ДОРОЖЧЕ'} на ${abs(bb - got):,.2f}.")
    elif strategy == "futures_hedge":
        pp = p.get("perp") or {}
        fund = pp.get("funding") or 0.0
        tail = f" Фандинг за час угоди {_usd(-fund)}." if abs(fund) > 0.005 else ""
        if st == "touched":
            story.append(f"Рівень торкнули — YES заплатив ${n:,.2f}, ф'ючерс закрито зі збитком: як і задумано, "
                         f"разом ≈ 0 (план {_usd(b)})." + tail)
        elif st == "not_touched":
            story.append(f"Ціна не дійшла до рівня і не відійшла до RR 1.0 — ставка згоріла, це найгірший "
                         f"сценарій стратегії (план {_usd(a)})." + tail)
        elif st == "early":
            story.append("Ціна пішла від рівня: прибуток ф'ючерса окупив ставку (RR 1.0) — ф'ючерс закрито, "
                         "ставку продано за bid; результат — її залишкова вартість." + tail)
    elif strategy == "mirror_hedge" and st == "not_touched":
        story.append("Рівень не торкнули — YES згорів, проданий опціон теж, премія лишилась.")
    elif st == "early" and strategy != "futures_hedge":
        m = RE_EARLY.search(ev)
        if m and end and closed:
            story.append(f"Закрито достроково: продаж обох ніг давав {_usd(float(m.group(1)))} проти гарантованого плану "
                         f"{_usd(float(m.group(2)))}, і капітал звільнився на {(end - closed).total_seconds() / 86400:.1f} дн раніше.")
    elif st == "closed" and strategy in ("cross_venue", "ladder"):
        story.append("Обидва ринки розраховано: " + ("заплатив YES." if won else "заплатив NO." if won is False else "чекає біржі."))
    elif st == "closed" and strategy == "digital_spread":
        story.append("Ставка й спред розраховані на експірації" + (" (оцінка за спотом)." if "estimate" in ev else "."))
    if bad:
        story.insert(0, "⛔ Цієї угоди насправді не було: " + bad + ". Її «прибуток» — артефакт даних, у статистику не входить.")
    for note in (v or {}).get("notes", []):
        story.append(note)
    diff = pnl - plan
    verdict = "вище за план" if diff > tol else "нижче за план" if diff < -tol else "як план"
    story.append(f"Підсумок: {_usd(pnl)} ({roi:+.2%} на капітал) — {verdict}"
                 + (f" ({_usd(diff)})." if abs(diff) > tol else "."))
    worst = next((x["lvl"] for x in chk if x["lvl"] in ("risk", "warn")), "ok")
    return {"stats": stats, "checks": chk, "story": story, "icon": ICON[worst], "verdict": verdict}


def html(rep: dict) -> str:
    stats = "".join(f"<div class=au-s><div class=l>{escape(k)}</div><div class='v {c}'>{escape(v)}</div></div>"
                    for k, v, c in rep["stats"])
    checks = "".join(f"<li class={x['lvl']}><b>{ICON[x['lvl']]} {escape(x['title'])}</b> {escape(x['text'])}</li>"
                     for x in rep["checks"])
    story = "".join(f"<li>{escape(s)}</li>" for s in rep["story"])
    return (f"<div class=audit><h4>Статистика угоди</h4><div class=au-grid>{stats}</div>"
            f"<h4>Аналітика: що сталося і чому</h4><ol class=story>{story}</ol>"
            f"<h4>Перевірки відкриття і закриття {rep['icon']}</h4><ul class=checks>{checks}</ul></div>")


CSS = """
.audit h4{margin:14px 0 8px}.au-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:8px}
.au-s{background:var(--panel2);border-radius:8px;padding:8px 10px}.au-s .l{font-size:11px;color:var(--mute);
text-transform:uppercase;letter-spacing:.05em}.au-s .v{font-weight:600;margin-top:2px}
.au-s .v.good{color:var(--good)}.au-s .v.bad{color:var(--bad)}
ol.story{margin:0;padding-left:20px;display:grid;gap:4px;font-size:13px;line-height:1.5}
"""
