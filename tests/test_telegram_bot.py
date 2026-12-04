from datetime import UTC, datetime

import pytest

from hedge_scanner import positions as P
from hedge_scanner import storage
from hedge_scanner.notify import DISCLAIMER
from hedge_scanner.telegram_bot import handle_command, process_updates

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


@pytest.fixture
def con():
    return storage.connect(":memory:")


def cmd(con, text):
    out = handle_command(text, con, now=NOW)
    assert out.endswith(DISCLAIMER)
    return out


def test_full_flow(con):
    assert "#1" in cmd(con, '/open "CFP 2026" Georgia 1000')
    assert "570.00" in cmd(con, "/no 1 0.43")
    out = cmd(con, "/bet 1 1 KXNCAAFGAME-UGA 0.98")          # stake defaults to whole bank
    assert "570.00" in out
    assert P.get_position(con, 1).state == "rolling"
    cmd(con, "/result 1 won")
    status = cmd(con, "/status 1 0.55")
    assert "rolling" in status and "закрити зараз" in status
    bank = 570 / (0.98 + 0.07 * 0.98 * 0.02)
    assert f"{bank + 550 - 1000:+,.2f}" in status
    out = cmd(con, "/close 1 0.55")
    assert "closed_early" in out
    assert P.get_position(con, 1).state == "closed_early"


def test_status_lists_open_positions(con):
    cmd(con, '/open "CFP 2026" Georgia 1000')
    cmd(con, "/open 'NBA Cup 2026' Thunder 500")
    out = cmd(con, "/status")
    assert "#1" in out and "#2" in out and "planned" in out
    assert "Немає відкритих позицій" in cmd(storage.connect(":memory:"), "/status")


def test_errors_are_reported_not_raised(con):
    assert "Помилка" in cmd(con, "/bet 1 1 KX 0.9 10")              # no such position
    cmd(con, '/open "CFP 2026" Georgia 1000')
    assert "Помилка" in cmd(con, "/result 1 won")                   # illegal transition
    assert "Помилка" in cmd(con, "/no 1 abc")                       # bad number
    assert "Формат" in cmd(con, "/open Georgia")                    # usage
    assert P.get_position(con, 1).state == "planned"


def test_help_and_unknown(con):
    assert "/open" in cmd(con, "/help") and "/close" in cmd(con, "/help@hedge_bot")
    assert "Невідома команда" in cmd(con, "/buy 1")
    assert "Невідома команда" in cmd(con, "hello")


def test_process_updates_answers_only_owner_chat(con):
    updates = [
        {"update_id": 10, "message": {"chat": {"id": 42}, "text": "/help"}},
        {"update_id": 11, "message": {"chat": {"id": 999}, "text": '/open "X" Y 1'}},   # stranger
        {"update_id": 12, "edited_message": {"chat": {"id": 42}, "text": "/status"}},
        {"update_id": 13, "message": {"chat": {"id": 42}}},                            # no text
    ]
    replies, offset = process_updates(updates, con, "42", now=NOW)
    assert offset == 14
    assert [c for c, _ in replies] == [42]
    assert con.execute("SELECT count(*) FROM positions").fetchone()[0] == 0
