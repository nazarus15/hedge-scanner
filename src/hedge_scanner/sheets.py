"""Google Sheet sync (ROADMAP 1.7): tab «Сканер» is overwritten, tab «Позиції» is an append-only journal.

gspread is an optional extra (`pip install -e .[sheets]`), imported lazily. Credentials come from env only:
GOOGLE_SERVICE_ACCOUNT_JSON (path to the service-account key file) and GOOGLE_SHEET_ID.

Hard rule: only tabs in ALLOWED_TABS are ever opened for writing. «Калькулятор», «Точки входу»,
«Календар 2027» and anything else raise ForbiddenTabError before the spreadsheet is touched.
Values are written with value_input_option="RAW" so numbers stay numbers regardless of the sheet's
uk_UA locale (no formulas are written).
"""

from __future__ import annotations

import os

from .models import Signal

ALLOWED_TABS = frozenset({"Сканер", "Позиції"})
SCANNER_TAB = "Сканер"
POSITIONS_TAB = "Позиції"

SCANNER_HEADER = [
    "Турнір", "Учасник", "Матчів n", "YES PM bid", "NO", "p", "Джерело p", "Переоцінка m",
    "Потрібна ∏(1+v)", "ROI якщо виграє", "EV", "Вердикт", "Макс. бюджет NO", "Днів блокування",
    "EV/день", "URL", "Примітки", "Створено (UTC)",
]
POSITIONS_HEADER = [
    "Час (UTC)", "Турнір", "Учасник", "Подія", "Стан", "Раунд", "Тікер Kalshi", "Ціна", "Ставка",
    "Банк", "B (NO шейри)", "Ціна NO", "P&L", "Примітка",
]


class ForbiddenTabError(PermissionError):
    """Raised on any attempt to open a tab outside ALLOWED_TABS."""


def _guard(title: str) -> None:
    if title not in ALLOWED_TABS:
        raise ForbiddenTabError(f"writing to tab {title!r} is not allowed; allowed: {sorted(ALLOWED_TABS)}")


def get_worksheet(spreadsheet, title: str, rows: int = 1000, cols: int = 26):
    """Return an allowed worksheet, creating it if missing. Any other tab raises ForbiddenTabError."""
    _guard(title)
    try:
        return spreadsheet.worksheet(title)
    except Exception as e:  # gspread.WorksheetNotFound, without importing gspread here
        if type(e).__name__ != "WorksheetNotFound":
            raise
        _guard(title)
        return spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)


def _cell(x):
    return "" if x is None else x


def signal_row(s: Signal) -> list:
    return [_cell(v) for v in (
        s.tournament, s.participant, s.matches_left, s.yes_pm_bid, round(1 - s.yes_pm_bid, 6),
        s.p_title, s.p_source, s.overvaluation, s.required, s.roi_if_wins, s.ev, s.verdict,
        s.max_budget, s.days_locked, s.ev_per_day, s.url, "; ".join(s.notes), s.created_at.isoformat(),
    )]


def sync_scanner(spreadsheet, signals: list[Signal]) -> int:
    """Overwrite «Сканер»: header + one row per signal. Returns the number of signal rows written."""
    ws = get_worksheet(spreadsheet, SCANNER_TAB)
    values = [SCANNER_HEADER] + [signal_row(s) for s in signals]
    ws.clear()
    ws.update(values, "A1", value_input_option="RAW")
    return len(signals)


def append_positions(spreadsheet, rows: list[list]) -> int:
    """Append journal rows to «Позиції» (never rewrites existing rows). Header is added on an empty tab."""
    ws = get_worksheet(spreadsheet, POSITIONS_TAB)
    out = [[_cell(c) for c in r] for r in rows]
    if not ws.row_values(1):
        out.insert(0, POSITIONS_HEADER)
    if out:
        ws.append_rows(out, value_input_option="RAW")
    return len(rows)


def open_spreadsheet():
    """Open the sheet with a service account. Paths/ids come from env and are never printed."""
    key_path, sheet_id = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"), os.getenv("GOOGLE_SHEET_ID")
    if not key_path or not sheet_id:
        raise RuntimeError("set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_SHEET_ID in the environment")
    import gspread  # noqa: PLC0415

    return gspread.service_account(filename=key_path).open_by_key(sheet_id)
