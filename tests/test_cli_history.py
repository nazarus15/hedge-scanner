"""CLI: watch / history / analyze (offline; collection uses fake clients)."""

import json

from test_analysis import build_db

from hedge_scanner import storage
from hedge_scanner.cli import main
from hedge_scanner.cli_history import collect_watched
from hedge_scanner.models import MatchMarket, OutrightMarket, Quote, Venue

CONFIG = """
use_calibration: false
tournaments:
  - name: "Mini Cup"
    format: knockout
    matches_left: 2
    pm_slug: mini
    kalshi_outright_series: KXMINI
    kalshi_match_series: KXMINIGAME
"""


def _args(tmp_path, *a):
    cfg = tmp_path / "t.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    return ["--config", str(cfg), "--db", str(tmp_path / "a.db"), *a]


def test_watch_add_list_remove(tmp_path, capsys):
    assert main(_args(tmp_path, "watch", "add", "Mini Cup", "--note", "x")) == 0
    assert main(_args(tmp_path, "watch", "add", "Unknown")) == 0
    out = capsys.readouterr().out
    assert "збираю повну історію" in out and "немає в" in out
    main(_args(tmp_path, "watch", "remove", "Unknown"))
    main(_args(tmp_path, "watch", "list"))
    out = capsys.readouterr().out
    assert "Mini Cup" in out and "Unknown" not in out.split("збір зупинено")[-1]
    assert main(_args(tmp_path, "watch", "add")) == 2          # tournament required


class FakePm:
    def outrights(self, slug):
        return [OutrightMarket(Venue.POLYMARKET, "Mini", "Alpha", Quote(.55, .56), "P-Alpha")]


class FakeKs:
    def outrights(self, series, name):
        return [OutrightMarket(Venue.KALSHI, name, "Alpha", Quote(.49, .51), "K-Alpha")]

    def open_matches(self, series):
        return [[MatchMarket(Venue.KALSHI, "E1", "E1-A", "Alpha", "Gamma", Quote(.7, .72)),
                 MatchMarket(Venue.KALSHI, "E1", "E1-G", "Gamma", "Alpha", Quote(.28, .3))]]


def test_collect_watched_only_watched(tmp_path):
    args = _args(tmp_path)
    cfg, db = args[1], args[3]
    assert collect_watched(cfg, db, clients=(FakePm(), FakeKs())) == 0
    storage.watch_add(storage.connect(db), "Mini Cup")
    assert collect_watched(cfg, db, clients=(FakePm(), FakeKs())) == 4
    con = storage.connect(db)
    assert con.execute("SELECT COUNT(*) FROM markets WHERE kind='match'").fetchone()[0] == 2


def test_analyze_and_export(tmp_path, capsys):
    build_db(tmp_path / "a.db")
    assert main(_args(tmp_path, "analyze", "Mini Cup")) == 0
    out = capsys.readouterr().out
    assert "переможець: Alpha" in out and "Рішення і виконання — вручну" in out
    assert main(_args(tmp_path, "analyze", "Mini Cup", "--json")) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["winner"] == "Alpha" and rep["summary"]["hit"] == 1
    assert main(_args(tmp_path, "analyze", "--calibration", "--update", "--no-backtest")) == 0
    assert "Оновлено" in capsys.readouterr().out
    out_path = tmp_path / "h" / "own.json"
    assert main(_args(tmp_path, "history", "export", "Mini Cup", "--out", str(out_path))) == 0
    assert json.loads(out_path.read_text(encoding="utf-8"))["source"] == "own_snapshots"
    assert main(_args(tmp_path, "analyze", "Nope")) == 2
