"""Detailed check of a deal's conditions: how each leg settles, and every nuance that can make the plan
differ from what is paid. Pure functions over a plan (execution.plan_of) or a stored opportunity dict.

Each check is {"id", "lvl", "title", "text"}; lvl is ok | info | warn | risk (worst first in `summary`).
The texts are for the owner (Ukrainian): what the rule is, and what it means for this deal.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .models import TOUCH_DOWN

LEVELS = ("risk", "warn", "info", "ok")
ICON = {"ok": "✅", "info": "ℹ️", "warn": "⚠️", "risk": "⛔"}
NEAR_BUFFER = 0.005          # H* closer than 0.5 % to the barrier: the basis alone can eat the hedge
OPTION_SETTLE = {
    "deribit": "за індексом Deribit (середнє кількох бірж), розрахунок о 08:00 UTC, середнє індексу за 30 хв",
    "okx": "за індексом OKX, розрахунок о 08:00 UTC, середнє індексу",
    "bybit": "за індексом Bybit, розрахунок о 08:00 UTC, середнє індексу за 30 хв",
    "binance": "за індексом Binance, розрахунок о 08:00 UTC, середнє індексу",
}
BET_SOURCE = {
    "binance_usdt_1m": "Binance {coin}/USDT, свічки 1 хв, {hl} — достатньо однієї тіні (wick) на Binance; "
                       "ціни інших бірж і пар не рахуються",
    "cf_rti_trimmed": "CF Benchmarks BRTI, щохвилинне обрізане середнє (відкидаються 20 % найвищих і 20 % "
                      "найнижчих значень): короткий прокол рівня може не зарахуватись; якщо даних CF немає — "
                      "ринок розраховується як No",
    "cf_brti_60s_avg": "CF Benchmarks BRTI, середнє за 60 с перед закриттям (не дотик, а ціна в момент)",
}


def _t(x) -> datetime | None:
    if isinstance(x, datetime):
        return x
    if not x:
        return None
    d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _et(d: datetime) -> str:
    try:
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        return d.astimezone(ZoneInfo("America/New_York")).strftime("%d.%m %H:%M ET")
    except Exception:  # noqa: BLE001 - no tz database: UTC only
        return ""


def _when(d: datetime | None) -> str:
    if d is None:
        return "—"
    et = _et(d)
    return d.strftime("%d.%m %H:%M UTC") + (f" ({et})" if et else "")


def _hours(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 3600.0


def _lv(x: float) -> str:
    return f"{x:,.6g}"


DEFAULT_SOURCE = {"polymarket": "binance_usdt_1m", "kalshi": "cf_rti_trimmed"}
SOURCE_NAME = {"binance_usdt_1m": "Binance 1 хв (High/Low)", "cf_rti_trimmed": "CF BRTI (обрізане середнє)",
               "cf_brti_60s_avg": "CF BRTI (середнє 60 с)"}


def _src(c: dict) -> str:
    """The settlement source of a market (older plans did not store it: inferred from the venue)."""
    return c.get("source") or DEFAULT_SOURCE.get(c.get("venue", ""), "")


def _src_name(c: dict) -> str:
    s = _src(c)
    return SOURCE_NAME.get(s, s or "невідоме джерело")


def view(d: dict) -> dict:
    """The same fields from a plan or from an opportunity dict."""
    c = d["contract"]
    return {
        "strategy": d["strategy"], "coin": d["coin"], "c": c,
        "opt": d.get("option"), "short": d.get("short") or d.get("short_option"),
        "other": d.get("other") or d.get("other_contract"),
        "n": d.get("n", d.get("n_contracts")) or 0.0, "q": d.get("q", d.get("option_qty")) or 0.0,
        "rec": d.get("recovery_level"), "buf": d.get("recovery_buffer"),
        "unc": d.get("uncovered_days") or 0.0, "execution": d.get("execution") or "taker",
        "leg_exec": d.get("leg_exec"),
        "legs": d.get("legs") or [],
    }


def _numbers(text: str) -> list[float]:
    out = []
    for m in re.findall(r"\d[\d,]*(?:\.\d+)?", text or ""):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def text_check(c: dict, text: str | None) -> dict:
    """Does the venue's own rules text say what the scanner assumed (source, direction, level)?"""
    text = text or c.get("rules") or ""
    venue, up = c["venue"], c["kind"] != TOUCH_DOWN
    if not text:
        return {"id": "rules_text", "lvl": "warn", "title": "Текст правил",
                "text": "Текст правил ринку не завантажено — відкрий ринок і прочитай правила перед входом."}
    low = text.lower()
    miss = []
    if venue == "polymarket":
        if "binance" not in low:
            miss.append("джерело Binance")
        if not re.search(r"\b1[\s-]?(minute|min|m)\b", low):
            miss.append("свічки 1 хв")
        if ("high" if up else "low") not in low:
            miss.append("ціна High" if up else "ціна Low")
        if not any(w in low for w in (("greater", "above", "higher") if up else ("less", "below", "lower"))):
            miss.append("напрям «не нижче»" if up else "напрям «не вище»")
    elif venue == "kalshi":
        if "cf" not in low and "brti" not in low:
            miss.append("джерело CF Benchmarks")
        if ("above" if up else "below") not in low:
            miss.append("напрям above" if up else "напрям below")
    lvl = float(c["level"])
    if not any(abs(x - lvl) <= max(1e-9, lvl * 1e-6) for x in _numbers(text + " " + c.get("title", ""))):
        miss.append(f"рівень {_lv(lvl)}")
    if miss:
        return {"id": "rules_text", "lvl": "risk", "title": "Текст правил не збігається",
                "text": "У правилах ринку не знайдено: " + ", ".join(miss) + ". Скринер міг неправильно "
                        "прочитати ринок — перевір правила вручну."}
    return {"id": "rules_text", "lvl": "ok", "title": "Текст правил збігається",
            "text": "Джерело, напрям і рівень у правилах ринку такі, як рахує скринер."}


