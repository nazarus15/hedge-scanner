"""Parser tests on fixtures shaped like real API responses (synthetic values).

Real captured responses are tested in test_real_fixtures.py.
"""

import json
from pathlib import Path

import pytest

from hedge_scanner.collectors.kalshi import parse_match, parse_outrights, parse_quote
from hedge_scanner.collectors.polymarket import parse_event_outrights
from hedge_scanner.matching import build_alias_index, match_name

FX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def test_polymarket_event_parsing():
    rows = parse_event_outrights(load("pm_event.json"))
    names = {r.participant for r in rows}
    assert names == {"Georgia", "Miami"}  # closed market skipped
    g = next(r for r in rows if r.participant == "Georgia")
    assert g.quote.bid == pytest.approx(0.199)
    assert g.url.endswith("ncaa-football-2026-national-champion")


def test_kalshi_quote_cents_and_dollars():
    assert parse_quote({"yes_bid": 15, "yes_ask": 16}).bid == pytest.approx(0.15)
    assert parse_quote({"yes_bid_dollars": "0.1500", "yes_ask_dollars": "0.1600"}).ask == pytest.approx(0.16)
    assert parse_quote({"yes_bid": 0}).bid is None


def test_kalshi_outrights_and_match():
    outs = parse_outrights(load("kalshi_outrights.json")["markets"], "CFP")
    assert {o.participant for o in outs} == {"Georgia", "Ohio State"}
    match = parse_match(load("kalshi_match.json")["markets"])
    assert match[0].opponent == match[1].participant


def test_name_matching():
    idx = build_alias_index({"Carlos Alcaraz": ["C. Alcaraz"], "Ohio State": ["Ohio St."]})
    assert match_name("Alcaraz", ["Jannik Sinner", "Carlos Alcaraz"], idx) == "Carlos Alcaraz"
    assert match_name("Ohio St.", ["Ohio State", "Oregon"], idx) == "Ohio State"
    assert match_name("Zverev", ["Jannik Sinner"], idx) is None
