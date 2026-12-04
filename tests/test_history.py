"""Watchlist, history collection and settlements (docs/HISTORY.md). Offline."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hedge_scanner import storage
from hedge_scanner.collectors.kalshi import group_matches, parse_outrights
from hedge_scanner.collectors.polymarket import parse_event_outrights
from hedge_scanner.history import collect_tournament_history, snapshot_plan
from hedge_scanner.models import MatchMarket, OutrightMarket, Quote, Venue
from hedge_scanner.scan import TournamentData

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def test_watchlist_add_remove_list(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    storage.watch_add(con, "CFP 2026", note="playoff", now=NOW)
    storage.watch_add(con, "NBA Cup 2026", now=NOW)
    assert [w["tournament"] for w in storage.watch_list(con)] == ["CFP 2026", "NBA Cup 2026"]
    assert storage.watch_remove(con, "CFP 2026") is True
    assert storage.watch_remove(con, "CFP 2026") is False
    assert [w["tournament"] for w in storage.watch_list(con)] == ["NBA Cup 2026"]
    assert len(storage.watch_list(con, active_only=False)) == 2
    storage.watch_add(con, "CFP 2026", now=NOW + timedelta(days=1))   # re-activate keeps the note
    w = {x["tournament"]: x for x in storage.watch_list(con)}["CFP 2026"]
    assert w["note"] == "playoff" and w["added_at"] == NOW.isoformat()


def test_upsert_market_metadata_backward_compatible(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    pk = storage.upsert_market(con, "kalshi", "T-1", "match", None, None)   # old call style
    storage.upsert_market(con, "kalshi", "T-1", "match", event_id="EV", side="A", opponent="B",
                          starts_at=NOW, tournament_id=7)
    storage.upsert_market(con, "kalshi", "T-1", "match", side=None)          # None never overwrites
    row = con.execute("SELECT event_id, side, opponent, starts_at, tournament_id FROM markets WHERE id=?",
                      (pk,)).fetchone()
    assert row == ("EV", "A", "B", NOW.isoformat(), 7)


def test_collect_real_nba_cup_with_metadata(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    data = TournamentData(
        parse_event_outrights(load("real_pm_nbacup.json")[0]),
        parse_outrights(load("real_kalshi_nbacup.json")["markets"], "NBA Cup"),
        group_matches(load("real_kalshi_nbagame.json")["markets"]),
    )
    t = {"name": "NBA Cup 2026", "format": "knockout", "pm_slug": "nba-cup"}
    n = collect_tournament_history(con, t, data, NOW)
    assert n == con.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0]
    # the 8 knockout teams play none of the fixture's regular-season games -> no match rows
    assert con.execute("SELECT COUNT(*) FROM markets WHERE kind='match'").fetchone()[0] == 0
    rows = con.execute("SELECT venue, side, title, tournament_id, participant_id FROM markets").fetchall()
    assert len(rows) == len(data.pm) + len(data.kalshi_outrights)
    assert all(r[1] and r[3] is not None and r[4] is not None for r in rows)
    pids = {(v, side): pid for v, side, _, _, pid in rows}
    assert pids[("kalshi", "San Antonio")] == pids[("polymarket", "San Antonio Spurs")]


def _pair(ev, a, b, start, pa=0.6):
    return [MatchMarket(Venue.KALSHI, ev, f"{ev}-A", a, b, Quote(pa - 0.01, pa + 0.01), start),
            MatchMarket(Venue.KALSHI, ev, f"{ev}-B", b, a, Quote(0.39 - pa + 0.6, 0.41 - pa + 0.6), start)]


def test_collect_stores_every_match_not_only_next(tmp_path):
    con = storage.connect(tmp_path / "s.db")
    pm = [OutrightMarket(Venue.POLYMARKET, "T", "Georgia Bulldogs", Quote(0.2, 0.21), "pm-uga")]
    ko = [OutrightMarket(Venue.KALSHI, "T", "Georgia", Quote(0.18, 0.19), "K-UGA")]
    data = TournamentData(pm, ko, [
        _pair("E1", "Georgia", "Ohio St.", NOW + timedelta(days=1)),
        _pair("E2", "Georgia", "Texas", NOW + timedelta(days=8)),
        _pair("E3", "Utah", "Iowa", NOW + timedelta(days=2)),     # unrelated: skipped
    ])
    n = collect_tournament_history(con, {"name": "T"}, data, NOW)
    assert n == 2 + 4
    evs = {e for (e,) in con.execute("SELECT event_id FROM markets WHERE kind='match'")}
    assert evs == {"E1", "E2"}
    pid = con.execute("SELECT id FROM participants WHERE canonical_name='Georgia Bulldogs'").fetchone()[0]
    rows = con.execute("SELECT event_id, side, opponent, starts_at FROM markets "
                       "WHERE kind='match' AND participant_id=? ORDER BY event_id", (pid,)).fetchall()
    assert rows == [("E1", "Georgia", "Ohio St.", (NOW + timedelta(days=1)).isoformat()),
                    ("E2", "Georgia", "Texas", (NOW + timedelta(days=8)).isoformat())]


def test_snapshot_plan_adds_watched():
    cfg = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    plan = snapshot_plan(cfg, [cfg[0]], ["C", "A"])
    assert [(t["name"], w) for t, w in plan] == [("A", True), ("C", True)]
    assert [(t["name"], w) for t, w in snapshot_plan(cfg, [cfg[1]], [])] == [("B", False)]


def test_aliased_participant_not_fuzzy_matched_to_other_school(tmp_path):
    # review M3: "Miami (OH)" must not become "Miami Hurricanes" (alias "Miami (FL)")
    con = storage.connect(tmp_path / "m.db")
    pm = [OutrightMarket(Venue.POLYMARKET, "T", "Miami Hurricanes", Quote(0.2, 0.21), "pm-mia")]
    ko = [OutrightMarket(Venue.KALSHI, "T", "Miami (FL)", Quote(0.18, 0.19), "K-MIA")]
    data = TournamentData(pm, ko, [_pair("B1", "Miami (OH)", "Toledo", NOW + timedelta(days=1)),
                                   _pair("E1", "Miami (FL)", "Texas", NOW + timedelta(days=2))])
    collect_tournament_history(con, {"name": "T", "aliases": {"Miami Hurricanes": ["Miami (FL)"]}}, data, NOW)
    evs = {e for (e,) in con.execute("SELECT event_id FROM markets WHERE kind='match'")}
    assert evs == {"E1"}
