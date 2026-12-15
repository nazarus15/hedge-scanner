"""The owner's private chat with the bot: "I entered this deal" -> tracking and managing that position.

Buttons "✅ Я зайшов" on the page and in the channel open https://t.me/<bot>?start=e_<anchor>; the page's
"Мої угоди" has buttons for the stats (s_<id>) and closing (x_<id>). Each scan (every 5 min) reads the
messages and button presses with getUpdates and answers. Under every position message there are buttons:
📊 stats · ✏️ amount · 🔗 page · ✖ close (with a confirmation). Commands (private chat only):
  /enter d-xxxxxxxx [amount $]   track a deal (scaled to the amount you put in)
  /my                            open positions: now vs plan, totals
  /stats <id>                    one position: path, best/worst, each leg, distance to the level
  /amount <id> <$>               the amount you really put in (re-scales the plan)
  /note <id> <text>              a note in the position's history
  /exit <id> [P&L $]             close: at the current estimate, or at the result you really got
Only the owner is served: TELEGRAM_CHAT_ID, or else the first person who writes to the bot.
Simulation and tracking only — nothing here trades.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from html import escape

from . import storage, tracking
from .alerts import PAGE
from .channel import KYIV
from .execution import PaperExecutor, scale_plan

ENTER = re.compile(r"^/(?:start\s+e_|enter\s+)(d-[0-9a-f]{8})(?:[_\s]+\$?([\d.]+))?\s*$")
STATS = re.compile(r"^/(?:start\s+s_|stats\s+#?)(\d+)\s*$")
CLOSE_ASK = re.compile(r"^/start\s+x_(\d+)\s*$")
EXIT = re.compile(r"^/exit\s+#?(\d+)(?:\s+\$?([-+]?[\d.]+))?\s*$")
AMOUNT = re.compile(r"^/amount\s+#?(\d+)\s+\$?([\d.]+)\s*$")
NOTE = re.compile(r"^/note\s+#?(\d+)\s+(.+)$", re.S)
HELP = (
    "Я веду угоди, в які ти зайшов.\n\n"
    "• <b>✅ Я зайшов</b> біля угоди на сайті чи в каналі — почну вести її за цінами скану.\n"
    "• Під кожною угодою кнопки: 📊 статистика · ✏️ сума · 🔗 на сайті · ✖ закрити.\n\n"
    "Команди:\n"
    "<code>/enter d-xxxxxxxx 500</code> — зайшов на іншу суму\n"
    "/my — усі угоди і разом\n"
    "<code>/stats 12</code> — детально по #12\n"
    "<code>/amount 12 350</code> — реально вклав $350\n"
    "<code>/note 12 продав пут по 410</code> — нотатка\n"
    "<code>/exit 12</code> — закрити за оцінкою · <code>/exit 12 9.80</code> — з фактичним P&amp;L\n\n"
    "Сповіщу, коли ціна підійде до рівня, коли торкнеться (продати опціон) і про розрахунок.\n"
    "Команди й кнопки обробляються зі сканом — до 5 хв."
)


def enter_url(db) -> str | None:
    """Deep-link base for "I entered" buttons, or None until the bot's name is known."""
    name = storage.meta_get(db, "bot_username")
    return f"https://t.me/{name}?start=e_" if name else None


def _title(p: dict) -> str:
    c = p["contract"]
    arrow = "↓" if c["kind"] == "touch_down" else "↑"
    return f"{escape(p['coin'])} {arrow}{c['level']:,.6g} · до {c['window_end'][8:10]}.{c['window_end'][5:7]}"


def _usd(x: float | None) -> str:
    return "—" if x is None else f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.2%}"


def site(pid: int) -> str:
    return f"{PAGE}#m-{pid}"


def keyboard(pid: int, live: bool = True) -> dict:
    """Buttons under a position message."""
    rows = [
        [{"text": "📊 Статистика", "callback_data": f"s:{pid}"}, {"text": "🔗 На сайті", "url": site(pid)}]
    ]
    if live:
        rows.append(
            [
                {"text": "✏️ Сума", "callback_data": f"a:{pid}"},
                {"text": "✖ Закрити", "callback_data": f"x:{pid}"},
            ]
        )
    return {"inline_keyboard": rows}


