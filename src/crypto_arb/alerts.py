"""Telegram alerts for the arbitrage scanner (same bot/secrets as hedge_scanner: TELEGRAM_BOT_TOKEN,
TELEGRAM_CHAT_ID). Without secrets the text is printed. Every message ends with the manual-execution line."""

from __future__ import annotations

import re
from datetime import datetime
from html import escape, unescape

from hedge_scanner.notify import send_telegram

from . import fill, scenarios, storage
from .config import Config
from .models import TOUCH_DOWN, Opportunity, option_url, safe_cross, safe_url

MANUAL = "Рішення і виконання — вручну."   # CLAUDE.md: every alert carries the manual-execution line
PAGE = "https://nazarus15.github.io/hedge-scanner/arb/"


VENUE = {"polymarket": "Polymarket", "kalshi": "Kalshi", "deribit": "Deribit", "okx": "OKX",
         "bybit": "Bybit", "binance": "Binance"}
ICON = {"reverse_hedge": "🛡", "cross_venue": "🔀", "ladder": "🪜", "digital_spread": "🎯"}


def _v(name: str) -> str:
    return VENUE.get(name, name)


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _left(days: float) -> str:
    return f"{days * 24:.0f} год" if days < 2 else f"{days:.0f} дн"


def _how(o: Opportunity, leg: str) -> str:
    if o.execution != "maker":
        return "маркет"
    return "ліміт" if (o.leg_exec or {}).get(leg, "limit") == "limit" else "маркет"


def _rate(o: Opportunity) -> str:
    """'APR 19% · 17 дн'; for deals shorter than 2 days the APR is meaningless: 'за 1 год'."""
    return f"APR {o.apr:.0%} · {_left(o.days)}" if o.days >= 2 else f"за {_left(o.days)}"


def _opt(op) -> str:
    """Instrument name linked to its page on the venue."""
    url = option_url(op.venue, op.instrument, op.coin)
    return _a(url, op.instrument) if url else escape(op.instrument)


def _a(url: str, text: str) -> str:
    # Telegram refuses a whole message with a non-http(s) link in it: such a link is dropped, the text kept
    url = safe_url(url)
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>' if url else escape(text)


def title(o: Opportunity, link: str | None = None) -> str:
    """'🛡 BTC ↑65,000 · до 01.01' — the same words as the page card."""
    c = o.contract
    arrow = "↓" if c.kind == TOUCH_DOWN else "↑"
    digital = o.strategy == "digital_spread"
    when = f"о {c.window_end:%d.%m %H:%M} UTC" if digital else f"до {c.window_end:%d.%m}"
    what = f"вище {c.level:,.6g}" if o.strategy == "digital_spread" else f"{arrow}{c.level:,.6g}"
    name = f"<b>{escape(o.coin)} {what}</b>"
    if link:
        name = f'<a href="{escape(link, quote=True)}">{name}</a>'
    return f"{ICON.get(o.strategy, '•')} {name} · {when}"


def steps(o: Opportunity) -> list[str]:
    c = o.contract
    n = o.n_contracts
    if o.strategy == "digital_spread":
        lo, sh = o.option, o.short_option
        return [f"{o.legs[0].outcome} на {_a(c.url, 'Kalshi')} — {n:,.0f} × {o.cost_bet / n:.3f}",
                f"купи {lo.opt_type} {_opt(lo)} ({_v(lo.venue)}) — {o.option_qty:g} × "
                f"${o.legs[1].limit_price:,.2f}",
                f"продай {sh.opt_type} {_opt(sh)} — {o.option_qty:g} × "
                f"${o.legs[2].limit_price:,.2f}"]
    if o.strategy in ("cross_venue", "ladder"):
        oc = o.other_contract
        arrow = "↓" if c.kind == TOUCH_DOWN else "↑"
        ya = f" {arrow}{c.level:,.6g} до {c.window_end:%d.%m}" if o.strategy == "ladder" else ""
        na = f" {arrow}{oc.level:,.6g} до {oc.window_end:%d.%m}" if o.strategy == "ladder" else ""
        return [f"YES{ya} на {_a(c.url, _v(c.venue))} — {n:,.0f} × {o.cost_bet / n:.3f} · {_how(o, 'bet')}",
                f"NO{na} на {_a(oc.url, _v(oc.venue))} — {n:,.0f} × {o.cost_option / n:.3f} · "
                f"{_how(o, 'opt')}"]
    op = o.option
    out = [f"NO на {_a(c.url, _v(c.venue))} — {n:,.2f} × {o.cost_bet / n:.3f} "
           f"= ${o.cost_bet:,.0f} · {_how(o, 'bet')}",
           f"{op.opt_type} {_opt(op)} ({_v(op.venue)}) — {o.option_qty:g} {escape(o.coin)} × "
           f"${o.cost_option / o.option_qty:,.2f} = ${o.cost_option:,.0f} · {_how(o, 'opt')}"]
    if o.recovery_level:
        sign = "≤" if c.kind == TOUCH_DOWN else "≥"
        out.append(f"торкнулось — продай опціон, без збитку поки {escape(o.coin)} {sign} "
                   f"{o.recovery_level:,.6g} (H*)")
    return out


