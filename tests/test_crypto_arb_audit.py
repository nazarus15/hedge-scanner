"""Audit of closed positions (audit.py): statistics, open/close checks and the story."""

import json
from dataclasses import replace
from datetime import timedelta

from test_crypto_arb import NOW
from test_crypto_arb_mirror import _opp as _mirror
from test_crypto_arb_verify import _opp

from crypto_arb import audit, sim, storage, trade
from crypto_arb.execution import plan_of


def _closed(tmp_path, opp, status, pnl, events, *, hours=30, source="sim"):
    db = storage.connect(tmp_path / "a.db")
    pid = storage.insert_position(db, opp.key, plan_of(opp, opp.capital), NOW, "open", source=source)
    storage.add_mark(db, pid, NOW + timedelta(hours=1), -2.0, 60000.0)
    storage.add_mark(db, pid, NOW + timedelta(hours=2), 5.0, 57000.0)
    for e in events[:-1]:
        storage.update_position(db, pid, event=e, now=NOW + timedelta(hours=hours - 1))
    storage.update_position(db, pid, status=status, pnl=pnl, event=events[-1], now=NOW + timedelta(hours=hours))
    return db, pid


def by(rep):
    return {c["title"]: c for c in rep["checks"]}


def test_reverse_hedge_touched_story_and_checks(tmp_path):
    opp = _opp()
    exit_plan = (opp.profit_touched + opp.capital) / opp.option_qty         # what branch B assumed per coin
    sold = exit_plan + 200.0
    pnl = opp.option_qty * sold - opp.capital
    db, pid = _closed(tmp_path, opp, "touched", pnl, [f"touched: option sold at {sold:.2f}"])
    r = storage.get_position(db, pid)
    p = json.loads(r["plan"])
    v = {"path": {"touched": True, "touch_ts": (NOW + timedelta(hours=29, minutes=55)).isoformat(), "low": 54900.0},
         "venue": {"yes_won": True}, "pnl_check": pnl, "notes": []}
    rep = audit.report(r, p, storage.get_marks(db, pid), v)
    c = by(rep)
    assert c["Капітал = сума ніг"]["lvl"] == "ok" and c["Формула плану"]["lvl"] == "ok"
    assert c["Розмір хеджу"]["lvl"] == "ok" and c["Причина закриття підтверджена"]["lvl"] == "ok"
    assert c["Швидкість реакції"]["lvl"] == "ok" and "5 хв" in c["Швидкість реакції"]["text"]
    assert c["Результат не гірший за план"]["lvl"] == "ok" and c["P&L з фактів"]["lvl"] == "ok"
    text = " ".join(rep["story"])
    assert "опціон продано" in text and "дорожче за план" in text and "пройшла рівень" in text
    assert "при спот BTC 60,000" in text and "вище за план" in rep["story"][-1]
    st = dict((k, v) for k, v, _ in rep["stats"])
    assert st["Тривалість"] == "30.0 год" and st["Найкраща оцінка"] == "+$5.00" and st["Найгірша оцінка"] == "−$2.00"
    assert st["Результат"] == audit._usd(pnl) and rep["icon"] == "✅"


def test_reverse_hedge_problems_are_flagged(tmp_path):
    opp = _opp()
    db, pid = _closed(tmp_path, opp, "touched", -50.0, ["touched: option sold at 100.00"])
    r = storage.get_position(db, pid)
    p = json.loads(r["plan"])
    p["capital"] += 10.0                                                     # does not match the legs
    rep = audit.report(r, p, [], {"venue": {"yes_won": False}, "path": {}, "pnl_check": -40.0})
    c = by(rep)
    assert c["Хибне торкання"]["lvl"] == "risk" and c["Капітал не збігається з ногами"]["lvl"] == "warn"
    assert c["Результат гірший за план"]["lvl"] == "warn" and "різниця" in c["P&L з фактів"]["text"]
    assert rep["checks"][0]["lvl"] == "risk" and rep["icon"] == "❌" and "нижче за план" in rep["story"][-1]


def test_not_touched_and_early_close(tmp_path):
    opp = _opp()
    db, pid = _closed(tmp_path, opp, "not_touched", opp.profit_not_touched, ["resolved NO"], hours=24 * 30 + 1)
    rep = audit.report(storage.get_position(db, pid), json.loads(storage.get_position(db, pid)["plan"]), [],
                       {"venue": {"yes_won": False}})
    assert "опціон згорів" in " ".join(rep["story"]) and by(rep)["Причина закриття"]["lvl"] == "ok"
    m = _mirror()
    (tmp_path / "x").mkdir()
    db, pid = _closed(tmp_path / "x", m, "early", m.min_profit + 30,
                      [f"early close: ${m.min_profit + 30:.2f} now vs plan ${m.min_profit:.2f}"])
    r = storage.get_position(db, pid)
    rep = audit.report(r, json.loads(r["plan"]), storage.get_marks(db, pid), None)
    assert by(rep)["Дострокове закриття вигідніше за план"]["lvl"] == "ok"
    assert by(rep)["Формула плану"]["lvl"] == "ok" and by(rep)["Капітал = сума ніг"]["lvl"] == "ok"
    assert "Закрито достроково" in " ".join(rep["story"])
    assert "Статистика угоди" in sim.page(db, NOW) and "Аналітика: що сталося" in sim.page(db, NOW)


