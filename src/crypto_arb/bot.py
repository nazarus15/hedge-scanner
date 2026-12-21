"""The owner's private chat with the bot: notifications about the positions entered on the trade page.

Entering, changing and closing positions happens on the site (trade.html); the bot only reports:
events of each position (near the level, touched — sell the option, settled), a report on every deal
(mine, the simulation, the scanner's own tracking) at 09:00 and 21:00 Kyiv, and answers /my (all
positions) and /stats <id> (one), each with a link to the position's window.
Only the owner is served: TELEGRAM_CHAT_ID, or else the first person who writes to the bot.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from html import escape

from . import audit, storage, tracking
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


REPORT_HOURS = (9, 21)     # Kyiv: the morning and the evening report
DONE = ("touched", "not_touched", "closed", "early", "closed_manual", "unfilled")


def report_slot(now: datetime) -> str:
    """'2026-12-21 09' from 09:00 to 21:00 Kyiv, '2026-12-21 21' after; before 09:00 the evening before."""
    k = now.astimezone(KYIV)
    h = max((x for x in REPORT_HOURS if k.hour >= x), default=None)
    if h is None:
        k, h = k - timedelta(days=1), REPORT_HOURS[-1]
    return f"{k:%Y-%m-%d} {h:02d}"


def _days_left(p: dict, now: datetime) -> float:
    return (datetime.fromisoformat(p["contract"]["window_end"]) - now).total_seconds() / 86400.0


def _group(name: str, rows, now: datetime, since: datetime, links: bool, max_live: int = 8) -> list[str]:
    """One block of the report: open (now vs plan) and closed (result), the latest closes listed."""
    plans = {r["id"]: json.loads(r["plan"]) for r in rows}
    rows = [r for r in rows if r["status"] != "cancelled" and not audit.invalid(plans[r["id"]])]
    live = [r for r in rows if r["status"] in tracking.LIVE]
    done = [r for r in rows if r["status"] in DONE]
    if not live and not done:
        return []
    val = sum(tracking.total(r) or 0.0 for r in live)
    plan = sum(tracking.plan_min(plans[r["id"]]) + tracking.realized(plans[r["id"]]) for r in live)
    cap = sum(plans[r["id"]]["capital"] for r in live)
    out = [f"<b>{name}</b>", f"Відкрито <b>{len(live)}</b>"
           + (f" · вкладено ${cap:,.0f} · зараз <b>{_usd(val)}</b> · план {_usd(plan)}" if live else "")]

    def ref(r) -> str:
        t = _title(plans[r["id"]])
        return f'<a href="{site(r["id"])}">#{r["id"]} {t}</a>' if links else f"#{r['id']} {t}"

    for r in sorted(live, key=lambda r: _days_left(plans[r["id"]], now))[:max_live]:
        p = plans[r["id"]]
        out.append(f"• {ref(r)} — {_usd(tracking.total(r))} (план {_usd(tracking.plan_min(p))}) · "
                   f"{max(_days_left(p, now), 0):.1f} дн")
    if len(live) > max_live:
        out.append(f"• …і ще {len(live) - max_live}")
    if done:
        res = sum(tracking.total(r) or 0.0 for r in done)
        wins = sum((tracking.total(r) or 0.0) > 0 for r in done)
        out.append(f"Закрито <b>{len(done)}</b> · результат <b>{_usd(res)}</b> · у плюсі {wins}")
        fresh = [r for r in done if r["closed"] and datetime.fromisoformat(r["closed"]) >= since]
        for r in sorted(fresh, key=lambda r: r["closed"], reverse=True)[:6]:
            st = tracking.STATUS.get(r["status"], r["status"])
            out.append(f"  ✓ {ref(r)} — {_usd(tracking.total(r))} · {st}")
        if len(fresh) > 6:
            out.append(f"  …і ще {len(fresh) - 6} за 12 год")
    return out


def report_text(db, now: datetime) -> str:
    """Morning / evening report on every deal: the owner's, the simulation's and the scanner's tracking."""
    k = now.astimezone(KYIV)
    evening = report_slot(now).endswith(f"{REPORT_HOURS[-1]:02d}")
    since = now - timedelta(hours=12)
    blocks = [_group("📒 Мої угоди", storage.my_positions(db, 500), now, since, True),
              _group("🧪 Симуляція", storage.sim_positions(db, 2000), now, since, True),
              _group("🤖 Автотрекінг сигналів", storage.all_positions(db, 2000), now, since, False, 5)]
    from .sim import RULES_SINCE, summary  # noqa: PLC0415

    new = [r for r in storage.sim_positions(db, 2000) + storage.all_positions(db, 2000)
           if r["opened"] >= RULES_SINCE]
    s = summary(new) if new else None
    if s and blocks[1]:
        blocks[1].append(f"Після виправлень 21.12 (сим + авто): закрито {s['closed']}, в плюсі {s['wins']}, "
                         f"{_usd(s['pnl'])}; відкрито {s['open']}")
    body = "\n\n".join("\n".join(b) for b in blocks if b) or "Угод ще немає."
    head = f"{'🌙 Вечірній' if evening else '🌅 Ранковий'} звіт · {k:%d.%m %H:%M}"
    links = f'<a href="{PAGE}sim.html">Симуляція</a> · <a href="{TRADE}">Мої угоди</a>'
    text = f"<b>{head}</b>\n\n{body}\n\n{links}"
    return text if len(text) <= 4000 else text[:3990].rsplit("\n", 1)[0] + "\n…"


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
    """In parts under Telegram's 4,096 characters (a longer message is refused whole); buttons on the last."""
    text, kb = reply
    parts = split_message(text) or [""]
    for i, part in enumerate(parts):
        kw = {"reply_markup": kb} if kb and i == len(parts) - 1 else {}
        tg.call("sendMessage", chat_id=chat, text=part, parse_mode="HTML", disable_web_page_preview=True,
                **kw)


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
        try:      # one refused message must not take the others (or the report) with it
            _send(tg, chat or me, (escape(e), button(int(m.group(1))) if m else None))
        except Exception as ex:  # noqa: BLE001
            print(f"::warning::bot event: {ex}")
    slot = report_slot(now)
    if storage.meta_get(db, "report_slot") != slot:
        # the slot is marked sent only once it is sent (a failure is retried next scan, 3 times at most),
        # in parts under Telegram's 4,096 characters (a longer one is refused whole)
        same = storage.meta_get(db, "report_try_slot") == slot
        tries = int(storage.meta_get(db, "report_tries") or 0) if same else 0
        try:
            _send(tg, me, (report_text(db, now), None))
        except Exception as ex:  # noqa: BLE001
            print(f"::warning::bot report: {ex}")
            storage.meta_set(db, "report_try_slot", slot)
            storage.meta_set(db, "report_tries", str(tries + 1))
            if tries + 1 < 3:
                return
        storage.meta_set(db, "report_slot", slot)


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Parts of at most `limit` characters, cut between lines (a tag never spans lines in these texts)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:                    # one huge line: cut hard
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    return [*parts, cur] if cur else parts
