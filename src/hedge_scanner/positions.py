"""Manual position journal (ROADMAP 4.1/4.2). The tool NEVER places orders: every row here is
something Nazar already did by hand on Polymarket / Kalshi and typed in.

State machine (every transition is stored in `position_events` with a timestamp):

    planned → no_bought → rolling(k) → won | lost | closed_early
    planned → closed_early            (plan cancelled, P&L 0)
    no_bought → lost | won | closed_early

Money (same as the 'Калькулятор' sheet; B = number of NO shares bought, q = NO price):
- start bank W = B − B·q; each match bet pays stake / price_with_fee(price) if won;
- favourite out (lost): P&L = bank + B − B (NO pays $1/share) → 0 when the whole bank was rolled;
- title won: P&L = bank − B (NO expires worthless);
- close now: P&L = bank + B × NO_bid − B.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .notify import DISCLAIMER
from .pricing import price_with_fee

TERMINAL = frozenset({"won", "lost", "closed_early"})
OPEN_STATES = ("planned", "no_bought", "rolling")
EPS = 1e-9


class IllegalTransition(ValueError):
    """Action not allowed in the position's current state."""


@dataclass
class Position:
    id: int
    tournament: str
    participant: str
    state: str
    budget: float | None
    no_shares: float | None
    no_price: float | None
    opened_at: str | None
    closed_at: str | None
    pnl: float | None
    round_no: int          # last round a bet was placed on (0 = none yet)
    bank: float | None     # current bank (None before NO is bought)
    pending_bet: bool


def _ts(now: datetime | None) -> str:
    now = now or datetime.now(UTC)
    return (now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)).isoformat()


def _bets(con: sqlite3.Connection, pid: int) -> list[tuple]:
    return con.execute("SELECT id, round_no, price, stake, result FROM bets WHERE position_id=? ORDER BY id",
                       (pid,)).fetchall()


def _bank(no_shares: float | None, no_price: float | None, bets: list[tuple]) -> float | None:
    if no_shares is None or no_price is None:
        return None
    bank = no_shares * (1.0 - no_price)
    for _, _, price, stake, result in bets:
        bank -= stake                     # pending stakes are committed, not available
        if result == "won":
            bank += stake / price_with_fee(price)
    return bank


def get_position(con: sqlite3.Connection, pid: int) -> Position:
    row = con.execute("SELECT id, tournament, participant, state, budget, no_shares, no_price, opened_at, "
                      "closed_at, pnl FROM positions WHERE id=?", (pid,)).fetchone()
    if row is None:
        raise ValueError(f"позицію #{pid} не знайдено")
    bets = _bets(con, pid)
    return Position(*row, round_no=max((b[1] for b in bets), default=0),
                    bank=_bank(row[5], row[6], bets), pending_bet=any(b[4] == "pending" for b in bets))


def list_positions(con: sqlite3.Connection, open_only: bool = True) -> list[Position]:
    q = "SELECT id FROM positions"
    if open_only:
        q += f" WHERE state IN ({','.join('?' * len(OPEN_STATES))})"
    ids = [r[0] for r in con.execute(q + " ORDER BY id", OPEN_STATES if open_only else ())]
    return [get_position(con, i) for i in ids]


def open_tournaments(con: sqlite3.Connection) -> set[str]:
    """Tournament names with a non-terminal position (feeds scheduler.tournaments_in_window)."""
    return {p.tournament for p in list_positions(con)}


def _event(con, pos: Position, action: str, to_state: str, now, *, round_no=None, pnl=None,
           **details) -> None:
    after = get_position(con, pos.id)
    con.execute(
        "INSERT INTO position_events (position_id, ts, action, from_state, to_state, round_no, bank, pnl, "
        "details) VALUES (?,?,?,?,?,?,?,?,?)",
        (pos.id, _ts(now), action, pos.state if action != "open" else None, to_state, round_no, after.bank,
         pnl, json.dumps(details, ensure_ascii=False)),
    )


def _require(pos: Position, allowed: tuple[str, ...], action: str) -> None:
    if pos.state not in allowed:
        raise IllegalTransition(f"{action}: неможливо зі стану {pos.state} (позиція #{pos.id})")