def _bet(c: dict, coin: str) -> dict:
    up = c["kind"] != TOUCH_DOWN
    tpl = BET_SOURCE.get(_src(c), "джерело розрахунку невідоме — перевір правила")
    src = tpl.format(coin=coin, hl="ціна High ≥ рівня" if up else "ціна Low ≤ рівня")
    return {"id": "bet_source", "lvl": "info", "title": f"Як розраховується ставка ({c['venue']})",
            "text": f"{'Вгору' if up else 'Вниз'} до {_lv(c['level'])}: {src}."}


def _window(c: dict, now: datetime) -> list[dict]:
    s, e = _t(c.get("window_start")), _t(c["window_end"])
    out = []
    pm = c["venue"] == "polymarket"
    head = (f"{_when(s)} → {_when(e)}. "
            + ("Polymarket рахує дати назви з 12:00 AM ET першого дня до 11:59 PM ET останнього."
               if pm else "Kalshi рахує від випуску ринку до часу закриття."))
    out.append({"id": "window", "lvl": "info", "title": "Вікно дотику", "text": head})
    if s and s > now:
        out.append({"id": "window_start", "lvl": "warn", "title": "Вікно ще не почалось",
                    "text": f"Дотики до {_when(s)} не рахуються: ставка може програти, а опціон ще не дасть "
                            "прибутку, якщо рух буде до старту."})
    if e and _hours(now, e) < 1:
        out.append({"id": "window_end", "lvl": "warn", "title": "Менше години до кінця",
                    "text": "Ціни біля закриття вікна швидко змінюються — перевір стакан перед входом."})
    if c["venue"] == "polymarket" and c.get("family") != "digital":
        out.append({"id": "early", "lvl": "info", "title": "Дострокове закриття",
                    "text": "При дотику ринок одразу розраховується як Yes: NO обнуляється в ту ж хвилину, "
                            "опціон треба продати якомога швидше (план рахує продаж за bid)."})
    elif _src(c) == "cf_rti_trimmed":
        out.append({"id": "early", "lvl": "info", "title": "Дострокове закриття",
                    "text": "Kalshi може закрити ринок раніше, щойно умова виконана; розрахунок — після "
                            "перевірки даних CF Benchmarks."})
    return out