def _line(row) -> str:
    p = json.loads(row["plan"])
    plan = tracking.plan_min(p)
    cap = p["capital"]
    if row["status"] in tracking.LIVE:
        now = row["mtm"]
        pct = _pct(now / cap if now is not None and cap else None)
        state = f"зараз <b>{_usd(now)}</b> ({pct}) · план {_usd(plan)}"
    else:
        state = (
            f"результат <b>{_usd(row['pnl'] or 0)}</b> · {tracking.STATUS.get(row['status'], row['status'])}"
        )
    return f'<b>#{row["id"]}</b> <a href="{site(row["id"])}">{_title(p)}</a> · ${cap:,.0f}\n   {state}'


def status_text(db) -> str:
    rows = storage.my_positions(db)
    live = [r for r in rows if r["status"] in tracking.LIVE]
    if not live:
        return "Відкритих угод немає. Натисни «✅ Я зайшов» біля угоди на сайті."
    t = tracking.summary(rows, datetime.now().astimezone())
    body = "\n".join(_line(r) for r in live)
    done = f"\nЗакрито {t['closed']}: {_usd(t['realized'])}, у плюсі {t['wins']}" if t["closed"] else ""
    return (
        f"📒 <b>Мої угоди</b> · {t['open']} відкрито\n\n{body}\n\n"
        f"Вкладено ${t['capital']:,.0f} · зараз <b>{_usd(t['now'])}</b> · план {_usd(t['plan'])}{done}\n"
        "/stats N — детально"
    )


def stats_text(db, pid: int, now: datetime) -> str | None:
    row = storage.get_position(db, pid)
    if row is None or row["source"] != "manual":
        return None
    st = tracking.stats(row, storage.get_marks(db, pid), now)
    p = st["plan"]
    lines = [
        f"📊 <b>#{pid}</b> {_title(p)}",
        f"{escape(p['contract']['title'])}",
        "",
        f"Статус: <b>{st['status_ua']}</b> · {st['held_days']:.1f} дн"
        + (f" · лишилось {st['left_days']:.1f} дн ({st['elapsed']:.0%} строку минуло)" if st["live"] else ""),
        f"Капітал <b>${st['capital']:,.2f}</b> · план <b>{_usd(st['plan_min'])}</b> ({st['plan_pct']:.2%})",
        f"{'Зараз' if st['live'] else 'Результат'} <b>{_usd(st['value'])}</b> ({_pct(st['value_pct'])})"
        + (f" · {st['of_plan']:.0%} плану" if st["of_plan"] is not None else ""),
    ]
    if st["best"] is not None:
        lines.append(f"Найкраще {_usd(st['best'])} · найгірше {_usd(st['worst'])} · замірів {st['marks']}")
    if st["spot"]:
        lines.append(
            f"{escape(p['coin'])} {st['spot']:,.6g} · до рівня {st['level']:,.6g}: <b>{st['dist']:.1%}</b>"
            + (f" · H* {st['recovery']:,.6g}" if st["recovery"] else "")
        )
    lines += ["", "<b>Ноги</b> (вхід → зараз):"]
    for lg in st["legs"]:
        now_px = "—" if lg["now"] is None else f"{lg['now']:,.4g}"
        lines.append(
            f"• {escape(lg['name'])}: {lg['entry']:,.4g} → {now_px}"
            + (f" ({_usd(lg['change'])})" if lg["change"] is not None else "")
        )
    if st["events"]:
        lines += ["", "<b>Історія</b>:"] + [
            f"• {e['ts'][5:16].replace('T', ' ')} {escape(e['event'])}" for e in st["events"][-6:]
        ]
    return "\n".join(lines)


def owner(db) -> str | None:
    env = os.getenv("TELEGRAM_CHAT_ID") or ""
    # a person's chat id is positive; a group or channel there is not the owner
    return env if env.lstrip().isdigit() else storage.meta_get(db, "owner_chat")


Reply = tuple[str, dict | None]


def _mine(db, pid: int):
    row = storage.get_position(db, pid)
    return row if row is not None and row["source"] == "manual" else None