def _set_state(con, pid: int, state: str, now=None, pnl: float | None = None) -> None:
    if state in TERMINAL:
        con.execute("UPDATE positions SET state=?, closed_at=?, pnl=? WHERE id=?",
                    (state, _ts(now), pnl, pid))
    else:
        con.execute("UPDATE positions SET state=? WHERE id=?", (state, pid))


def open_position(con: sqlite3.Connection, tournament: str, participant: str, budget: float,
                  *, now: datetime | None = None, signal_id: int | None = None) -> int:
    """Create a planned position. `budget` = planned B (NO shares)."""
    if budget <= 0:
        raise ValueError("бюджет має бути > 0")
    cur = con.execute("INSERT INTO positions (signal_id, state, budget, opened_at, tournament, participant) "
                      "VALUES (?,?,?,?,?,?)",
                      (signal_id, "planned", budget, _ts(now), tournament, participant))
    pid = cur.lastrowid
    _event(con, get_position(con, pid), "open", "planned", now, budget=budget)
    con.commit()
    return pid


def record_no_buy(con: sqlite3.Connection, pid: int, no_price: float, no_shares: float | None = None,
                  now: datetime | None = None) -> None:
    """NO bought by hand on Polymarket at `no_price` for `no_shares` (default: planned budget)."""
    pos = get_position(con, pid)
    _require(pos, ("planned",), "купівля NO")
    shares = pos.budget if no_shares is None else no_shares
    if not 0 < no_price < 1 or shares is None or shares <= 0:
        raise ValueError("ціна NO має бути в (0, 1), кількість шейрів > 0")
    con.execute("UPDATE positions SET no_price=?, no_shares=? WHERE id=?", (no_price, shares, pid))
    _set_state(con, pid, "no_bought")
    _event(con, pos, "no_buy", "no_bought", now, no_price=no_price, no_shares=shares)
    con.commit()


def record_bet(con: sqlite3.Connection, pid: int, round_no: int, kalshi_ticker: str, price: float,  # noqa: PLR0917
               stake: float, *, now: datetime | None = None) -> None:
    """Match bet placed by hand on Kalshi: YES `price` (fee added via pricing), `stake` in USD."""
    pos = get_position(con, pid)
    _require(pos, ("no_bought", "rolling"), "ставка")
    if pos.pending_bet:
        raise IllegalTransition(f"позиція #{pid}: спершу внесіть результат попередньої ставки")
    if round_no <= pos.round_no:
        raise ValueError(f"раунд має бути > {pos.round_no}")
    if not 0 < price < 1:
        raise ValueError("ціна має бути в (0, 1)")
    if not 0 < stake <= pos.bank + EPS:
        raise ValueError(f"ставка має бути в (0, {pos.bank:.2f}] — поточний банк")
    con.execute("INSERT INTO bets (position_id, round_no, kalshi_ticker, price, stake, result, ts) "
                "VALUES (?,?,?,?,?,?,?)", (pid, round_no, kalshi_ticker, price, stake, "pending", _ts(now)))
    _set_state(con, pid, "rolling")
    _event(con, pos, "bet", "rolling", now, round_no=round_no, ticker=kalshi_ticker, price=price, stake=stake)
    con.commit()


def record_result(con: sqlite3.Connection, pid: int, result: str, *, now: datetime | None = None,
                  final: bool = False) -> None:
    """Result of the favourite's match. 'lost' ends the position (favourite out).
    'won' settles the pending bet; with final=True it was the final → position won."""
    if result not in ("won", "lost"):
        raise ValueError("результат: won або lost")
    pos = get_position(con, pid)
    _require(pos, ("no_bought", "rolling"), "результат")
    if result == "won" and not pos.pending_bet and not final:
        raise IllegalTransition(f"позиція #{pid}: немає відкритої ставки")
    if pos.pending_bet:
        con.execute("UPDATE bets SET result=? WHERE position_id=? AND result='pending'", (result, pid))
    bank = get_position(con, pid).bank
    B = pos.no_shares  # noqa: N806
    if result == "lost":
        new_state, pnl = "lost", bank + B - B
    elif final:
        new_state, pnl = "won", bank - B
    else:
        new_state, pnl = pos.state, None
    _set_state(con, pid, new_state, now, pnl)
    _event(con, pos, "result", new_state, now, round_no=pos.round_no or None, pnl=pnl, result=result,
           final=final)
    con.commit()