def _cover(v: dict) -> list[dict]:
    c, o = v["c"], v["opt"]
    if not o:
        return []
    out = []
    up = c["kind"] != TOUCH_DOWN
    want = "call" if up else "put"
    if o.get("opt_type") != want:
        out.append({"id": "direction", "lvl": "risk", "title": "Тип опціону не відповідає напряму",
                    "text": f"Бар'єр {'вгору' if up else 'вниз'} покривається {want}, а в плані {o.get('opt_type')}."})
    else:
        out.append({"id": "direction", "lvl": "ok", "title": "Тип опціону відповідає напряму",
                    "text": f"Бар'єр {'вгору' if up else 'вниз'} + {want}: при дотику опціон дорожчає."})
    exp, end = _t(o.get("expiry")), _t(c["window_end"])
    gap = _hours(end, exp) if exp else None
    if gap is None:
        pass
    elif gap < -0.01:
        out.append({"id": "cover", "lvl": "risk", "title": "Опціон спливає раніше за ставку",
                    "text": f"Опціон {_when(exp)}, ставка до {_when(end)}: останні {-gap:.0f} год без покриття "
                            f"(у плані враховано як очікувану втрату за {v['unc']:.2f} дн)."})
    else:
        out.append({"id": "cover", "lvl": "ok", "title": "Опціон покриває все вікно",
                    "text": f"Опціон {_when(exp)} — після кінця вікна ставки (запас {gap:.0f} год). Якщо дотику "
                            "не було, залишкову вартість опціону можна продати окремо."})
    if o.get("strike") is None:
        return out
    k, h = float(o["strike"]), float(c["level"])
    itm = (k >= h) if not up else (k <= h)
    out.append({"id": "strike", "lvl": "ok" if itm else "info", "title": "Страйк проти бар'єра",
                "text": (f"Страйк {_lv(k)}, бар'єр {_lv(h)}: у момент дотику опціон уже в грошах на "
                         f"{abs(k - h):,.6g} за монету." if itm else
                         f"Страйк {_lv(k)}, бар'єр {_lv(h)}: при дотику опціон ще поза грошима на "
                         f"{abs(k - h):,.6g}, його ціна — лише часова вартість.")})
    venue = o.get("venue", "")
    rec, buf = v["rec"], v["buf"]
    tail = (f" H* = {_lv(rec)} — до цього рівня ціна може відскочити, поки продаєш опціон, без збитку"
            + (f" (запас {abs(buf):.2%})." if buf is not None else ".")) if rec else ""
    out.append({"id": "basis", "lvl": "warn" if buf is not None and abs(buf) < NEAR_BUFFER else "info",
                "title": "Різні джерела ціни (базис)",
                "text": f"Дотик рахується за {_src_name(c)}; опціон — "
                        f"{OPTION_SETTLE.get(venue, 'за індексом біржі опціону')}. Різниця зазвичай 0,05–0,3 %, "
                        f"у різкий рух більше.{tail}"})
    if o.get("settlement") == "inverse":
        out.append({"id": "settle_ccy", "lvl": "warn", "title": "Інверсний опціон",
                    "text": f"Ціна й виплата в {v['coin']}: долари залежать від курсу на момент продажу чи "
                            "конвертації."})
    elif o.get("settlement"):
        out.append({"id": "settle_ccy", "lvl": "ok", "title": "Лінійний опціон",
                    "text": "Ціна й виплата в доларах (USDC/USDT) — без курсового ризику монети."})
    mq, step, q = o.get("min_qty"), o.get("qty_step"), v["q"]
    if mq and q < mq - 1e-12:
        out.append({"id": "lots", "lvl": "risk", "title": "Менше мінімального лоту",
                    "text": f"Потрібно {q:.6g} {v['coin']}, мінімум на біржі {mq:g}: опціон купити не вийде."})
    elif step and q > 0 and abs(round(q / step) * step - q) > step * 1e-6:
        out.append({"id": "lots", "lvl": "info", "title": "Округлення до кроку лоту",
                    "text": f"{q:.6g} {v['coin']} округлюється до кроку {step:g}: реально "
                            f"{round(q / step) * step:.6g}, прибуток зміниться пропорційно."})
    return out