def limit_only(o: Opportunity) -> bool:
    """Pays only if the resting limit fills: at the asks in the books now the deal loses."""
    return o.execution == "maker" and (o.taker_ref or {}).get("min_profit", 0) <= 0


def warnings(o: Opportunity) -> list[str]:
    out = []
    if limit_only(o):
        out.append("за ринком зараз збиток: прибуток лише якщо виконається лімітка")
    if o.fill:
        out.append(f"шанс, що лімітка виконається за добу: {fill.UA[o.fill]} ({fill.PCT[o.fill]}, оцінка)")
    if o.uncovered_days > 0:
        out.append(f"опціон спливає раніше за ставку: останні {o.uncovered_days * 24:.0f} год без захисту "
                   f"(шанс торкання {o.uncovered_prob:.1%})")
    if o.strategy == "cross_venue" and o.contract.venue != "polymarket":
        out.append("ризиковий напрям: різні джерела ціни")
    if o.strategy == "digital_spread":
        out.append("коротка нога потребує маржі")
    out += [n for n in o.notes if "з ПК" in n]
    return out


def format_opportunity(o: Opportunity, enter: str | None = None) -> str:
    """A Telegram post (HTML): title, the guaranteed profit, numbered steps, warnings, link, manual line."""
    lines = [title(o),
             f"<b>{_money(o.min_profit)}</b> гарантовано · {_rate(o)}", ""]
    lines += [f"{i}. {s}" for i, s in enumerate(steps(o), 1)]
    scen = scenarios.text(o.to_dict())
    if scen:
        lines += ["", "<b>Сценарії закриття</b>"] + scen
    warn = warnings(o)
    if warn:
        lines += [""] + [f"⚠️ {w}" for w in warn]
    lines += ["", f"Капітал ${o.capital:,.0f} · {_a(f'{PAGE}#{o.anchor}', 'деталі і стакани')}"
              + (f" · {_a(enter + o.anchor, '✅ Зайти')}" if enter else ""),
              f"<i>{MANUAL}</i>"]
    return "\n".join(lines)


def plain(text: str) -> str:
    """HTML post -> plain text (private alerts are sent without parse_mode)."""
    return unescape(re.sub(r'<a href="([^"]*)">([^<]*)</a>', r"\2 (\1)", re.sub(r"</?[bi]>", "", text)))


def should_alert(o: Opportunity, cfg: Config) -> bool:
    """Cross-venue pairs are alerted only when safe (YES Polymarket + NO Kalshi, YES not ending first)."""
    if o.strategy == "cross_venue" and not safe_cross(o.contract, o.other_contract):
        return False
    return o.apr >= cfg.alert_min_apr and o.min_profit >= cfg.alert_min_profit


def dispatch(db, opps: list[Opportunity], cfg: Config, now: datetime,
             send=send_telegram) -> list[Opportunity]:
    """Send new alerts (deduplicated for cfg.alert_repeat_hours); returns the alerted opportunities."""
    sent = []
    for o in opps:
        if not should_alert(o, cfg) or storage.alerted_recently(db, o.key, cfg.alert_repeat_hours, now):
            continue
        send(plain(format_opportunity(o)))
        storage.mark_alerted(db, o.key, o.apr, now)
        sent.append(o)
    return sent


def send_events(events: list[str], send=send_telegram) -> None:
    for e in events:
        send(e + "\n" + MANUAL)
