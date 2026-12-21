from datetime import UTC, datetime, timedelta

import httpx
import pytest

from hedge_scanner import notify, storage
from hedge_scanner.models import Signal
from hedge_scanner.notify import DISCLAIMER, format_signal, record_alert, should_alert

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


def _sig(verdict="🟢 Кандидат", participant="Georgia", **kw):
    return Signal(tournament="CFP 2026", participant=participant, matches_left=3, yes_pm_bid=0.199,
                  p_title=0.155, p_source="kalshi_devig", overvaluation=1.284, required=1.08,
                  roi_if_wins=0.189, ev=0.0293, verdict=verdict, **kw)


@pytest.fixture
def con():
    return storage.connect(":memory:")


def _alert_if_needed(con, s, now):
    if should_alert(con, s, now):
        record_alert(con, s, now)
        return True
    return False


def test_first_signal_alerts_then_same_verdict_is_silent(con):
    s = _sig()
    assert _alert_if_needed(con, s, T0)
    assert not _alert_if_needed(con, s, T0 + timedelta(minutes=15))
    assert not _alert_if_needed(con, s, T0 + timedelta(days=3))  # unchanged verdict never re-alerts
    assert _alert_if_needed(con, _sig(participant="Ohio State"), T0)  # other participant is independent


def test_verdict_change_alerts_but_no_flapping_duplicates_within_24h(con):
    assert _alert_if_needed(con, _sig("🟢 Кандидат"), T0)
    assert _alert_if_needed(con, _sig("🟡 На межі"), T0 + timedelta(hours=1))
    # back to green within 24h of the previous green alert -> suppressed
    assert not _alert_if_needed(con, _sig("🟢 Кандидат"), T0 + timedelta(hours=2))
    assert not _alert_if_needed(con, _sig("🟢 Кандидат"), T0 + timedelta(hours=23, minutes=59))
    # after 24h the change to green is reported again
    assert _alert_if_needed(con, _sig("🟢 Кандидат"), T0 + timedelta(hours=24, minutes=1))
    rows = con.execute("SELECT verdict FROM alerts ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["🟢 Кандидат", "🟡 На межі", "🟢 Кандидат"]


def test_naive_and_offset_timestamps_compare_in_utc(con):
    record_alert(con, _sig("🟢 Кандидат"), datetime(2026, 12, 3, 11, 0, tzinfo=UTC))
    record_alert(con, _sig("🟡 На межі"), datetime(2026, 12, 3, 12, 0, tzinfo=UTC))
    kyiv_now = datetime.fromisoformat("2026-12-04T12:30:00+02:00")  # 10:30 UTC next day -> < 24h
    assert not should_alert(con, _sig("🟢 Кандидат"), kyiv_now)


def test_format_signal_optional_lines():
    base = format_signal(_sig())
    assert base.endswith(DISCLAIMER)
    assert DISCLAIMER == "Скринінг, не торговий сигнал. Рішення і виконання — вручну."
    assert "бюджет" not in base and "EV/день" not in base and "http" not in base
    full = format_signal(_sig(max_budget=2500.0, ev_per_day=0.0004, days_locked=40.0,
                              url="https://polymarket.com/event/x", notes=["тонкий стакан"]))
    assert "Макс. бюджет NO: 2,500 шейрів (прослизання ≤ 1¢)" in full
    assert "EV/день +0.040% · блокування 40 дн." in full
    assert "https://polymarket.com/event/x" in full
    assert full.endswith(DISCLAIMER)
    assert full.index("тонкий стакан") < full.index(DISCLAIMER)


def test_send_telegram_network_error_does_not_raise_or_leak_token(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRET")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")

    def boom(url, **kw):
        raise httpx.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(httpx, "post", boom)
    assert notify.send_telegram("hi") is False
    out = capsys.readouterr().out
    assert "ConnectError" in out and "SECRET" not in out