def _pair(v: dict) -> list[dict]:
    """cross_venue / ladder: YES on `contract`, NO on `other`."""
    c, x = v["c"], v["other"]
    if not x:
        return []
    out = []
    same = c["venue"] == x.get("venue")
    if not same:
        src = (f"YES {c['venue']}: {_src_name(c)}; NO {x.get('venue')}: {_src_name(x)}. "
               "Дотик може зарахуватись на одному майданчику і не зарахуватись на іншому.")
        if c["venue"] == "polymarket":
            out.append({"id": "two_sources", "lvl": "warn", "title": "Два різні джерела (безпечний напрям)",
                        "text": src + " Тінь лише на Binance дає Yes на Polymarket, а Kalshi лишається No — обидві "
                                      "ноги виграють. Ризик — дотик на CF без Binance (рідко)."})
        else:
            out.append({"id": "two_sources", "lvl": "risk", "title": "Два різні джерела (ризиковий напрям)",
                        "text": src + " Тінь лише на Binance: NO Polymarket програє, YES Kalshi теж — втрачаються "
                                      "обидві ноги."})
    if x.get("level") is not None and abs(float(x["level"]) - float(c["level"])) > 1e-9:
        out.append({"id": "levels", "lvl": "info", "title": "Різні рівні",
                    "text": f"YES на {_lv(c['level'])}, NO на {_lv(x['level'])}: між рівнями — зона, де можуть "
                            "виграти обидві ноги або (якщо порядок не той) програти обидві."})
    e1, e2 = _t(c["window_end"]), _t(x.get("window_end"))
    if e2 and abs(_hours(e1, e2)) > 0.01:
        later = "NO" if e2 > e1 else "YES"
        out.append({"id": "deadlines", "lvl": "warn" if later == "YES" else "info", "title": "Різні дедлайни",
                    "text": f"YES до {_when(e1)}, NO до {_when(e2)}. Дотик між дедлайнами: "
                            + ("YES уже не виграє, NO програє." if later == "NO" else
                               "YES ще виграє, NO вже розрахований як виграш — плюс.")})
    else:
        out.append({"id": "deadlines", "lvl": "ok", "title": "Однакові дедлайни",
                    "text": f"Обидві ноги закриваються {_when(e1)}."})
    return out


def _digital(v: dict) -> list[dict]:
    c, lo, sh = v["c"], v["opt"], v["short"]
    if not lo:
        return []
    out = []
    end, exp = _t(c["window_end"]), _t(lo.get("expiry"))
    gap = abs((exp - end).total_seconds()) if exp else 0.0
    out.append({"id": "timing", "lvl": "ok" if gap <= 60 else "risk", "title": "Час розрахунку",
                "text": f"Ставка закривається {_when(end)}, опціони — {_when(exp)}"
                        + (" (той самий момент)." if gap <= 60 else f": різниця {gap / 60:.0f} хв.")})
    out.append({"id": "basis", "lvl": "warn", "title": "Різні середні",
                "text": "Kalshi бере середнє BRTI за 60 с до закриття; опціон — "
                        f"{OPTION_SETTLE.get(lo.get('venue', ''), 'за індексом біржі')}. Біля страйка різниця може "
                        "розвести ноги (у плані запас 1 %)."})
    if sh:
        out.append({"id": "margin", "lvl": "warn", "title": "Продана нога потребує маржі",
                    "text": f"Продаж {sh.get('instrument', 'опціону')} — коротка позиція: біржа заблокує маржу "
                            "понад вартість спреду, перевір вимоги акаунта."})
    return out


