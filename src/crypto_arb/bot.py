"""The owner's private chat with the bot: notifications about the positions entered on the trade page.

Entering, changing and closing positions happens on the site (trade.html); the bot only reports:
events of each position (near the level, touched — sell the option, settled), a daily status at 09:00
Kyiv, and answers /my (all positions) and /stats <id> (one), each with a link to the position's window.
Only the owner is served: TELEGRAM_CHAT_ID, or else the first person who writes to the bot.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from html import escape

from . import storage, tracking
from .alerts import PAGE
from .channel import KYIV

TRADE = f"{PAGE}trade.html"
STATS = re.compile(r"^/stats\s+#?(\d+)\s*$")
HELP = (
    "Я сповіщаю про угоди, в які ти зайшов на сайті.\n\n"
    f'Заходити, змінювати суму чи ціни, закривати частково або повністю — у <a href="{TRADE}">вікні угод</a> '
    "на сайті (кнопка «Зайти» біля кожної угоди).\n\n"
    "Тут: /my — усі відкриті позиції · <code>/stats 12</code> — детально по #12.\n"
    "Напишу, коли ціна підійде до рівня, коли торкнеться (продати опціон) і про розрахунок."
)


def deal_url(anchor: str) -> str:
    """The deal's window on the site: the entry calculator."""
    return f"{TRADE}#/d/{anchor}"


def site(pid: int) -> str:
    """The position's window on the site: stats, charts and management."""
    return f"{TRADE}#/p/{pid}"


def _title(p: dict) -> str:
    c = p["contract"]
    arrow = "↓" if c["kind"] == "touch_down" else "↑"
    return f"{escape(p['coin'])} {arrow}{c['level']:,.6g} · до {c['window_end'][8:10]}.{c['window_end'][5:7]}"


def _usd(x: float | None) -> str:
    return "—" if x is None else f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.2%}"


def button(pid: int) -> dict:
    return {"inline_keyboard": [[{"text": "Відкрити на сайті →", "url": site(pid)}]]}


def _line(row) -> str:
    st = tracking.stats(row, [], datetime.now().astimezone())
    p = st["plan"]
    if st["live"]:
        state = f"зараз <b>{_usd(st['value'])}</b> ({_pct(st['value_pct'])}) · план {_usd(st['plan_min'])}"
    else:
        state = f"результат <b>{_usd(st['value'])}</b> · {st['status_ua']}"
    return (
        f'<b>#{row["id"]}</b> <a href="{site(row["id"])}">{_title(p)}</a> · ${p["capital"]:,.0f}\n   {state}'
    )


def status_text(db) -> str:
    rows = storage.my_positions(db)
    live = [r for r in rows if r["status"] in tracking.LIVE]
    if not live:
        return f'Відкритих позицій немає. Зайти в угоду — на <a href="{TRADE}">сайті</a>.'
    t = tracking.summary(rows)
    body = "\n".join(_line(r) for r in live)
    done = f"\nЗакрито {t['closed']}: {_usd(t['realized'])}, у плюсі {t['wins']}" if t["closed"] else ""
    return (
        f"📒 <b>Мої угоди</b> · {t['open']} відкрито\n\n{body}\n\n"
        f"Вкладено ${t['capital']:,.0f} · зараз <b>{_usd(t['now'])}</b> · план {_usd(t['plan'])}{done}"
    )


def stats_text(db, pid: int, now: datetime) -> str | None:
    row = storage.get_position(db, pid)
    if row is None or row["source"] != "manual":
        return None
    st = tracking.stats(row, storage.get_marks(db, pid), now)
    p = st["plan"]
    lines = [
        f"📊 <b>#{pid}</b> {_title(p)}",
        escape(p["contract"]["title"]),
        "",
        f"Статус: <b>{st['status_ua']}</b> · {st['held_days']:.1f} дн"
        + (f" · лишилось {st['left_days']:.1f} дн" if st["live"] else ""),
        f"Вкладено <b>${st['capital_in']:,.2f}</b> · план <b>{_usd(st['plan_min'])}</b> "
        f"({st['plan_pct']:.2%})",
        f"{'Зараз' if st['live'] else 'Результат'} <b>{_usd(st['value'])}</b> ({_pct(st['value_pct'])})"
        + (f" · {st['of_plan']:.0%} плану" if st["of_plan"] is not None else ""),
    ]
    if st["best"] is not None:
        lines.append(f"Найкраще {_usd(st['best'])} · найгірше {_usd(st['worst'])}")
    if st["spot"]:
        lines.append(
            f"{escape(p['coin'])} {st['spot']:,.6g} · до рівня {st['level']:,.6g}: <b>{st['dist']:.1%}</b>"
        )
    return "\n".join(lines)


def owner(db) -> str | None:
    env = os.getenv("TELEGRAM_CHAT_ID") or ""
    # a person's chat id is positive; a group or channel there is not the owner
    return env if env.lstrip().isdigit() else storage.meta_get(db, "owner_chat")


Reply = tuple[str, dict | None]


def handle(db, text: str, now: datetime) -> Reply:
    text = text.strip()
    if m := STATS.match(text):
        pid = int(m.group(1))
        t = stats_text(db, pid, now)
        return (t, button(pid)) if t else ("Немає такої позиції. /my — список.", None)
    if text.startswith("/my"):
        return status_text(db), None
    return HELP, None


def _send(tg, chat: str, reply: Reply) -> None:
    text, kb = reply
    kw = {"reply_markup": kb} if kb else {}
    tg.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML", disable_web_page_preview=True, **kw)


def poll(db, tg, now: datetime) -> int:
    """Read new private messages (getUpdates from the stored offset) and answer the owner."""
    if not tg.token:
        return 0
    if not storage.meta_get(db, "bot_username"):
        try:
            storage.meta_set(db, "bot_username", tg.call("getMe")["username"])
        except Exception as e:  # noqa: BLE001
            print(f"::warning::getMe: {e}")
    off = int(storage.meta_get(db, "tg_offset") or 0)
    ups = tg.call("getUpdates", offset=off + 1, allowed_updates=["message"], timeout=0)
    done = 0
    for u in ups:
        storage.meta_set(db, "tg_offset", str(u["update_id"]))
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private" or not msg.get("text"):
            continue
        cid = str(chat["id"])
        me = owner(db)
        if me is None:
            storage.meta_set(db, "owner_chat", cid)
            me = cid
        _send(tg, cid, handle(db, msg["text"], now) if cid == me else ("Це приватний бот.", None))
        done += 1
    return done


def notify(db, tg, events: list[tuple[str | None, str]], now: datetime) -> None:
    """Position events to the owner (with a link to the position's window); daily status at 09:00 Kyiv."""
    me = owner(db)
    if not tg.token or not me:
        for _, e in events:
            print(f"[bot] {e}")
        return
    for chat, e in events:
        m = re.search(r"#(\d+)", e)
        _send(tg, chat or me, (escape(e), button(int(m.group(1))) if m else None))
    day = now.astimezone(KYIV).strftime("%Y-%m-%d")
    if now.astimezone(KYIV).hour >= 9 and storage.meta_get(db, "daily_status") != day:
        storage.meta_set(db, "daily_status", day)
        if any(r["status"] in tracking.LIVE for r in storage.my_positions(db)):
            _send(tg, me, ("🌅 " + status_text(db), None))
