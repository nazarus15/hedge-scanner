"""Smoke test of `python -m hedge_scanner.backtest` on the committed datasets (offline)."""

from pathlib import Path

from hedge_scanner.backtest.__main__ import main

DATA = Path(__file__).resolve().parent.parent / "data" / "history"


def test_cli_prints_report_and_grid(capsys):
    assert main(["--data", str(DATA)]) == 0
    out = capsys.readouterr().out
    assert "Datasets: 12" in out
    assert "Summary" in out and "signals" in out
    assert "Sensitivity" in out
    # 5 thresholds x 3 v x 4 max n rows
    assert sum(1 for line in out.splitlines() if line.strip().endswith(tuple("0123456789"))
               and line.strip()[:1].isdigit() and "%" in line.split()[0]) == 60


def test_cli_variants_run(capsys):
    assert main(["--data", str(DATA), "--no-grid", "--devig", "all-mids", "--no-blackout",
                 "--threshold", "0", "--v", "0.015", "--max-n", "4"]) == 0
    assert "devig all-mids" in capsys.readouterr().out
