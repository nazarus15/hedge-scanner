"""Telegram bot for the manual position journal (ROADMAP 4.1). Journal writes only — it never places
orders and never talks to an exchange. Token/chat come from env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID);
only messages from TELEGRAM_CHAT_ID are answered. The token is never printed or logged.
"""

from __future__ import annotations

import logging
import os
import shlex
import sqlite3
import time
from datetime import UTC, datetime

from . import positions as P
from .notify import DISCLAIMER

log = logging.getLogger(__name__)

HELP = """Журнал позицій (лише запис того, що ви зробили вручну):
/open "Турнір" Учасник B — запланувати позицію (B = NO-шейри)
/no ID ціна_NO [шейри] — NO куплено на Polymarket
/bet ID раунд тікер ціна [ставка] — ставка на матч на Kalshi (ставка за замовчуванням = весь банк)
/result ID won|lost [final] — результат матчу фаворита (final = це був фінал)
/close ID NO_bid — закрито достроково (NO продано за bid)
/status [ID [NO_bid]] — відкриті позиції / одна позиція з P&L «закрити зараз»
/help — ця довідка"""

USAGE = {
    "/open": '/open "Турнір" Учасник B',
    "/no": "/no ID ціна_NO [шейри]",
    "/bet": "/bet ID раунд тікер ціна [ставка]",
    "/result": "/result ID won|lost [final]",
    "/close": "/close ID NO_bid",
}


def _num(s: str) -> float:
    try:
        return float(s.replace(",", "."))
    except ValueError:
        raise ValueError(f"не число: {s!r}") from None


def _fmt(pos: P.Position, no_bid: float | None = None) -> str:
    st = pos.state + (f"({pos.round_no})" if pos.state == "rolling" else "")
    parts = [f"#{pos.id} {pos.tournament} · {pos.participant}: {st}"]
    if pos.no_shares is not None:
        parts.append(f"B={pos.no_shares:,.0f}, NO {pos.no_price:.3f}, банк ${pos.bank:,.2f}")
    elif pos.budget is not None:
        parts.append(f"план B={pos.budget:,.0f}")
    if pos.pending_bet:
        parts.append("ставка в грі")
    if pos.pnl is not None:
        parts.append(f"P&L ${pos.pnl:+,.2f}")
    elif no_bid is not None and pos.bank is not None and not pos.pending_bet:
        pnl_now = P.close_now_pnl(pos.bank, pos.no_shares, no_bid)
        parts.append(f"закрити зараз @ {no_bid:.3f}: ${pnl_now:+,.2f}")
    return " · ".join(parts)


def _dispatch(cmd: str, args: list[str], con: sqlite3.Connection, now: datetime) -> str:  # noqa: PLR0911
    if cmd in ("/help", "/start"):
        return HELP
    if cmd == "/status":
        if args:
            pos = P.get_position(con, int(args[0]))
            return _fmt(pos, _num(args[1]) if len(args) > 1 else None)
        rows = P.list_positions(con)
        return "\n".join(_fmt(p) for p in rows) if rows else "Немає відкритих позицій."
    if cmd not in USAGE:
        return "Невідома команда. /help — список команд."
    n_min = {"/open": 3, "/no": 2, "/bet": 4, "/result": 2, "/close": 2}[cmd]
    if len(args) < n_min:
        return f"Формат: {USAGE[cmd]}"
    if cmd == "/open":
        pid = P.open_position(con, args[0], args[1], _num(args[2]), now=now)
        return f"Заплановано позицію #{pid}.\n" + _fmt(P.get_position(con, pid))
    pid = int(args[0])
    if cmd == "/no":
        P.record_no_buy(con, pid, _num(args[1]), _num(args[2]) if len(args) > 2 else None, now=now)
    elif cmd == "/bet":
        stake = _num(args[4]) if len(args) > 4 else P.current_bank(con, pid)
        P.record_bet(con, pid, int(args[1]), args[2], _num(args[3]), stake, now=now)
        return f"Записано ставку ${stake:,.2f}.\n" + _fmt(P.get_position(con, pid))
    elif cmd == "/result":
        final = len(args) > 2 and args[2].lower() == "final"
        P.record_result(con, pid, args[1].lower(), now=now, final=final)
    elif cmd == "/close":
        P.close_early(con, pid, _num(args[1]), now=now)
    return "Записано.\n" + _fmt(P.get_position(con, pid))


def handle_command(text: str, con: sqlite3.Connection, now: datetime | None = None) -> str:
    """Pure command handler: parse `text`, update the journal, return the reply (always ends with the
    disclaimer). Errors are returned as text, never raised."""
    now = now or datetime.now(UTC)
    try:
        parts = shlex.split(text.strip())
    except ValueError:
        parts = text.strip().split()
    if not parts or not parts[0].startswith("/"):
        body = "Невідома команда. /help — список команд."
    else:
        cmd = parts[0].split("@", 1)[0].lower()
        try:
            body = _dispatch(cmd, parts[1:], con, now)
        except ValueError as e:  # includes IllegalTransition and bad numbers
            con.rollback()
            body = f"Помилка: {e}"
    return f"{body}\n{DISCLAIMER}"


def process_updates(updates: list[dict], con: sqlite3.Connection, chat_id: str | int,
                    now: datetime | None = None) -> tuple[list[tuple[int, str]], int | None]:
    """Handle a getUpdates batch. Returns (replies as (chat_id, text), next offset or None).
    Messages from any chat other than `chat_id` are ignored."""
    replies: list[tuple[int, str]] = []
    offset = None
    for u in updates:
        offset = u["update_id"] + 1
        msg = u.get("message")
        if not msg or "text" not in msg:
            continue
        chat = msg.get("chat", {}).get("id")
        if str(chat) != str(chat_id):
            continue
        replies.append((chat, handle_command(msg["text"], con, now)))
    return replies, offset


def run_bot(con: sqlite3.Connection, poll_timeout: int = 50) -> None:
    """Long-poll getUpdates forever and answer the owner's commands. Requires TELEGRAM_BOT_TOKEN and
    TELEGRAM_CHAT_ID in env."""
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in the environment")
    import httpx  # noqa: PLC0415

    base = f"https://api.telegram.org/bot{token}"
    offset: int | None = None
    with httpx.Client(timeout=poll_timeout + 10) as client:
        while True:
            try:
                params = {"timeout": poll_timeout, "allowed_updates": '["message"]'}
                if offset is not None:
                    params["offset"] = offset
                r = client.get(f"{base}/getUpdates", params=params)
                r.raise_for_status()
                replies, new_offset = process_updates(r.json().get("result", []), con, chat_id)
                offset = new_offset if new_offset is not None else offset
                for chat, text in replies:
                    client.post(f"{base}/sendMessage", json={"chat_id": chat, "text": text,
                                                             "disable_web_page_preview": True})
            except httpx.HTTPError as e:
                # never log the exception text: httpx includes the URL, which contains the token
                log.warning("telegram poll failed: %s", type(e).__name__)
                time.sleep(5)
