"""Settlement scenarios (scenarios.py): every case of each strategy with the engine's own P&L."""

from test_crypto_arb_verify import _opp

from crypto_arb import alerts, scenarios
from crypto_arb.models import TOUCH_DOWN, TOUCH_UP


def _c(venue="polymarket", level=55000.0, end="2027-01-01T00:00:00+00:00", source="binance_1m", kind=TOUCH_DOWN):
    return {"venue": venue, "level": level, "window_end": end, "kind": kind, "source": source}


def test_reverse_hedge_all_cases():
    d = {"strategy": "reverse_hedge", "contract": _c(), "n": 100.0, "q": 0.01, "capital": 90.0,
         "profit_not_touched": 10.0, "profit_touched": 25.0, "recovery_level": 56000.0,
         "uncovered_days": 2.0, "uncovered_prob": 0.004,
         "option": {"instrument": "BTC-31DEC26-54000-P", "expiry": "2026-12-30T08:00:00+00:00"}}
    rows = scenarios.of(d)
    assert [r["pnl"] for r in rows] == [10.0, 25.0, 0.0, -90.0]   # A, B, sold at H*, touched uncovered
    assert "↓55,000 до 01.01" in rows[0]["name"] and "30.12" in rows[3]["name"] and "0.4%" in rows[3]["name"]
    assert "вище" in rows[2]["note"]                               # down barrier: loss when price is back above H*
    d.update(uncovered_days=0.0, recovery_level=None)
    assert len(scenarios.of(d)) == 2


def test_cross_venue_sources_and_deadlines():
    base = {"strategy": "cross_venue", "n": 100.0, "capital": 93.0,
            "profit_not_touched": 7.0, "profit_touched": 7.0}
    safe = dict(base, contract=_c("polymarket"), other_contract=_c("kalshi", source="cf_brti"))
    assert [r["pnl"] for r in scenarios.of(safe)] == [7.0, 7.0, 107.0]       # spike only on Binance: both pay
    risky = dict(base, contract=_c("kalshi", source="cf_brti"), other_contract=_c("polymarket"))
    assert [r["pnl"] for r in scenarios.of(risky)] == [7.0, 7.0, -93.0]      # neither pays
    later_no = dict(base, contract=_c("polymarket"), other_contract=_c("polymarket", end="2027-01-05T00:00:00+00:00"))
    rows = scenarios.of(later_no)
    assert len(rows) == 3 and rows[2]["pnl"] == -93.0 and "01.01 00:00 UTC і 05.01" in rows[2]["name"]
    later_yes = dict(later_no, contract=later_no["other_contract"], other_contract=_c("polymarket"))
    assert scenarios.of(later_yes)[2]["pnl"] == 107.0
    # the same date, one hour apart (live: a Polymarket YES closing an hour before the Kalshi NO)
    hour = dict(later_no, other_contract=_c("polymarket", end="2027-01-01T01:00:00+00:00"))
    assert scenarios.of(hour)[2]["pnl"] == -93.0 and "00:00 UTC і 01.01 01:00" in scenarios.of(hour)[2]["name"]


def test_ladder_and_digital():
    lad = {"strategy": "ladder", "n": 50.0, "capital": 48.0, "profit_not_touched": 2.0, "profit_touched": 2.0,
           "contract": _c(kind=TOUCH_UP, level=60000.0), "other": _c(kind=TOUCH_UP, level=65000.0)}
    assert [r["pnl"] for r in scenarios.of(lad)] == [2.0, 2.0, 52.0]          # only the easier level: both pay
    dig = {"strategy": "digital_spread", "n": 100.0, "q": 0.1, "capital": 95.0, "profit_not_touched": 5.0,
           "profit_touched": 5.0, "contract": _c("kalshi", level=60000.0, kind=TOUCH_UP),
           "option": {"opt_type": "call", "strike": 57000.0}, "short_option": {"opt_type": "call", "strike": 58000.0}}
    rows = scenarios.of(dig)                                                  # spread pays 0.1 * 1000 = $100
    assert [(r["pnl"], r["hi"]) for r in rows] == [(5.0, None), (5.0, None), (5.0, 105.0)]
    assert scenarios.amount(rows[2]) == "+$5.00 … +$105.00" and "57,000" in rows[0]["name"]


def test_post_and_page_show_scenarios():
    o = _opp()
    post = alerts.format_opportunity(o)
    assert "<b>Сценарії закриття</b>" in post and post.count("→ <b>") >= 2
    assert "Сценарії закриття" in scenarios.html(o.to_dict())
    assert scenarios.html({"strategy": "reverse_hedge"}) == "" and scenarios.text({}) == []
