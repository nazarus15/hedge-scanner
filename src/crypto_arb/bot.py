"""The owner's private chat with the bot: "I entered this deal" -> tracking of that position.

Buttons "✅ Я зайшов" on the page and in the channel open https://t.me/<bot>?start=e_<anchor>. Telegram
then sends "/start e_<anchor>" to the bot; the next scan (every 5 min) reads it with getUpdates, opens a
tracked position from the prices of that scan and replies. Commands (private chat only):
  /enter d-xxxxxxxx [amount $]   track a deal (optionally scaled down to the amount you put in)
  /my                            open positions: now vs plan
  /exit <id>                     stop tracking, record the current value as the result
Only the owner is served: TELEGRAM_CHAT_ID, or else the first person who writes to the bot.
Simulation and tracking only — nothing here trades.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from html import escape

from . import storage
from .alerts import PAGE
from .channel import KYIV
from .execution import PaperExecutor

ENTER = re.compile(r"^/(?:start\s+e_|enter\s+)(d-[0-9a-f]{8})(?:[_\s]+\$?([\d.]+))?\s*$")
EXIT = re.compile(r"^/exit\s+#?(\d+)\s*$")
HELP = ("Я веду угоди, в які ти зайшов.\n\n"
        "• Натисни <b>✅ Я зайшов</b> біля угоди на сайті чи в каналі — "
        "почну відстежувати її за цінами скану.\n"
        "• <code>/enter d-xxxxxxxx 500</code> — те саме, якщо вклав іншу суму ($).\n"
        "• /my — твої угоди: зараз vs план.\n"
        "• <code>/exit 12</code> — закрити угоду #12 за поточною оцінкою.\n\n"
        "Напишу, коли ціна підійде до рівня, коли торкнеться (продати опціон), і про розрахунок.\n"
        "Команди обробляються зі сканом, раз на 5 хв.")


def enter_url(db) -> str | None:
    """Deep-link base for "I entered" buttons, or None until the bot's name is known."""
    name = storage.meta_get(db, "bot_username")
    return f"https://t.me/{name}?start=e_" if name else None


def _title(p: dict) -> str:
    c = p["contract"]
    arrow = "↓" if c["kind"] == "touch_down" else "↑"
    return f"{escape(p['coin'])} {arrow}{c['level']:,.6g} · до {c['window_end'][8:10]}.{c['window_end'][5:7]}"


def _line(row) -> str:
    p = json.loads(row["plan"])
    plan = p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"]))
    if row["status"] in ("open", "pending"):
        now = row["mtm"]
        state = f"зараз <b>{'—' if now is None else f'{now:+,.2f}$'}</b> · план {plan:+,.2f}$"
    else:
        state = f"результат <b>{(row['pnl'] or 0):+,.2f}$</b> ({escape(row['status'])}) · план {plan:+,.2f}$"
    link = f"{PAGE}#{p['anchor']}" if p.get("anchor") else PAGE
    return f"#{row['id']} <a href=\"{link}\">{_title(p)}</a> — капітал ${p['capital']:,.0f} · {state}"


def status_text(db) -> str:
    rows = [r for r in storage.my_positions(db) if r["status"] in ("open", "pending")]
    if not rows:
        return "Відкритих угод немає. Натисни «✅ Я зайшов» біля угоди на сайті."
    total = sum(r["mtm"] or 0 for r in rows)
    body = "\n".join(_line(r) for r in rows)
    return f"📒 <b>Мої угоди</b>\n\n{body}\n\nРазом зараз: <b>{total:+,.2f}$</b>"


def owner(db) -> str | None:
    env = os.getenv("TELEGRAM_CHAT_ID") or ""
    # a person's chat id is positive; a group or channel there is not the owner
    return env if env.lstrip().isdigit() else storage.meta_get(db, "owner_chat")


def handle(db, text: str, chat: str, now: datetime) -> str:
    """Reply to one command of the owner."""
    text = text.strip()
    m = ENTER.match(text)
    if m:
        anchor, amount = m.group(1), m.group(2)
        deal = storage.get_deal(db, anchor)
        if deal is None:
            return f"Угоду {anchor} не знайдено: її не було на сайті останні 48 год."
        mine = [r for r in storage.my_positions(db)
                if r["key"] == deal["key"] and r["status"] in ("open", "pending")]
        if mine:
            pid = mine[0]["id"]
            return f"Ця угода вже відстежується: #{pid}. /my — стан, /exit {pid} — закрити."
        plan = json.loads(deal["plan"])
        pid = PaperExecutor(db).open_manual(plan, deal["key"], now, chat, float(amount) if amount else None)
        p = json.loads(storage.get_position(db, pid)["plan"])
        scaled = " (зменшено до твоєї суми)" if amount and p["scale"] < plan.get("scale", 1.0) else ""
        return (f"✅ Відстежую <b>#{pid}</b> · {_title(p)}\n"
                f"Капітал ${p['capital']:,.0f}{scaled} · гарантовано за планом "
                f"<b>{p['min_profit']:+,.2f}$</b>\n"
                f"Ціни — зі скану {deal['ts'][11:16]} UTC. Вклав іншу суму: /exit {pid}, потім "
                f"<code>/enter {anchor} СУМА</code>.\n\n/my — стан · /exit {pid} — закрити")
    m = EXIT.match(text)
    if m:
        row = storage.get_position(db, int(m.group(1)))
        if row is None or row["source"] != "manual":
            return "Немає такої твоєї угоди. /my — список."
        if row["status"] not in ("open", "pending"):
            return f"#{row['id']} уже закрита: {row['status']}."
        pnl = row["mtm"] or 0.0
        storage.update_position(db, row["id"], status="closed_manual", pnl=pnl,
                                event="closed by the owner", now=now)
        return f"Закрито #{row['id']} за поточною оцінкою: <b>{pnl:+,.2f}$</b>."
    if text.startswith("/my"):
        return status_text(db)
    return HELP


def poll(db, tg, now: datetime) -> int:
    """Read new private messages (getUpdates from the stored offset), answer the owner. Returns handled."""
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
        reply = handle(db, msg["text"], cid, now) if cid == me else "Це приватний бот."
        tg.call("sendMessage", chat_id=cid, text=reply, parse_mode="HTML", disable_web_page_preview=True)
        done += 1
    return done


def notify(db, tg, events: list[tuple[str | None, str]], now: datetime) -> None:
    """Position events to the owner; once a day (09:00 Kyiv) the status of open positions."""
    me = owner(db)
    if not tg.token or not me:
        for _, e in events:
            print(f"[bot] {e}")
        return
    for chat, e in events:
        tg.call("sendMessage", chat_id=chat or me, text=escape(e), disable_web_page_preview=True)
    day = now.astimezone(KYIV).strftime("%Y-%m-%d")
    if now.astimezone(KYIV).hour >= 9 and storage.meta_get(db, "daily_status") != day:
        storage.meta_set(db, "daily_status", day)
        if any(r["status"] in ("open", "pending") for r in storage.my_positions(db)):
            tg.call("sendMessage", chat_id=me, text="🌅 " + status_text(db), parse_mode="HTML",
                    disable_web_page_preview=True)