def test_trade_window_gets_the_audit_of_closed_positions(tmp_path):
    opp = _opp()
    db, pid = _closed(tmp_path, opp, "closed_manual", 12.0, ["закрито, P&L +12.00 (фактичний)"], source="manual")
    ch = trade.checks(db, NOW + timedelta(days=2))
    a = ch[f"p{pid}"]["audit"]
    assert a and by(a)["Закрито вручну"]["lvl"] == "info" and a["story"]
    assert json.dumps(ch, ensure_ascii=False)                                # serializable for checks.json
    assert "Статистика угоди" in trade.page(trade.data(db, NOW))
    assert dict((k, v) for k, v, _ in a["stats"])["Результат"] == "+$12.00"


def test_option_expiring_right_after_entry_and_unfilled_hedge(tmp_path):
    """15.12, paper #50: the option expired 2 min after the entry and the touch came later — all capital lost.
    The audit names it; the engine no longer takes such options (min_option_hours, min_cover_frac)."""
    from test_crypto_arb import F0, contract, option  # noqa: PLC0415

    from crypto_arb.engine import option_matches  # noqa: PLC0415

    c = contract(days=1)
    assert not option_matches(c, option(days=1 / 720), F0, NOW)          # 2 min left
    assert not option_matches(c, option(days=0.4), F0, NOW)              # 40 % of the window
    assert not option_matches(c, option(days=0.6), F0, NOW)             # 60 %: no longer enough (#38-#50)
    assert not option_matches(c, option(days=0.95), F0, NOW)            # 95 %: out by default (full cover)
    assert option_matches(c, option(days=0.95), replace(F0, full_cover_only=False), NOW)
    assert option_matches(c, option(days=1.0), F0, NOW)
    opp = _opp(days=30, opt_days=31)
    db, pid = _closed(tmp_path, opp, "touched", -opp.capital, ["touched: option sold at 0.00"])
    r = storage.get_position(db, pid)
    p = json.loads(r["plan"])
    p["option"]["expiry"] = (NOW + timedelta(minutes=2)).isoformat()
    rep = audit.report(r, p, [], {"path": {"touched": True, "touch_ts": (NOW + timedelta(hours=29)).isoformat()}})
    assert by(rep)["Опціон майже не покривав угоду"]["lvl"] == "risk"
    assert "ПІСЛЯ експірації опціону" in " ".join(rep["story"])
    (tmp_path / "u").mkdir()
    db, pid = _closed(tmp_path / "u", opp, "touched", -100.0, ["touched with one leg filled"])
    r = storage.get_position(db, pid)
    rep = audit.report(r, json.loads(r["plan"]), [], None)
    assert by(rep)["Хедж не встиг відкритись"]["lvl"] == "risk" and "так і не виконався" in " ".join(rep["story"])


def test_impossible_quotes_void_the_deal_and_every_position_has_a_page(tmp_path):
    """Live #78: a mirror whose sold option 'cost' more than its worst buyback at the barrier never existed.
    The audit says so, the simulation totals leave it out, and the trade page opens any position read-only."""
    opp = _mirror()
    db, pid = _closed(tmp_path, opp, "early", 44000.0, ["early close: $44000.00 now vs plan $40000.00"], hours=2)
    p = json.loads(storage.get_position(db, pid)["plan"])
    assert audit.invalid(p) is None
    p["mirror"]["bid"] = p["mirror"]["buyback"] * 10
    storage.update_plan(db, pid, p)
    r = storage.get_position(db, pid)
    rep = audit.report(r, p, storage.get_marks(db, pid))
    assert by(rep)["Угода недійсна — помилка даних"]["lvl"] == "risk" and rep["story"][0].startswith("⛔")
    assert by(rep)["Перевага підтверджена двома сканами"]["lvl"] == "warn"     # the scan before: +$5 only
    s = sim.summary(storage.sim_positions(db, 10))
    assert s["invalid"] == 1 and s["closed"] == 0 and s["pnl"] == 0
    d = trade.data(db, NOW + timedelta(hours=3))
    (o,) = d["others"]
    assert o["id"] == pid and o["source"] == "sim" and o["invalid"] and not d["positions"]
    assert trade.checks(db, NOW + timedelta(hours=3))[f"p{pid}"]["audit"]["icon"] == "❌"
    assert f"trade.html#/p/{pid}" in sim.page(db, NOW + timedelta(hours=3))


def test_the_stored_record_of_an_impossible_deal_is_voided(tmp_path):
    """The scan rewrites such a record itself (live #78 kept +$44,723 in the data until then): status invalid,
    P&L 0, the old result kept in the history; a sound position is left alone."""
    from crypto_arb.execution import void_invalid  # noqa: PLC0415

    opp = _mirror()
    db, pid = _closed(tmp_path, opp, "early", 44000.0, ["early close: $44000.00 now vs plan $40000.00"], hours=2)
    assert void_invalid(db, NOW + timedelta(hours=3)) == []
    p = json.loads(storage.get_position(db, pid)["plan"])
    p["mirror"]["bid"] = p["mirror"]["buyback"] * 10
    storage.update_plan(db, pid, p)
    (line,) = void_invalid(db, NOW + timedelta(hours=3))
    r = storage.get_position(db, pid)
    assert line.startswith(f"#{pid} voided") and (r["status"], r["pnl"]) == ("invalid", 0.0)
    assert "was early, P&L $+44,000.00" in r["events"]
    assert void_invalid(db, NOW + timedelta(hours=4)) == []                   # once
    s = sim.summary(storage.sim_positions(db, 10))
    assert (s["closed"], s["pnl"], s["invalid"]) == (0, 0.0, 1)
    assert "недійсна" in sim.page(db, NOW + timedelta(hours=4))
