"""Dashboard: read-only data layer, HTTP API, static export, CLI.

The DB is built with storage/positions functions."""

import hashlib
import json
import sqlite3
import sys
import threading
import types
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hedge_scanner import positions as P
from hedge_scanner import storage
from hedge_scanner.cli import main
from hedge_scanner.dashboard import data as D
from hedge_scanner.dashboard import server as S
from hedge_scanner.models import Quote, Signal

T1 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 3, 12, 15, tzinfo=UTC)
CFP = "CFP 2026"


def _signal(participant, verdict, ts, **kw):
    base = {"matches_left": 3, "yes_pm_bid": 0.45, "p_title": 0.40, "p_source": "kalshi_outright",
            "overvaluation": 1.125, "required": 1.08, "roi_if_wins": 0.04, "ev": 0.016}
    base.update(kw)
    return Signal(CFP, participant, verdict=verdict, created_at=ts, **base)


def build_db(path: Path) -> Path:
    con = storage.connect(path)
    tid = storage.upsert_tournament(con, {"name": CFP, "format": "knockout"})
    uga = storage.upsert_participant(con, tid, "Georgia Bulldogs")
    ind = storage.upsert_participant(con, tid, "Indiana Hoosiers")
    snap = storage.save_snapshot
    snap(con, "polymarket", "pm-uga", "outright", uga, Quote(0.45, 0.46), T1)
    snap(con, "polymarket", "pm-uga", "outright", uga, Quote(0.44, 0.45), T2)
    snap(con, "polymarket", "pm-ind", "outright", ind, Quote(0.47, 0.48), T1)
    # Kalshi field: UGA + IND matched, OSU unmatched (participant None) but same event prefix
    snap(con, "kalshi", "KXNCAAF-26-UGA", "outright", uga, Quote(0.40, 0.42), T1)
    snap(con, "kalshi", "KXNCAAF-26-IND", "outright", ind, Quote(0.45, 0.47), T1)
    snap(con, "kalshi", "KXNCAAF-26-OSU", "outright", None, Quote(0.14, 0.16), T1)
    snap(con, "kalshi", "KXNCAAF-26-UGA", "outright", uga, Quote(0.40, 0.50), T2)  # spread .10 -> no p
    snap(con, "kalshi", "KXNCAAF-26-IND", "outright", ind, Quote(0.45, 0.47), T2)
    snap(con, "kalshi", "KXNCAAF-26-OSU", "outright", None, Quote(0.14, 0.16), T2)
    # matches: UGA vs IND (both sides), plus an unrelated game in the same series
    snap(con, "kalshi", "KXNCAAFGAME-26DEC19UGAIND-UGA", "match", uga, Quote(0.60, 0.62), T1)
    pk_uga = snap(con, "kalshi", "KXNCAAFGAME-26DEC19UGAIND-UGA", "match", uga, Quote(0.63, 0.64), T2)
    snap(con, "kalshi", "KXNCAAFGAME-26DEC19UGAIND-IND", "match", ind, Quote(0.37, 0.39), T2)
    snap(con, "kalshi", "KXNCAAFGAME-26DEC19OSUTEX-OSU", "match", None, Quote(0.5, 0.52), T2)
    con.execute("INSERT INTO market_results VALUES (?, 'yes', ?, 'kalshi')", (pk_uga, T2.isoformat()))
    storage.save_signal(con, _signal("Georgia Bulldogs", "🟡 На межі", T1))
    storage.save_signal(con, _signal("Georgia Bulldogs", "🟢 Кандидат", T2, roi_if_wins=0.08, ev=0.03,
                                     max_budget=900.0, ev_per_day=0.0007, url="https://pm/cfp"))
    storage.save_signal(con, _signal("Indiana Hoosiers", "🔴 Ні", T2, roi_if_wins=-0.05, ev=-0.02))
    pid = P.open_position(con, CFP, "Georgia Bulldogs", 1000, now=T1)
    P.record_no_buy(con, pid, 0.55, now=T1)
    P.record_bet(con, pid, 1, "KXNCAAFGAME-26DEC19UGAIND-UGA", 0.62, 450, now=T2)
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path):
    return build_db(tmp_path / "scanner.db")


