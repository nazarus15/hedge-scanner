"""Telegram alerts. Token/chat id come from env (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).

De-duplication (ROADMAP 1.8), state in SQLite table `alerts`:
- alert only when the verdict for (tournament, participant) differs from the last alerted one
  (the first verdict ever seen counts as a change);
- never repeat the same (tournament, participant, verdict) within 24 h, even if the verdict flapped.
Which verdicts are worth sending (e.g. only 🟢/🟡) is the caller's choice.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta

from .models import Signal

DISCLAIMER = "Скринінг, не торговий сигнал. Рішення і виконання — вручну."
DEDUP_WINDOW = timedelta(hours=24)


def _utc_iso(dt: datetime) -> str:
    """UTC ISO string (naive = UTC) so stored timestamps compare correctly as text."""
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt.isoformat()


def _alert_participant(signal: Signal) -> str:
    """Arbitrage alerts are tracked apart from the strategy verdict of the same participant,
    otherwise 🟢 and 💰 would keep replacing each other and re-alert on every scan."""
    return f"{signal.participant} [arb]" if signal.p_source == "arbitrage" else signal.participant


def should_alert(con: sqlite3.Connection, signal: Signal, now: datetime) -> bool:
    who = _alert_participant(signal)
    last = con.execute(
        "SELECT verdict FROM alerts WHERE tournament=? AND participant=? ORDER BY ts DESC, id DESC LIMIT 1",
        (signal.tournament, who),
    ).fetchone()
    if last is not None and last[0] == signal.verdict:
        return False
    dup = con.execute(
        "SELECT 1 FROM alerts WHERE tournament=? AND participant=? AND verdict=? AND ts > ? LIMIT 1",
        (signal.tournament, who, signal.verdict, _utc_iso(now - DEDUP_WINDOW)),
    ).fetchone()
    return dup is None


def record_alert(con: sqlite3.Connection, signal: Signal, now: datetime) -> None:
    con.execute("INSERT INTO alerts (tournament, participant, verdict, ts) VALUES (?,?,?,?)",
                (signal.tournament, _alert_participant(signal), signal.verdict, _utc_iso(now)))
    con.commit()


def format_signal(s: Signal) -> str:
    def pct(x, digits=1):
        return "—" if x is None else f"{x:+.{digits}%}"

    lines = [
        f"{s.verdict} · {s.tournament}",
        f"{s.participant}: YES PM {s.yes_pm_bid:.3f}, NO {1 - s.yes_pm_bid:.3f}, n={s.matches_left}",
        f"p={'—' if s.p_title is None else f'{s.p_title:.1%}'} ({s.p_source})",
        f"переоцінка {'—' if s.overvaluation is None else f'{s.overvaluation:.3f}'} "
        f"vs потрібна {s.required:.3f}",
        f"ROI якщо виграє {pct(s.roi_if_wins)} · EV {pct(s.ev)}",
    ]
    if s.max_budget is not None:
        lines.append(f"Макс. бюджет NO: {s.max_budget:,.0f} шейрів (прослизання ≤ 1¢)")
    if s.ev_per_day is not None:
        line = f"EV/день {pct(s.ev_per_day, 3)}"
        if s.days_locked is not None:
            line += f" · блокування {s.days_locked:.0f} дн."
        lines.append(line)
    if s.notes:
        lines.append("⚠️ " + "; ".join(s.notes))
    if s.url:
        lines.append(s.url)
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def send_telegram(text: str) -> bool:
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print(text)
        return False
    import httpx  # noqa: PLC0415

    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                       json={"chat_id": chat, "text": text, "disable_web_page_preview": True}, timeout=15)
    except httpx.HTTPError as e:
        # a network error must not stop the scan, and its text may hold the URL with the bot token: type only
        print(f"::warning::telegram: {type(e).__name__}")
        return False
    return r.is_success