def _mirror(v: dict, d: dict) -> list[dict]:
    """YES + a sold option beyond the barrier (mirror.py): what makes it work and what can break it."""
    c, o = v["c"], v["opt"] or {}
    up = c["kind"] != TOUCH_DOWN
    want = "call" if up else "put"
    out = [{"id": "model", "lvl": "risk", "title": "Не гарантовано: викуп за моделлю",
            "text": "При торканні проданий опціон треба викупити одразу. Скільки він коштуватиме, наперед невідомо: "
                    "план рахує найгірше (торкання зараз, IV ×1.25). Не викупиш вчасно — збиток без межі."}]
    if o.get("opt_type") != want:
        out.append({"id": "direction", "lvl": "risk", "title": "Тип проданого опціону",
                    "text": f"Для бар'єра {'вгору' if up else 'вниз'} продається {want}, а в плані {o.get('opt_type')}."})
    if o.get("strike") is not None:
        k, h = float(o["strike"]), float(c["level"])
        ok = k >= h if up else k <= h
        out.append({"id": "strike", "lvl": "ok" if ok else "risk", "title": "Страйк за бар'єром",
                    "text": (f"Страйк {_lv(k)}, бар'єр {_lv(h)}: без торкання опціон згорає." if ok else
                             f"Страйк {_lv(k)} перед бар'єром {_lv(h)}: опціон може бути в грошах без торкання.")})
    exp, end = _t(o.get("expiry")), _t(c["window_end"])
    if exp and end:
        gap = _hours(end, exp)
        out.append({"id": "cover", "lvl": "ok" if gap <= 0.01 else "risk", "title": "Експірація в межах вікна",
                    "text": (f"Опціон {_when(exp)}, ставка до {_when(end)}: до кінця ставки проданий опціон "
                             "уже розрахований." if gap <= 0.01 else
                             f"Опціон {_when(exp)} живе довше за ставку ({_when(end)}): ризик без покриття.")})
    m = d.get("mirror") or {}
    mg = m.get("margin") if m else d.get("margin")
    if mg:
        out.append({"id": "margin", "lvl": "warn", "title": "Маржа під проданий опціон",
                    "text": f"Оцінка ${mg:,.2f} (у капіталі). Біржа може вимагати більше при русі ціни."})
    out.append({"id": "basis", "lvl": "warn", "title": "Різні джерела ціни",
                "text": "Ставка рахує торкання за своїм джерелом, опціон — за індексом біржі: якщо індекс на "
                        "експірації за страйком без торкання ставки — збиток на різницю."})
    return out


def _futures(v: dict, d: dict, now: datetime) -> list[dict]:
    """YES + perpetual (futhedge.py): a bet on movement, not an arbitrage."""
    out = [{"id": "model", "lvl": "risk", "title": "Не арбітраж: ставка на рух",
            "text": "Якщо ціна стоїть до дедлайну — ставка згоряє, збиток = її вартість. Заробіток — лише коли "
                    "ціна рухається (у бік рівня — торкання ≈ 0, від рівня — RR 1.0)."}]
    pp = d.get("perp") or {}
    bv, iv = d.get("bet_vol") or pp.get("bet_vol"), d.get("option_iv") or pp.get("iv")
    if bv and iv:
        out.append({"id": "vol", "lvl": "ok" if bv <= 0.85 * iv else "warn", "title": "Рух у ставці дешевший",
                    "text": f"Ставка оцінює рух у {bv:.0%} річних, опціони — {iv:.0%} ({bv / iv:.0%} від IV)."})
    out.append({"id": "funding", "lvl": "warn", "title": "Фандинг ф'ючерса",
                "text": "Кожні 8 год безстроковий ф'ючерс платить або отримує фандинг — він рахується в P&L "
                        "кожен скан. За довгу угоду може з'їсти помітну частину."})
    out.append({"id": "basis", "lvl": "warn", "title": "Спот, ф'ючерс і індекс розходяться",
                "text": "Ставка рахує торкання за спотом (Binance 1m), ф'ючерс торгується за своєю ціною OKX: "
                        "торкання на споті без такого ж руху ф'ючерса (і навпаки) дає відхилення від плану."})
    out.append(_weekend(now))
    mg = d.get("margin") or next((lg.get("est_cost_usd") for lg in v["legs"] if lg.get("outcome") == "perp"),
                                 None)
    if mg:
        out.append({"id": "margin", "lvl": "warn", "title": "Маржа ф'ючерса",
                    "text": f"Оцінка ${mg:,.2f} (у капіталі, плече ×5). Різкий рух проти позиції "
                            "до торкання може вимагати доливу маржі."})
    return out


def _weekend(now: datetime) -> dict:
    """Crypto trades 24/7, but books thin out on weekends: wider spreads, gaps, slower closes."""
    wk = now.weekday() >= 5 or (now.weekday() == 4 and now.hour >= 20)
    return {"id": "weekend", "lvl": "warn" if wk else "info", "title": "Вихідні" if wk else "Будній день",
            "text": ("Вихідні: книги тонші, спреди ширші, різкі рухи частіші — закриття може бути дорожчим, "
                     "ніж у плані." if wk else "Ліквідність звичайна; на вихідних книги тоншають.")}


