from datetime import UTC, datetime, timedelta

import pytest

from hedge_scanner.model.ranking import days_locked, ev_per_day, rank_key
from hedge_scanner.models import Signal

NOW = datetime(2026, 12, 3, 12, tzinfo=UTC)


def test_days_locked():
    assert days_locked(NOW, NOW + timedelta(days=10, hours=12)) == pytest.approx(10.5)
    assert days_locked(NOW, NOW - timedelta(days=1)) == 0.0


def test_ev_per_day():
    assert ev_per_day(0.03, 10) == pytest.approx(0.003)
    assert ev_per_day(0.03, 0.25) == pytest.approx(0.03)     # floored at 1 day
    assert ev_per_day(None, 10) is None
    assert ev_per_day(0.03, None) is None
    assert ev_per_day(0.03, 0) is None


def _sig(name, ev, epd):
    return Signal("T", name, 3, 0.2, 0.15, "bt_model", 1.3, 1.08, 0.2, ev, "x",
                  ev_per_day=epd)


def test_rank_key_orders_by_ev_per_day_none_last():
    sigs = [_sig("slow", 0.05, 0.001), _sig("none", 0.10, None),
            _sig("fast", 0.02, 0.004), _sig("none_low", None, None), _sig("neg", -0.01, -0.001)]
    order = [s.participant for s in sorted(sigs, key=rank_key)]
    assert order == ["fast", "slow", "neg", "none", "none_low"]