def _close(db, pid: int, now: datetime, pnl: float | None = None) -> str:
    row = _mine(db, pid)
    if row is None:
        return "Немає такої твоєї угоди. /my — список."
    if row["status"] not in tracking.LIVE:
        return f"#{pid} уже закрита: {tracking.STATUS.get(row['status'], row['status'])}."
    real = pnl is not None
    pnl = pnl if real else (row["mtm"] or 0.0)
    storage.update_position(
        db,
        pid,
        status="closed_manual",
        pnl=pnl,
        now=now,
        event=f"closed by the owner, {'actual' if real else 'estimated'} P&L {pnl:+.2f}",
    )
    return f"Закрито <b>#{pid}</b> {'з фактичним' if real else 'за поточною оцінкою'}: <b>{_usd(pnl)}</b>."


def handle(db, text: str, chat: str, now: datetime) -> Reply:  # noqa: PLR0911
    """Reply (HTML, buttons) to one command of the owner."""
    text = text.strip()
    m = ENTER.match(text)
    if m:
        anchor, amount = m.group(1), m.group(2)
        deal = storage.get_deal(db, anchor)
        if deal is None:
            return f"Угоду {anchor} не знайдено: її не було на сайті останні 48 год.", None
        mine = [
            r for r in storage.my_positions(db) if r["key"] == deal["key"] and r["status"] in tracking.LIVE
        ]
        if mine:
            pid = mine[0]["id"]
            return f"Ця угода вже ведеться: <b>#{pid}</b>.", keyboard(pid)
        plan = json.loads(deal["plan"])
        pid = PaperExecutor(db).open_manual(plan, deal["key"], now, chat, float(amount) if amount else None)
        p = json.loads(storage.get_position(db, pid)["plan"])
        return (
            f"✅ Веду <b>#{pid}</b> · {_title(p)}\n"
            f"Капітал <b>${p['capital']:,.0f}</b> · за планом <b>{_usd(tracking.plan_min(p))}</b> "
            f"({tracking.plan_min(p) / p['capital']:.2%})\n"
            f"Ціни входу — зі скану {deal['ts'][11:16]} UTC.\n"
            f"Вклав іншу суму — «✏️ Сума»."
        ), keyboard(pid)
    m = STATS.match(text)
    if m:
        pid = int(m.group(1))
        t = stats_text(db, pid, now)
        if t is None:
            return "Немає такої твоєї угоди. /my — список.", None
        return t, keyboard(pid, _mine(db, pid)["status"] in tracking.LIVE)
    m = re.match(r"^/start\s+a_(\d+)\s*$", text)
    if m:
        return press(db, f"a:{m.group(1)}", now)
    m = CLOSE_ASK.match(text)
    if m:
        return confirm(db, int(m.group(1)))
    m = EXIT.match(text)
    if m:
        pid = int(m.group(1))
        return _close(db, pid, now, float(m.group(2)) if m.group(2) else None), keyboard(pid, live=False)
    m = AMOUNT.match(text)
    if m:
        pid, amount = int(m.group(1)), float(m.group(2))
        row = _mine(db, pid)
        if row is None or row["status"] not in tracking.LIVE or amount <= 0:
            return "Немає такої відкритої угоди. /my — список.", None
        p = json.loads(row["plan"])
        new = scale_plan(p, amount, up=True) | {"filled": p["filled"]}
        storage.rescale_position(db, pid, new, now, f"amount ${p['capital']:,.2f} -> ${amount:,.2f}")
        if row["mtm"] is not None:
            storage.update_position(db, pid, mtm=row["mtm"] * new["scale"] / p.get("scale", 1.0), now=now)
        return (
            f"✏️ #{pid}: капітал <b>${new['capital']:,.2f}</b>, план {_usd(tracking.plan_min(new))}.",
            keyboard(pid),
        )
    m = NOTE.match(text)
    if m:
        pid = int(m.group(1))
        if _mine(db, pid) is None:
            return "Немає такої твоєї угоди. /my — список.", None
        storage.update_position(db, pid, event="📝 " + m.group(2).strip()[:300], now=now)
        return f"📝 Додано до історії #{pid}.", keyboard(pid)
    if text.startswith("/my"):
        rows = [r for r in storage.my_positions(db) if r["status"] in tracking.LIVE]
        kb = (
            {
                "inline_keyboard": [
                    [
                        {"text": f"📊 #{r['id']}", "callback_data": f"s:{r['id']}"},
                        {"text": f"✖ #{r['id']}", "callback_data": f"x:{r['id']}"},
                    ]
                    for r in rows[:10]
                ]
            }
            if rows
            else None
        )
        return status_text(db), kb
    return HELP, None