def _execution(v: dict) -> dict:
    legs = v.get("leg_exec") or {}
    if v["execution"] == "maker" and legs.get("opt") == "market" and not v.get("other"):
        return {"id": "execution", "lvl": "info", "title": "Спершу хедж, потім ставка",
                "text": "Опціон купується маркетом одразу, ставка чекає лімітом. Поки ставка не виконалась, "
                        "ризику немає: торкання оплатить опціон. Не виконалась за 24 год — ставку беруть "
                        "маркетом, якщо план ще в плюсі, інакше опціон продають назад (втрата — лише спред)."}
    if v["execution"] == "maker":
        return {"id": "execution", "lvl": "warn", "title": "Лімітні ордери",
                "text": "Ноги ставляться лімітами: виконання не гарантоване. Щойно виконалась одна — другу "
                        "одразу докуповують маркетом (дорожче, зате без голої ставки); жодна за 24 год — "
                        "скасування."}
    return {"id": "execution", "lvl": "info", "title": "Маркет-ордери",
            "text": "Ноги купуються з книги одразу; план уже враховує прослизання по стакану."}


def _fees(v: dict) -> dict:
    parts = [f"{lg.get('venue')} ${lg.get('est_fee_usd', 0):,.2f}" for lg in v["legs"]]
    return {"id": "fees", "lvl": "ok", "title": "Комісії враховано",
            "text": "У капіталі й прибутку: " + ", ".join(parts) + "." if parts else "Комісій немає."}


def _distance(v: dict, spot: float | None) -> list[dict]:
    c = v["c"]
    if not spot or v["strategy"] == "digital_spread":
        return []
    lvl = float(c["level"])
    d = (spot - lvl) / lvl if c["kind"] == TOUCH_DOWN else (lvl - spot) / lvl
    if d <= 0:
        return [{"id": "distance", "lvl": "risk", "title": "Ціна вже за рівнем",
                 "text": f"Спот {_lv(spot)} уже за бар'єром {_lv(lvl)}: ринок, мабуть, торкнуто — не входь."}]
    return [{"id": "distance", "lvl": "warn" if d < 0.02 else "info", "title": "Відстань до бар'єра",
             "text": f"Спот {_lv(spot)}, бар'єр {_lv(lvl)}: {d:.2%}."}]


def check(d: dict, text: str | None = None, spot: float | None = None, now: datetime | None = None,
          other_text: str | None = None) -> list[dict]:
    """All checks of a deal, worst first."""
    now = now or datetime.now(UTC)
    v = view(d)
    c = v["c"]
    out = [text_check(c, text), _bet(c, v["coin"])]
    if v["other"] and v["strategy"] in ("cross_venue", "ladder"):
        oc = dict(v["other"], kind=v["other"].get("kind", c["kind"]))
        if "level" in oc and "venue" in oc:
            t2 = text_check(oc, other_text)
            out.append(dict(t2, id="rules_text_2", title=t2["title"] + " (друга нога)"))
            out.append(dict(_bet(oc, v["coin"]), id="bet_source_2"))
    out += _window(c, now)
    if v["strategy"] == "digital_spread":
        out += _digital(v)
    elif v["strategy"] == "mirror_hedge":
        out += _mirror(v, d)
    elif v["strategy"] == "futures_hedge":
        out += _futures(v, d, now)
    if v["strategy"] != "futures_hedge" and _weekend(now)["lvl"] == "warn":
        out.append(_weekend(now))
    elif v["strategy"] in ("cross_venue", "ladder"):
        out += _pair(v)
    else:
        out += _cover(v)
    out += _distance(v, spot)
    out += [_execution(v), _fees(v)]
    return sorted(out, key=lambda x: LEVELS.index(x["lvl"]))


def summary(checks: list[dict]) -> dict:
    """{'worst', 'risk', 'warn', 'n', 'icon'}."""
    cnt = {k: sum(1 for c in checks if c["lvl"] == k) for k in LEVELS}
    worst = next((k for k in LEVELS if cnt[k]), "ok")
    return {"worst": worst, "risk": cnt["risk"], "warn": cnt["warn"], "n": len(checks), "icon": ICON[worst]}


def html(checks: list[dict]) -> str:
    """A list for the site (escaped)."""
    from html import escape  # noqa: PLC0415

    return "<ul class=checks>" + "".join(
        f"<li class={c['lvl']}><b>{ICON[c['lvl']]} {escape(c['title'])}</b> {escape(c['text'])}</li>"
        for c in checks) + "</ul>"