@pytest.fixture
def ro(db):
    con = D.open_ro(db)
    yield con
    con.close()


def test_connection_is_read_only(ro):
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO watchlist (tournament, added_at) VALUES ('x', 'y')")


def test_missing_db_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        D.open_ro(tmp_path / "nope.db")


def test_scanner_latest_signal_per_participant(ro):
    out = D.scanner(ro)
    assert out["last_scan"] == T2.isoformat()
    rows = {r["participant"]: r for r in out["rows"]}
    assert set(rows) == {"Georgia Bulldogs", "Indiana Hoosiers"}
    g = rows["Georgia Bulldogs"]
    assert g["verdict"] == "🟢 Кандидат" and g["max_budget"] == 900.0 and g["url"] == "https://pm/cfp"
    assert g["ev_per_day"] == 0.0007 and g["notes"] == []


def test_scanner_on_old_db_without_new_columns(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(storage.SCHEMA)  # first-version tables only, no _ADDED_COLUMNS migration
    con.execute("INSERT INTO signals (ts, tournament, participant, verdict, notes) "
                "VALUES ('t', 'A', 'B', '🔴', '[\"n\"]')")
    con.commit()
    con.close()
    ro = D.open_ro(path)
    row = D.scanner(ro)["rows"][0]
    assert row["max_budget"] is None and row["notes"] == ["n"]
    assert D.matches(ro, "A") == [] and D.history(ro, "A", "B")["pm"] == []


def test_history_devigs_kalshi_per_snapshot(ro):
    h = D.history(ro, CFP, "Georgia Bulldogs")
    assert [r["bid"] for r in h["pm"]] == [0.45, 0.44]
    k = {r["ts"]: r for r in h["kalshi"]}
    field = 0.41 + 0.46 + 0.15                      # all two-sided mids of the event, incl. unmatched OSU
    assert k[T1.isoformat()]["p"] == pytest.approx(0.41 / field)
    assert k[T2.isoformat()]["p"] is None             # UGA spread .10 > MAX_SPREAD -> no p (scan rule)
    assert h["m"] == [{"ts": T1.isoformat(), "m": pytest.approx(0.45 / (0.41 / field))}]
    assert [s["verdict"] for s in h["verdict_changes"]] == ["🟡 На межі", "🟢 Кандидат"]
    assert h["required"][0]["required"] == 1.08
    assert h["pm_market"]["market_id"] == "pm-uga" and h["kalshi_market"]["market_id"] == "KXNCAAF-26-UGA"


def test_history_unknown_participant_is_empty(ro):
    h = D.history(ro, CFP, "Nobody")
    assert h["pm"] == [] and h["kalshi"] == [] and h["signals"] == []


def test_participants_and_overview(ro):
    assert D.participants(ro, CFP) == ["Georgia Bulldogs", "Indiana Hoosiers"]
    ov = D.overview(ro)
    assert ov["tournaments"] == [CFP] and ov["last_snapshot"] == T2.isoformat()


def test_matches_grouped_by_event_with_results(ro):
    events = D.matches(ro, CFP)
    assert [e["event_id"] for e in events] == ["KXNCAAFGAME-26DEC19UGAIND"]  # OSU-TEX game excluded
    sides = {s["side"]: s for s in events[0]["sides"]}
    assert set(sides) == {"Georgia Bulldogs", "Indiana Hoosiers"}
    uga = sides["Georgia Bulldogs"]
    assert uga["result"] == "yes" and uga["last"]["bid"] == 0.63
    assert [p["mid"] for p in uga["series"]] == pytest.approx([0.61, 0.635])
    assert sides["Indiana Hoosiers"]["result"] is None
    assert D.matches(ro, "Unknown") == []


def test_positions_with_timeline(ro):
    [p] = D.positions(ro)
    assert p["state"] == "rolling" and p["open"] and p["round_no"] == 1
    assert p["bank"] == pytest.approx(1000 * 0.45 - 450)
    assert [e["action"] for e in p["events"]] == ["open", "no_buy", "bet"]
    assert p["events"][2]["details"]["ticker"].endswith("-UGA")
    assert p["bets"][0]["result"] == "pending"


def test_analysis_unavailable_without_module(ro, monkeypatch):
    monkeypatch.setitem(sys.modules, "hedge_scanner.analysis", None)  # -> ImportError
    monkeypatch.delattr("hedge_scanner.analysis", raising=False)
    assert D.analysis(ro, CFP) == {"available": False, "message": "Аналіз ще недоступний"}


STUB_REPORT = {
    "tournament": CFP, "status": "finished", "winner": "Indiana Hoosiers",
    "participants": [{"name": "Indiana Hoosiers", "won": True,
                      "series": {"ts": [T1.isoformat()], "pm_yes": [0.4], "kalshi_p": [0.41], "m": [0.98]},
                      "signals": [{"ts": T1.isoformat(), "verdict": "🟢 Кандидат", "roi_pred": 0.08}],
                      "realized_roi_if_entered": [{"ts": T1.isoformat(), "roi": -0.05}]}],
    "matches": [{"event_id": "E", "side": "Indiana", "opponent": "Oregon", "starts_at": T2.isoformat(),
                 "ask_pre": 0.66, "p_fair_pre": 0.63, "v": 0.034, "won": True}],
    "summary": {"signals": 3, "hit": 1, "mean_v": 0.031, "pm_minus_kalshi_mean": 0.012},
}
STUB_CAL = {"buckets": [{"source": "kalshi_outright", "lo": 0.3, "hi": 0.4, "n": 12, "mean_p": 0.35,
                         "freq": 0.33}],
            "v_buckets": [{"lo": 0.6, "hi": 0.7, "n": 8, "mean_v": 0.03}],
            "brier": {"kalshi_outright": 0.11}, "params": {"v:0.60-0.70": 0.03}}


@pytest.fixture
def stub_analysis(monkeypatch):
    mod = types.ModuleType("hedge_scanner.analysis")
    mod.tournament_report = lambda con, t: {**STUB_REPORT, "tournament": t}
    mod.calibration_report = lambda con, backtest_dir=None: STUB_CAL
    monkeypatch.setitem(sys.modules, "hedge_scanner.analysis", mod)
    import hedge_scanner  # noqa: PLC0415

    monkeypatch.setattr(hedge_scanner, "analysis", mod, raising=False)
    return mod


def test_analysis_renders_contract_dicts(ro, stub_analysis):
    out = D.analysis(ro, CFP)
    assert out["available"] and out["tournament"] == STUB_REPORT and out["calibration"] == STUB_CAL
    assert D.analysis(ro, None)["tournament"] is None


def test_analysis_error_inside_module_is_contained(ro, stub_analysis):
    stub_analysis.calibration_report = lambda con: 1 / 0
    out = D.analysis(ro, CFP)
    assert not out["available"] and out["message"].startswith("Аналіз ще недоступний")


# ---------------------------------------------------------------- HTTP

@pytest.fixture
def base_url(db):
    httpd = S.make_server(db, "127.0.0.1", 0)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers.get("Content-Type"), r.read().decode("utf-8")


@pytest.mark.parametrize("path", [
    "/api/overview", "/api/scanner", "/api/positions", "/api/participants?tournament=CFP+2026",
    "/api/history?tournament=CFP%202026&participant=Georgia%20Bulldogs", "/api/matches?tournament=CFP+2026",
    "/api/analysis?tournament=CFP+2026",
])
def test_api_endpoints_return_json(base_url, path, db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    status, ctype, body = get(base_url + path)
    assert status == 200 and ctype.startswith("application/json")
    json.loads(body)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before   # nothing written


def test_api_values_over_http(base_url):
    h = json.loads(get(base_url + "/api/history?tournament=CFP+2026&participant=Georgia+Bulldogs")[2])
    assert len(h["pm"]) == 2 and h["verdict_changes"][-1]["verdict"] == "🟢 Кандидат"


@pytest.mark.parametrize(("path", "ctype"), [("/", "text/html"), ("/app.js", "text/javascript"),
                                             ("/style.css", "text/css")])
def test_static_files_and_no_cdn(base_url, path, ctype):
    status, got, body = get(base_url + path)
    assert status == 200 and got.startswith(ctype)
    assert "cdn" not in body.lower() and 'src="http' not in body and 'href="http' not in body


def test_index_has_disclaimer_and_tabs(base_url):
    body = get(base_url + "/")[2]
    assert "Скринінг, не торговий сигнал. Рішення і виконання — вручну." in body
    for tab in ("Сканер", "Історія", "Матчі", "Позиції", "Аналіз"):
        assert tab in body


def test_unknown_and_write_methods_rejected(base_url):
    with pytest.raises(urllib.error.HTTPError) as e:
        get(base_url + "/api/nope")
    assert e.value.code == 404
    req = urllib.request.Request(base_url + "/api/scanner", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 405


def test_default_bind_is_localhost():
    assert S.DEFAULT_HOST == "127.0.0.1" and S.DEFAULT_PORT == 8765


# ---------------------------------------------------------------- export + CLI

def test_export_is_self_contained(db, tmp_path, stub_analysis):
    out = S.export_html(db, tmp_path / "report.html")
    html = out.read_text(encoding="utf-8")
    assert "window.__DATA__" in html and 'src="app.js"' not in html and "style.css" not in html
    assert "Скринінг, не торговий сигнал" in html
    payload = html.split("window.__DATA__ = ", 1)[1].split(";</script>", 1)[0]
    data = json.loads(payload.replace("<\\/", "</"))
    assert data["history"][CFP + S.SEP + "Georgia Bulldogs"]["m"]
    assert data["scanner"][""]["last_scan"] == T2.isoformat()
    assert data["analysis"][CFP]["tournament"]["winner"] == "Indiana Hoosiers"


def test_export_escapes_script_end(tmp_path):
    path = tmp_path / "x.db"
    con = storage.connect(path)
    storage.save_signal(con, _signal("</script><b>x", "🔴 Ні", T1))
    con.close()
    html = S.export_html(path, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "</script><b>" not in html


def test_cli_dashboard_export_and_missing_db(db, tmp_path, capsys):
    out = tmp_path / "r.html"
    assert main(["--db", str(db), "dashboard", "--export", str(out)]) == 0
    assert out.exists()
    assert main(["dashboard", "--db", str(tmp_path / "none.db"), "--export", str(out)]) == 2
    assert "не знайдена" in capsys.readouterr().err


def test_demo_db_script_builds_a_browsable_db(tmp_path):
    import importlib.util  # noqa: PLC0415

    script = Path(__file__).parent.parent / "scripts" / "demo_db.py"
    spec = importlib.util.spec_from_file_location("demo_db", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    con = D.open_ro(mod.build(tmp_path / "demo.db"))
    assert {r["verdict"][0] for r in D.scanner(con)["rows"]} >= {"🟢", "🔴"}
    h = D.history(con, "CFP 2026", "Georgia Bulldogs")
    assert len(h["m"]) == mod.STEPS and len(h["verdict_changes"]) >= 2
    assert D.matches(con, "CFP 2026") and D.positions(con)[0]["state"] == "rolling"
    con.close()


def test_tournaments_with_data_come_first(tmp_path):
    from hedge_scanner import storage as S  # noqa: PLC0415
    from hedge_scanner.dashboard.data import tournaments  # noqa: PLC0415
    from hedge_scanner.models import Quote  # noqa: PLC0415

    con = S.connect(tmp_path / "t.db")
    S.upsert_tournament(con, {"name": "AAA empty"})
    tid = S.upsert_tournament(con, {"name": "ZZZ with data"})
    pid = S.upsert_participant(con, tid, "X")
    S.save_snapshot(con, "kalshi", "M-1", "outright", pid, Quote(0.4, 0.41), "2026-12-04T00:00:00+00:00")
    assert tournaments(con)[0] == "ZZZ with data"
