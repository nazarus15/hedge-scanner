"""Ladder: YES on the easier one-touch + NO on the harder one on the same venue pays at least $1."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from crypto_arb import ladder, storage
from crypto_arb.config import Config, Filters
from crypto_arb.export import render
from crypto_arb.models import SRC_CF_TRIMMED, TOUCH_DOWN, TOUCH_UP, Contract, Level

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def k(level, yes_bid, yes_ask, *, days=17, kind=TOUCH_UP, start_days=-14):
    return Contract(venue="kalshi", coin="BTC", kind=kind, level=level,
                    window_start=NOW + timedelta(days=start_days), window_end=NOW + timedelta(days=days),
                    source=SRC_CF_TRIMMED, market_id=f"K-{level}-{days}", title=f"BTC {level}", url="https://k",
                    yes_bid=yes_bid, yes_ask=yes_ask, family="monthly", volume_24h_usd=1e6)


def test_easier_by_level_and_by_window():
    a, b = k(100000, 0.29, 0.30), k(110000, 0.40, 0.41)
    assert ladder.easier(a, b) and not ladder.easier(b, a)
    assert ladder.easier(k(110000, 0.5, 0.5, days=200), b)            # longer window, same level
    assert not ladder.easier(k(110000, 0.5, 0.5, days=10), b)         # shorter window is harder, not easier
    assert not ladder.easier(k(110000, 0.5, 0.5, start_days=-1), b)   # started later: misses early touches
    d1, d2 = k(60000, 0.3, 0.3, kind=TOUCH_DOWN), k(55000, 0.4, 0.4, kind=TOUCH_DOWN)
    assert ladder.easier(d1, d2) and not ladder.easier(d2, d1)
    assert ladder.pairs([a, b]) == [(a, b)]                           # .30 ask < .40 bid


class V:
    def book(self, c):           # (NO asks, YES asks)
        return {100000: ([], [Level(0.30, 100)]), 110000: ([Level(0.60, 100)], [])}[c.level]


def test_ladder_hand_calc():
    """100 x (YES .30 + NO .60) = $90; Kalshi fees ceil(.07·100·.3·.7) = $1.47 and
    ceil(.07·100·.6·.4) = $1.68. Payout >= $100 in every case -> guaranteed 100 - 90 - 1.47 - 1.68 = $6.85."""
    cfg = Config(coins={"BTC": {}}, venues={}, filters=Filters(), execution="taker")
    out = ladder.ladder([k(100000, 0.29, 0.30), k(110000, 0.40, 0.41)], V(), cfg, NOW)
    assert len(out) == 1
    o = out[0]
    assert o.strategy == "ladder" and o.n_contracts == 100
    assert o.min_profit == pytest.approx(6.85)
    assert "щонайменше $1" in o.notes[0]


def test_new_badge_only_after_a_previous_scan(tmp_path):
    cfg = Config(coins={"BTC": {}}, venues={}, filters=Filters(), execution="taker")
    db = storage.connect(tmp_path / "a.db")

    def run(t, deals):
        storage.save_run(db, SimpleNamespace(started=t, opportunities=[], cross=[], digital=[], ladder=deals,
                                             rejected=[], stats={}, health={}, spots={}))

    deal = ladder.ladder([k(100000, 0.29, 0.30), k(110000, 0.40, 0.41)], V(), cfg, NOW)
    run(NOW, deal)
    assert "tag new" not in render(db)                    # first scan ever: nothing to compare with
    run(NOW + timedelta(minutes=5), [])
    run(NOW + timedelta(minutes=10), deal)
    html = render(db)
    assert "tag new" in html and "Драбина рівнів" in html and "<b>NO</b> ↑110,000 до" in html


def test_ladder_skips_easier_window_opening_later():
    """A opens 30 min after B (within easier()'s 1 h slack) and both are in the future: a touch in that
    half hour pays B's YES, so our NO on B loses while A's YES is not yet live — not a guaranteed $1."""
    cfg = Config(coins={"BTC": {}}, venues={}, filters=Filters(), execution="taker")
    a = k(100000, 0.29, 0.30, start_days=1)
    b = k(110000, 0.40, 0.41, start_days=1)
    a = Contract(**{**a.__dict__, "window_start": a.window_start + timedelta(minutes=30)})
    assert ladder.easier(a, b)
    assert ladder.ladder([a, b], V(), cfg, NOW) == []
    started = Contract(**{**a.__dict__, "window_start": NOW - timedelta(days=1)})
    assert len(ladder.ladder([started, b], V(), cfg, NOW)) == 1
