from datetime import UTC, datetime

import pytest

from hedge_scanner import sheets
from hedge_scanner.models import Signal


class WorksheetNotFound(Exception):  # noqa: N818 - mimics gspread's exception name
    pass


class FakeWorksheet:
    def __init__(self, title, values=None):
        self.title = title
        self.values = [list(r) for r in (values or [])]
        self.calls = []

    def clear(self):
        self.calls.append("clear")
        self.values = []

    def update(self, values, range_name=None, **kw):
        self.calls.append(("update", range_name, kw.get("value_input_option")))
        assert range_name == "A1"
        self.values = [list(r) for r in values]

    def append_rows(self, rows, **kw):
        self.calls.append(("append_rows", kw.get("value_input_option")))
        self.values.extend(list(r) for r in rows)

    def row_values(self, i):
        return self.values[i - 1] if len(self.values) >= i else []


class FakeSpreadsheet:
    def __init__(self, tabs):
        self.tabs = {t.title: t for t in tabs}
        self.requested = []

    def worksheet(self, title):
        self.requested.append(title)
        if title not in self.tabs:
            raise WorksheetNotFound(title)
        return self.tabs[title]

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = FakeWorksheet(title)
        return self.tabs[title]


def _sig(name="Georgia", verdict="🟢", **kw):
    return Signal(tournament="CFP 2026", participant=name, matches_left=3, yes_pm_bid=0.199,
                  p_title=0.155, p_source="kalshi_devig", overvaluation=1.284, required=1.08,
                  roi_if_wins=0.189, ev=0.0293, verdict=verdict, notes=["a", "b"],
                  created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC), **kw)


@pytest.fixture
def book():
    calc = FakeWorksheet("Калькулятор", [["B", "1000"], ["NO", "0.43"]])
    entry = FakeWorksheet("Точки входу", [["x"]])
    cal = FakeWorksheet("Календар 2027", [["y"]])
    scan = FakeWorksheet("Сканер", [["old", "row"], ["stale"]])
    pos = FakeWorksheet("Позиції", [])
    return FakeSpreadsheet([calc, entry, cal, scan, pos])


def test_forbidden_tab_raises(book):
    for title in ("Калькулятор", "Точки входу", "Календар 2027", "Sheet1"):
        with pytest.raises(sheets.ForbiddenTabError):
            sheets.get_worksheet(book, title)
    assert book.requested == []  # guard fires before touching the spreadsheet


def test_sync_scanner_overwrites_only_scanner(book):
    others = {t: [list(r) for r in ws.values] for t, ws in book.tabs.items() if t != "Сканер"}
    n = sheets.sync_scanner(book, [_sig(), _sig("Ohio State", "🟡", max_budget=2500.0, ev_per_day=0.0004,
                                                 url="https://polymarket.com/x")])
    assert n == 2
    ws = book.tabs["Сканер"]
    assert ws.values[0] == sheets.SCANNER_HEADER
    assert len(ws.values) == 3 and ["stale"] not in ws.values
    row = dict(zip(sheets.SCANNER_HEADER, ws.values[2], strict=True))
    assert row["Учасник"] == "Ohio State"
    assert row["YES PM bid"] == 0.199 and row["Макс. бюджет NO"] == 2500.0
    assert row["URL"] == "https://polymarket.com/x" and row["Примітки"] == "a; b"
    first = dict(zip(sheets.SCANNER_HEADER, ws.values[1], strict=True))
    assert first["Макс. бюджет NO"] == "" and first["Створено (UTC)"] == "2026-12-03T09:00:00+00:00"
    assert ws.calls[0] == "clear" and ws.calls[1][2] == "RAW"
    for t, vals in others.items():
        assert book.tabs[t].values == vals and book.tabs[t].calls == []
    assert set(book.requested) == {"Сканер"}


def test_append_positions_is_append_only(book):
    sheets.append_positions(book, [["2026-12-03", "CFP 2026", "Georgia", "no_bought"]])
    sheets.append_positions(book, [["2026-12-04", "CFP 2026", "Georgia", "rolling"]])
    ws = book.tabs["Позиції"]
    assert ws.values[0] == sheets.POSITIONS_HEADER  # header written once, on empty tab
    assert [r[3] for r in ws.values[1:]] == ["no_bought", "rolling"]
    assert all(c[0] == "append_rows" for c in ws.calls)
    assert book.tabs["Калькулятор"].calls == []


def test_missing_allowed_tab_is_created():
    book = FakeSpreadsheet([FakeWorksheet("Калькулятор", [["keep"]])])
    sheets.sync_scanner(book, [_sig()])
    assert book.tabs["Сканер"].values[0] == sheets.SCANNER_HEADER
    assert book.tabs["Калькулятор"].values == [["keep"]]


def test_open_spreadsheet_requires_env(monkeypatch):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    with pytest.raises(RuntimeError, match="GOOGLE_SERVICE_ACCOUNT_JSON"):
        sheets.open_spreadsheet()
