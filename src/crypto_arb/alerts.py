"""Telegram alerts for the arbitrage scanner (same bot/secrets as hedge_scanner: TELEGRAM_BOT_TOKEN,
TELEGRAM_CHAT_ID). Without secrets the text is printed. Every message ends with the manual-execution line."""

from __future__ import annotations

from datetime import datetime

from hedge_scanner.notify import DISCLAIMER, send_telegram

from . import storage
from .config import Config
from .models import TOUCH_DOWN, Opportunity

PAGE = "https://nazarus15.github.io/hedge-scanner/arb/"


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def format_opportunity(o: Opportunity) -> str:
    c = o.contract
    arrow = "↓" if c.kind == TOUCH_DOWN else "↑"
    if o.strategy == "digital_spread":
        lo, sh = o.option, o.short_option
        lines = [
            f"🎯 Ставка vs спред {o.coin} вище {c.level:,.6g} о {c.window_end:%d.%m %H:%M} UTC",
            f"1) {o.legs[0].outcome} Kalshi: {o.n_contracts:,.0f} × {_usd(o.cost_bet / o.n_contracts)}"
            f" (+fee {_usd(o.fee_bet)})",
            f"2) купити {lo.venue} {lo.instrument}, 3) продати {sh.instrument}: {o.option_qty:g} монет, "
            f"нетто {_usd(o.cost_option)} (+fee {_usd(o.fee_option)})",
            f"Капітал {_usd(o.capital)} · гарантовано {_usd(o.min_profit)} за будь-якої ціни · маржа окремо",
            c.url,
        ]
    elif o.strategy in ("cross_venue", "ladder"):
        oc = o.other_contract
        title = (f"🔀 Крос-арбітраж {o.coin} {arrow}{c.level:g}" if o.strategy == "cross_venue" else
                 f"🪜 Драбина {o.coin}: YES {arrow}{c.level:g} до {c.window_end:%d.%m} "
                 f"+ NO {arrow}{oc.level:g} до {oc.window_end:%d.%m}")
        lines = [
            f"{title} · APR {o.apr:.0%}",
            f"YES {c.venue} ({_usd(o.cost_bet / o.n_contracts)}) + NO {oc.venue} "
            f"({_usd(o.cost_option / o.n_contracts)}) × {o.n_contracts:,.0f}",
            f"Капітал {_usd(o.capital)} · прибуток {_usd(o.min_profit)} · {o.days:.1f} дн.",
            c.url, oc.url,
        ]
    else:
        op = o.option
        lines = [
            f"🛡 Хедж {o.coin} {arrow}{c.level:g} до {c.window_end:%d.%m %H:%M} UTC · APR {o.apr:.0%}",
            f"1) NO {c.venue}: {o.n_contracts:,.2f} × {_usd(o.cost_bet / o.n_contracts)} = {_usd(o.cost_bet)}"
            f" (+fee {_usd(o.fee_bet)})",
            f"2) {op.opt_type.upper()} {op.venue} {op.instrument}: {o.option_qty:g} × "
            f"{_usd(o.cost_option / o.option_qty)} = {_usd(o.cost_option)} (+fee {_usd(o.fee_option)})",
            f"Капітал {_usd(o.capital)} · не торкнулось {_usd(o.profit_not_touched)} · "
            f"торкнулось {_usd(o.profit_touched)}",
            f"Мін. гарантовано {_usd(o.min_profit)} за {o.days:.1f} дн. · спот {o.spot:,.6g}",
        ]
        if o.recovery_level:
            lines.append(f"H* = {o.recovery_level:,.6g} "
                         f"(запас {o.recovery_buffer:+.2%}): опціон продати до цього рівня")
        if o.combined and o.combined["min_profit"] > o.min_profit:
            cb = o.combined
            lines.append(f"Усі прибуткові рівні {len(cb['legs'])} опціонів: капітал {_usd(cb['capital'])}, "
                         f"мін. {_usd(cb['min_profit'])} (APR {cb['apr']:.0%})")
        if o.uncovered_days > 0:
            lines.append(f"⚠️ опціон спливає на {o.uncovered_days:.1f} дн. раніше: P(торкання у вікні) "
                         f"{o.uncovered_prob:.1%}, очікувана втрата {_usd(o.uncovered_loss)}")
        lines.append(c.url)
    if o.execution == "maker":
        t = o.taker_ref
        lines.append("Маркетом: " + (f"мін. {_usd(t['min_profit'])}, APR {t['apr']:.0%}" if t else
                                     "не прибутково — лише лімітами"))
    if o.notes:
        lines.append("ℹ️ " + "; ".join(o.notes))
    lines.append(f"{PAGE}#{o.anchor}")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def should_alert(o: Opportunity, cfg: Config) -> bool:
    """Cross-venue pairs are alerted only in the safe direction (YES Polymarket + NO Kalshi)."""
    if o.strategy == "cross_venue" and o.contract.venue != "polymarket":
        return False
    return o.apr >= cfg.alert_min_apr and o.min_profit >= cfg.alert_min_profit


def dispatch(db, opps: list[Opportunity], cfg: Config, now: datetime,
             send=send_telegram) -> list[Opportunity]:
    """Send new alerts (deduplicated for cfg.alert_repeat_hours); returns the alerted opportunities."""
    sent = []
    for o in opps:
        if not should_alert(o, cfg) or storage.alerted_recently(db, o.key, cfg.alert_repeat_hours, now):
            continue
        send(format_opportunity(o))
        storage.mark_alerted(db, o.key, o.apr, now)
        sent.append(o)
    return sent


def send_events(events: list[str], send=send_telegram) -> None:
    for e in events:
        send(e + "\n" + DISCLAIMER)