def close_now_pnl(bank: float, no_shares: float, no_bid: float) -> float:
    """'Закрити зараз' (sheet 'Калькулятор', B26): bank + B × NO bid − B."""
    return bank + no_shares * no_bid - no_shares


def current_bank(con: sqlite3.Connection, pid: int) -> float:
    bank = get_position(con, pid).bank
    if bank is None:
        raise IllegalTransition(f"позиція #{pid}: NO ще не куплено")
    return bank


def pnl_close_now(con: sqlite3.Connection, pid: int, no_bid: float) -> float:
    pos = get_position(con, pid)
    if pos.pending_bet:
        # the stake is out of the bank until the match settles; valuing it at 0 would show a fake loss
        raise ValueError(f"позиція #{pid}: ставка на матч ще не розрахована — "
                         "P&L «закрити зараз» недоступний")
    return close_now_pnl(current_bank(con, pid), pos.no_shares, no_bid)


def close_early(con: sqlite3.Connection, pid: int, no_bid_now: float, now: datetime | None = None) -> None:
    """Position closed by hand (NO sold at `no_bid_now`). From 'planned' it just cancels the plan (P&L 0)."""
    pos = get_position(con, pid)
    _require(pos, OPEN_STATES, "закриття")
    if pos.pending_bet:
        raise IllegalTransition(f"позиція #{pid}: ставка на матч ще не розрахована — спершу /result")
    if not 0 <= no_bid_now <= 1:
        raise ValueError("NO bid має бути в [0, 1]")
    pnl = 0.0 if pos.state == "planned" else close_now_pnl(pos.bank, pos.no_shares, no_bid_now)
    _set_state(con, pid, "closed_early", now, pnl)
    _event(con, pos, "close", "closed_early", now, pnl=pnl, no_bid=no_bid_now)
    con.commit()


# --- reminders -------------------------------------------------------------------------------

def _last_sunday_0100_utc(year: int, month: int) -> datetime:
    d = datetime(year, month + 1, 1, 1, 0, tzinfo=UTC) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - 6) % 7)


def _kyiv_offset_fallback(dt: datetime) -> timedelta:
    """EU DST rule (Kyiv = UTC+2, +3 from last Sun of March to last Sun of October, 01:00 UTC).
    Used only when the IANA tz database is unavailable (e.g. Windows without `tzdata`)."""
    dt = dt.astimezone(UTC)
    summer = _last_sunday_0100_utc(dt.year, 3) <= dt < _last_sunday_0100_utc(dt.year, 10)
    return timedelta(hours=3 if summer else 2)


def to_kyiv(dt: datetime) -> datetime:
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    try:
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        return dt.astimezone(ZoneInfo("Europe/Kyiv"))
    except Exception:  # ZoneInfoNotFoundError
        return (dt.astimezone(UTC) + _kyiv_offset_fallback(dt)).replace(tzinfo=None)


def reminder_text(position: Position, next_match) -> str:
    """Ukrainian roll-over reminder. `next_match`: MatchMarket or dict with `opponent`, `starts_at`."""
    get = next_match.get if isinstance(next_match, dict) else lambda k: getattr(next_match, k, None)
    opponent, starts = get("opponent") or "суперник TBD", get("starts_at")
    when = "(час уточнюється)"
    if starts is not None:
        local = to_kyiv(starts)
        when = f"о {local:%H:%M} (Київ), {local:%d.%m}"
    bank = position.bank if position.bank is not None else 0.0
    return "\n".join([
        f"⏰ {position.tournament} · позиція #{position.id}",
        f"Перекатати банк ${bank:,.2f} на матч {position.participant} — {opponent} {when}",
        DISCLAIMER,
    ])
