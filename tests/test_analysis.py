"""Post-factum analysis on a synthetic 3-team tournament + calibration from data/history. Offline."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hedge_scanner import storage
from hedge_scanner.analysis import calibration_report, export_backtest, tournament_report, update_calibration
from hedge_scanner.models import Quote, Signal
from hedge_scanner.pricing import price_with_fee

DATA = Path(__file__).resolve().parent.parent / "data" / "history"
TS1 = datetime(2026, 12, 2, 12, tzinfo=UTC)
TS2 = datetime(2026, 12, 5, 12, tzinfo=UTC)
SEMI = datetime(2026, 12, 4, tzinfo=UTC)
FINAL = datetime(2026, 12, 8, tzinfo=UTC)


def _result(con, venue, mid, result, settled_at="2026-12-09T00:00:00+00:00"):
    pk = con.execute("SELECT id FROM markets WHERE venue=? AND market_id=?", (venue, mid)).fetchone()[0]
    con.execute("INSERT INTO market_results VALUES (?,?,?,?)", (pk, result, settled_at, venue))


def build_db(path):
    """Synthetic finished tournament: 3 teams, semi + final on Kalshi, results settled."""
    con = storage.connect(path)
    tid = storage.upsert_tournament(con, {"name": "Mini Cup", "format": "knockout", "pm_slug": "mini",
                                          "starts_at": "2026-12-01", "ends_at": "2026-12-08"})
    pid = {n: storage.upsert_participant(con, tid, n) for n in ("Alpha", "Beta", "Gamma")}

    def snap(venue, mid, kind, name, q, ts, **meta):  # noqa: PLR0917
        storage.save_snapshot(con, venue, mid, kind, pid.get(name), q, ts, tournament_id=tid, side=name,
                              **meta)

    # Kalshi outrights: TS1 mids .5/.3/.2 (sum 1); TS2 Gamma is gone, .6/.4
    for name, (b, a) in {"Alpha": (.49, .51), "Beta": (.29, .31), "Gamma": (.19, .21)}.items():
        snap("kalshi", f"K-{name}", "outright", name, Quote(b, a), TS1)
    for name, (b, a) in {"Alpha": (.59, .61), "Beta": (.39, .41)}.items():
        snap("kalshi", f"K-{name}", "outright", name, Quote(b, a), TS2)
    for name, yes in {"Alpha": .55, "Beta": .28, "Gamma": .18}.items():
        snap("polymarket", f"P-{name}", "outright", name, Quote(yes, yes + .01), TS1)
    for name, yes in {"Alpha": .62, "Beta": .37}.items():
        snap("polymarket", f"P-{name}", "outright", name, Quote(yes, yes + .01), TS2)
    # semi Alpha-Gamma quoted at TS1, final Alpha-Beta quoted at TS2 (both ≥1 h before start)
    snap("kalshi", "E1-A", "match", "Alpha", Quote(.70, .72), TS1, event_id="E1", opponent="Gamma",
         starts_at=SEMI)
    snap("kalshi", "E1-G", "match", "Gamma", Quote(.28, .30), TS1, event_id="E1", opponent="Alpha",
         starts_at=SEMI)
    snap("kalshi", "E2-A", "match", "Alpha", Quote(.60, .62), TS2, event_id="E2", opponent="Beta",
         starts_at=FINAL)
    snap("kalshi", "E2-B", "match", "Beta", Quote(.38, .40), TS2, event_id="E2", opponent="Alpha",
         starts_at=FINAL)
    # a regular-season game outside the window is ignored
    snap("kalshi", "X-A", "match", "Alpha", Quote(.5, .52), TS1, event_id="X",
         starts_at=datetime(2026, 11, 20, tzinfo=UTC))
    _result(con, "polymarket", "P-Alpha", "yes")
    _result(con, "polymarket", "P-Beta", "no")
    _result(con, "polymarket", "P-Gamma", "no", "2026-12-04T03:00:00+00:00")
    _result(con, "kalshi", "K-Gamma", "no", "2026-12-04T03:00:00+00:00")
    for mid, r in (("E1-A", "yes"), ("E1-G", "no"), ("E2-A", "yes"), ("E2-B", "no")):
        _result(con, "kalshi", mid, r)
    sig = Signal("Mini Cup", "Alpha", 2, .55, .5, "kalshi_outright", 1.1, 1.05, .06, .03, "🟢 Кандидат",
                 created_at=TS1)
    storage.save_signal(con, sig)
    con.commit()
    return con


@pytest.fixture
def con(tmp_path):
    return build_db(tmp_path / "a.db")


def test_tournament_report_numbers(con):
    rep = tournament_report(con, "Mini Cup")
    assert rep["status"] == "finished" and rep["winner"] == "Alpha"
    a = next(p for p in rep["participants"] if p["name"] == "Alpha")
    assert a["won"] is True
    assert a["series"]["ts"] == [TS1.isoformat(), TS2.isoformat()]
    assert a["series"]["pm_yes"] == [.55, .62]
    assert a["series"]["kalshi_p"] == pytest.approx([.5, .6])
    assert a["series"]["m"] == pytest.approx([1.1, .62 / .6], abs=1e-4)
    assert a["signals"] == [{"ts": TS1.isoformat(), "verdict": "🟢 Кандидат", "roi_pred": .06}]
    f1, f2 = price_with_fee(.72), price_with_fee(.62)
    assert [r["roi"] for r in a["realized_roi_if_entered"]] == pytest.approx(
        [.55 / (f1 * f2) - 1, .62 / f2 - 1], abs=1e-4)
    b = next(p for p in rep["participants"] if p["name"] == "Beta")
    assert b["won"] is False and [r["roi"] for r in b["realized_roi_if_entered"]] == [0.0, 0.0]
    m = {(x["event_id"], x["side"]): x for x in rep["matches"]}
    assert set(m) == {("E1", "Alpha"), ("E1", "Gamma"), ("E2", "Alpha"), ("E2", "Beta")}
    assert m[("E1", "Alpha")]["p_fair_pre"] == pytest.approx(.71)
    assert m[("E1", "Alpha")]["v"] == pytest.approx(f1 / .71 - 1, abs=1e-4)
    assert m[("E2", "Alpha")]["v"] == pytest.approx(f2 / .61 - 1, abs=1e-4)
    assert m[("E2", "Beta")]["won"] is False
    s = rep["summary"]
    assert (s["signals"], s["hit"]) == (1, 1)
    assert s["pm_minus_kalshi_mean"] == pytest.approx(((.55 - .5) + (.28 - .3) + (.18 - .2) + (.62 - .6)
                                                       + (.37 - .4)) / 5, abs=1e-4)


def test_running_tournament_and_unknown(con):
    con.execute("DELETE FROM market_results")
    rep = tournament_report(con, "Mini Cup")
    assert rep["status"] == "running" and rep["winner"] is None
    assert all(p["realized_roi_if_entered"] == [] for p in rep["participants"])
    with pytest.raises(ValueError):
        tournament_report(con, "Nope")
    with pytest.raises(ValueError):
        export_backtest(con, "Mini Cup")


def test_update_calibration_keys(con):
    out = update_calibration(con, min_n=30, now=TS2)
    assert out["v:0.70-0.80"] == (pytest.approx(round(price_with_fee(.72) / .71 - 1, 4)), 1)
    assert out["v:0.60-0.70"][1] == 1
    assert all(v == 0.0 for k, (v, n) in out.items() if k.startswith("pbias:"))   # n < 30
    assert "brier:kalshi_outright" in out and "brier:polymarket" in out
    stored = dict(con.execute("SELECT key, n FROM calibration").fetchall())
    assert stored["v:0.70-0.80"] == 1
    rep = calibration_report(con)
    assert {"buckets", "v_buckets", "brier", "params"} <= set(rep)
    assert rep["params"]["v:0.70-0.80"] == out["v:0.70-0.80"][0]
    b = next(x for x in rep["buckets"] if x["source"] == "kalshi_outright" and x["lo"] == .5)
    assert b["n"] == 1 and b["freq"] == 1.0   # Alpha's day-1 p .5, won (day 2 is .6 -> 0.6 bucket)


def test_export_runs_in_backtest(con):
    from hedge_scanner.backtest.simulate import Params, run  # noqa: PLC0415

    ds = export_backtest(con, "Mini Cup")
    assert ds["winner"] == {"kalshi": "Alpha", "pm": "Alpha"} and ds["expected_matches"] == 2
    assert ds["ts"][0] == int(TS1.timestamp()) and ds["step"] == 3 * 3600
    assert len(ds["field_sum"]) == len(ds["ts"]) == len(ds["participants"]["Alpha"]["k_mid"])
    assert ds["participants"]["Gamma"]["k_mid"][-1] == 0.0      # eliminated before TS2
    assert [m["ask"] for m in ds["winner_matches"]] == [.72, .62]
    run([ds], Params())   # the simulator accepts the exported dataset


@pytest.mark.skipif(not DATA.is_dir(), reason="no data/history")
def test_calibration_from_backtest_datasets(tmp_path):
    con = storage.connect(tmp_path / "e.db")
    out = update_calibration(con, include_backtest_dir=DATA)
    # backtest v is measured against one side's own mid (no devig) -> never stored (review M1)
    assert not any(k.startswith("v:") for k in out)
    assert out["brier:kalshi_outright"][1] >= 100
    # review H1: the +5.7 pp of the 0.10-0.20 bucket came from 2 of 11 tournaments; clustered by
    # tournament it is not distinguishable from 0 -> stored as 0 (not applied)
    assert all(v == 0.0 for k, (v, n) in out.items() if k.startswith("pbias:"))
    rep = calibration_report(con, DATA)
    b = next(x for x in rep["buckets"] if x["source"] == "kalshi_outright" and x["lo"] == .1)
    assert b["tournaments"] <= 17 and b["se"] > 0 and abs(b["bias"]) < 2 * b["se"]


def test_bias_stats_participant_weighted_and_clustered():
    from hedge_scanner.analysis import _bias_stats  # noqa: PLC0415

    # T1: A has 9 days at p .1 and won; B 1 day at .1, lost. Sample mean of o-p = (9*.9-.1)/10 = .8,
    # participant mean = (.9 - .1) / 2 = .4
    xs = [(.1, 1, "T1:A")] * 9 + [(.1, 0, "T1:B")] + [(.1, 0, "T2:C"), (.1, 0, "T2:D")]
    st = _bias_stats(xs)
    assert st["n"] == 4 and st["tournaments"] == 2
    assert st["bias"] == pytest.approx((.9 - .1 - .1 - .1) / 4)
    c1, c2 = (.9 - .15) + (-.1 - .15), 2 * (-.1 - .15)
    assert st["se"] == pytest.approx((2 * (c1 ** 2 + c2 ** 2)) ** .5 / 4)
    assert _bias_stats([(.1, 0, "T1:A"), (.1, 1, "T1:B")])["se"] is None   # one tournament


def test_pbias_stored_only_when_significant(con, monkeypatch):
    import hedge_scanner.analysis as A  # noqa: PLC0415

    # 12 tournaments x 3 participants at p .15; one per tournament wins -> freq 1/3, bias +.18
    obs = [("kalshi_outright", .15, int(i == 0), f"T{t}:P{i}") for t in range(12) for i in range(3)]
    monkeypatch.setattr(A, "_observations", lambda con, d: (obs, []))
    out = update_calibration(con, min_n=30, now=TS2)
    assert out["pbias:kalshi_outright:0.10-0.20"] == (pytest.approx(1 / 3 - .15, abs=1e-4), 36)
    # same bias but from 3 tournaments only -> 0
    few = [("kalshi_outright", .15, int(i == 0), f"T{t}:P{i}") for t in range(3) for i in range(12)]
    monkeypatch.setattr(A, "_observations", lambda con, d: (few, []))
    assert update_calibration(con, min_n=30, now=TS2)["pbias:kalshi_outright:0.10-0.20"][0] == 0.0
    # noisy: half the tournaments with no winner in the bucket -> |bias| < 2 se -> 0
    noisy = [("kalshi_outright", .15, int(i == 0 and t % 2 == 0), f"T{t}:P{i}")
             for t in range(12) for i in range(3)]
    monkeypatch.setattr(A, "_observations", lambda con, d: (noisy, []))
    assert update_calibration(con, min_n=30, now=TS2)["pbias:kalshi_outright:0.10-0.20"][0] == 0.0


def test_update_removes_stale_keys(con):
    con.execute("INSERT INTO calibration (key, value, n, updated_at) VALUES "
                "('v:0.90-1.00', .009, 21, 'x'), ('pbias:kalshi_outright:0.10-0.20', .057, 56, 'x')")
    out = update_calibration(con, now=TS2)
    keys = {k for (k,) in con.execute("SELECT key FROM calibration")}
    assert "v:0.90-1.00" not in keys and keys == set(out)


def test_match_with_opponent_outside_field_is_ignored(con):
    tid = con.execute("SELECT id FROM tournaments").fetchone()[0]
    pa = con.execute("SELECT id FROM participants WHERE canonical_name='Alpha'").fetchone()[0]
    when = datetime(2026, 12, 6, tzinfo=UTC)
    storage.save_snapshot(con, "kalshi", "B1-A", "match", pa, Quote(.8, .82), TS2, tournament_id=tid,
                          event_id="B1", side="Alpha", opponent="Outsider", starts_at=when)
    storage.save_snapshot(con, "kalshi", "B1-O", "match", None, Quote(.18, .2), TS2, tournament_id=tid,
                          event_id="B1", side="Outsider", opponent="Alpha", starts_at=when)
    rep = tournament_report(con, "Mini Cup")
    assert not any(m["event_id"] == "B1" for m in rep["matches"])
    a = next(p for p in rep["participants"] if p["name"] == "Alpha")
    f1, f2 = price_with_fee(.72), price_with_fee(.62)
    assert [r["roi"] for r in a["realized_roi_if_entered"]] == pytest.approx(
        [.55 / (f1 * f2) - 1, .62 / f2 - 1], abs=1e-4)


def test_realized_roi_skipped_when_final_has_no_market(con):
    # review M5: without the final's market the product would leave out its cost
    con.execute("DELETE FROM price_snapshots WHERE market_pk IN "
                "(SELECT id FROM markets WHERE event_id='E2')")
    con.execute("DELETE FROM markets WHERE event_id='E2'")
    rep = tournament_report(con, "Mini Cup")
    a = next(p for p in rep["participants"] if p["name"] == "Alpha")
    assert a["realized_roi_if_entered"] == []     # title settled 12-09, last match 12-04


def test_unmatched_kalshi_outright_counts_in_field(tmp_path):
    # review M4: a Kalshi outright without a participant (no PM market) is still in the field sum
    con = storage.connect(tmp_path / "m.db")
    tid = storage.upsert_tournament(con, {"name": "Cup", "format": "knockout", "pm_slug": "c",
                                          "kalshi_outright_series": "KXC"})
    pa = storage.upsert_participant(con, tid, "Alpha")
    pb = storage.upsert_participant(con, tid, "Beta")
    for mid, pid, q in (("KXC-26-A", pa, Quote(.39, .41)), ("KXC-26-B", pb, Quote(.29, .31)),
                        ("KXC-26-G", None, Quote(.29, .31))):
        storage.save_snapshot(con, "kalshi", mid, "outright", pid, q, TS1)   # no tournament_id
    for mid, pid in (("P-A", pa), ("P-B", pb)):
        storage.save_snapshot(con, "polymarket", mid, "outright", pid, Quote(.4, .41), TS1, tournament_id=tid)
    rep = tournament_report(con, "Cup")
    a = next(p for p in rep["participants"] if p["name"] == "Alpha")
    assert a["series"]["kalshi_p"] == [pytest.approx(.4)]
