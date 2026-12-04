"""Name matching across venues on real participant lists (fixtures captured 2026-12-03)."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from hedge_scanner.collectors.kalshi import group_matches, parse_outrights
from hedge_scanner.collectors.polymarket import parse_event_outrights
from hedge_scanner.matching import (
    build_alias_index,
    find_next_match,
    match_all,
    match_name,
    normalize,
    similarity,
)
from hedge_scanner.models import MatchMarket, Quote, Venue

FX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("pm", "kalshi"), [
    ("Georgia Bulldogs", "Georgia"),
    ("Miami Hurricanes", "Miami (FL)"),
    ("Texas Longhorns", "Texas"),
    ("Texas Tech Red Raiders", "Texas Tech"),
    ("San Antonio Spurs", "San Antonio"),
    ("Los Angeles Clippers", "Los Angeles C"),
    ("Ohio State Buckeyes", "Ohio St."),
    ("Carlos Alcaraz", "Alcaraz"),
])
def test_pairs_match(pm, kalshi):
    assert similarity(pm, kalshi) >= 0.85


@pytest.mark.parametrize(("a", "b"), [
    ("Texas", "Texas Tech"),
    ("Texas Longhorns", "Texas Tech"),
    ("Texas", "Texas Tech Red Raiders"),
    ("Ohio", "Ohio State"),
    ("Georgia", "Georgia Tech Yellow Jackets"),
    ("Los Angeles C", "Los Angeles Lakers"),
    ("Miami (FL)", "Miami (OH)"),
    ("North Dakota St.", "Kansas St."),
    ("Texas", "Texas A&M"),
])
def test_pairs_never_match(a, b):
    assert similarity(a, b) < 0.85


def test_normalize():
    assert normalize("Miami (FL)") == "miami (fl)"
    assert normalize("Ohio St.") == "ohio state"
    assert normalize("St. John's") == "st johns"


def test_match_name_rejects_ties():
    assert match_name("Los Angeles", ["Los Angeles Clippers", "Los Angeles Lakers"]) is None
    lal_lac = ["Los Angeles Lakers", "Los Angeles Clippers"]
    assert match_name("Los Angeles C", lal_lac) == "Los Angeles Clippers"
    assert match_name("Texas", ["Texas Tech Red Raiders", "Texas Longhorns"]) == "Texas Longhorns"
    assert match_name("Texas Tech", ["Texas Longhorns", "Texas Tech Red Raiders"]) == "Texas Tech Red Raiders"


def test_aliases_still_win():
    idx = build_alias_index({"Miami Hurricanes": ["Miami (FL)"]})
    assert match_name("Miami (FL)", ["Miami (OH)", "Miami Hurricanes"], idx) == "Miami Hurricanes"


def test_match_all_cfp_real_lists():
    pm = [r.participant for r in parse_event_outrights(load("real_pm_cfp.json")[0])]
    k = [r.participant for r in parse_outrights(load("real_kalshi_ncaaf.json")["markets"], "CFP")]
    m = match_all(pm, k)
    assert m["Georgia Bulldogs"] == "Georgia"
    assert m["Miami Hurricanes"] == "Miami (FL)"
    assert m["Texas Longhorns"] == "Texas"
    assert m["Texas Tech Red Raiders"] == "Texas Tech"
    assert m["Notre Dame Fighting Irish"] == "Notre Dame"
    assert len(set(m.values())) == len(m)  # one-to-one


def test_match_all_nbacup_real_lists():
    pm = [r.participant for r in parse_event_outrights(load("real_pm_nbacup.json")[0])]
    k = [r.participant for r in parse_outrights(load("real_kalshi_nbacup.json")["markets"], "NBA Cup")]
    m = match_all(pm, k)
    assert m["San Antonio Spurs"] == "San Antonio"
    assert m["Philadelphia 76ers"] == "Philadelphia"
    assert len(m) == len(k) == 8


def test_match_all_drops_ambiguous():
    assert match_all(["Los Angeles"], ["Los Angeles Clippers", "Los Angeles Lakers"]) == {}
    assert match_all(["Miami Hurricanes"], ["Miami (FL)", "Miami (OH)"]) == {}
    assert match_all(["Miami Hurricanes"], ["Miami (FL)", "Miami (OH)"],
                     {"Miami Hurricanes": ["Miami (FL)"]}) == {"Miami Hurricanes": "Miami (FL)"}


def _mm(side, opp, day, event):
    return MatchMarket(Venue.KALSHI, event, f"{event}-{side[:3]}", side, opp, Quote(0.5, 0.51),
                       starts_at=datetime(2026, 12, day, tzinfo=UTC) if day else None)


def test_find_next_match_earliest_and_side():
    matches = [
        [_mm("Georgia", "Alabama", 20, "E2"), _mm("Alabama", "Georgia", 20, "E2")],
        [_mm("Texas", "Georgia", 12, "E1"), _mm("Georgia", "Texas", 12, "E1")],
        [_mm("Texas Tech", "Utah", 10, "E0"), _mm("Utah", "Texas Tech", 10, "E0")],
    ]
    nxt = find_next_match(matches, "Georgia Bulldogs")
    assert nxt.event_id == "E1" and nxt.participant == "Georgia" and nxt.opponent == "Texas"
    nxt = find_next_match(matches, "Texas Longhorns")
    assert nxt.event_id == "E1" and nxt.participant == "Texas"
    assert find_next_match(matches, "Oregon Ducks") is None


def test_find_next_match_real_nbagame():
    groups = group_matches(load("real_kalshi_nbagame.json")["markets"])
    nxt = find_next_match(groups, "Los Angeles Clippers")
    assert nxt.market_id == "KXNBAGAME-26DEC06LACMIN-LAC"
    assert nxt.opponent == "Minnesota"


def test_config_match_series_filled():
    text = (Path(__file__).parents[1] / "config" / "tournaments.yaml").read_text(encoding="utf-8")
    series = {t["name"]: t["kalshi_match_series"] for t in yaml.safe_load(text)["tournaments"]}
    assert series["CFP 2026"] == "KXNCAAFGAME"
    assert series["Australian Open 2027 (men)"] == "KXATPMATCH"
    assert series["Australian Open 2027 (women)"] == "KXWTAMATCH"
    assert all(series.values())