def confirm(db, pid: int) -> Reply:
    row = _mine(db, pid)
    if row is None or row["status"] not in tracking.LIVE:
        return "Немає такої відкритої угоди. /my — список.", None
    return (
        f"Закрити <b>#{pid}</b> за поточною оцінкою <b>{_usd(row['mtm'])}</b>?\n"
        f"Знаєш точний результат — напиши <code>/exit {pid} P&amp;L</code>.",
        {
            "inline_keyboard": [
                [
                    {"text": "✖ Так, закрити", "callback_data": f"y:{pid}"},
                    {"text": "Ні", "callback_data": f"s:{pid}"},
                ]
            ]
        },
    )


def press(db, data: str, now: datetime) -> Reply:
    """A button under a message: s stats, a amount, x close (ask), y close (confirmed)."""
    kind, _, num = data.partition(":")
    if not num.isdigit():
        return HELP, None
    pid = int(num)
    if kind == "s":
        return handle(db, f"/stats {pid}", "", now)
    if kind == "x":
        return confirm(db, pid)
    if kind == "y":
        return _close(db, pid, now), keyboard(pid, live=False)
    if kind == "a":
        return (f"Скільки реально вклав у #{pid}? Напиши: <code>/amount {pid} 350</code>", None)
    return HELP, None


def _send(tg, chat: str, reply: Reply) -> None:
    text, kb = reply
    kw = {"reply_markup": kb} if kb else {}
    tg.call("sendMessage", chat_id=chat, text=text, parse_mode="HTML", disable_web_page_preview=True, **kw)


def poll(db, tg, now: datetime) -> int:
    """Read new private messages and button presses (getUpdates from the stored offset); answer the owner."""
    if not tg.token:
        return 0
    if not storage.meta_get(db, "bot_username"):
        try:
            storage.meta_set(db, "bot_username", tg.call("getMe")["username"])
        except Exception as e:  # noqa: BLE001
            print(f"::warning::getMe: {e}")
    off = int(storage.meta_get(db, "tg_offset") or 0)
    ups = tg.call("getUpdates", offset=off + 1, allowed_updates=["message", "callback_query"], timeout=0)
    done = 0
    for u in ups:
        storage.meta_set(db, "tg_offset", str(u["update_id"]))
        cq = u.get("callback_query")
        msg = (cq or {}).get("message") or u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private" or not (cq or msg.get("text")):
            continue
        cid = str(chat["id"])
        me = owner(db)
        if me is None:
            storage.meta_set(db, "owner_chat", cid)
            me = cid
        if cq:
            try:
                tg.call("answerCallbackQuery", callback_query_id=cq["id"])
            except Exception:  # noqa: BLE001, S110 - a press answered late (next scan) may have expired
                pass
        if cid != me:
            reply: Reply = ("Це приватний бот.", None)
        elif cq:
            reply = press(db, cq.get("data") or "", now)
        else:
            reply = handle(db, msg["text"], cid, now)
        _send(tg, cid, reply)
        done += 1
    return done


def notify(db, tg, events: list[tuple[str | None, str]], now: datetime) -> None:
    """Position events to the owner (with the position's buttons); once a day (09:00 Kyiv) the status."""
    me = owner(db)
    if not tg.token or not me:
        for _, e in events:
            print(f"[bot] {e}")
        return
    for chat, e in events:
        m = re.search(r"#(\d+)", e)
        _send(tg, chat or me, (escape(e), keyboard(int(m.group(1))) if m else None))
    day = now.astimezone(KYIV).strftime("%Y-%m-%d")
    if now.astimezone(KYIV).hour >= 9 and storage.meta_get(db, "daily_status") != day:
        storage.meta_set(db, "daily_status", day)
        if any(r["status"] in tracking.LIVE for r in storage.my_positions(db)):
            _send(tg, me, ("🌅 " + status_text(db), None))
