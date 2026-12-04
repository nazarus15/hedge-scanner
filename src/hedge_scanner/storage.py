"""SQLite storage (stdlib). Swap to Postgres later via the same table layout."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .models import Quote, Signal

SCHEMA = """
CREATE TABLE IF NOT EXISTS tournaments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    sport TEXT,
    format TEXT,
    pm_slug TEXT,
    kalshi_outright_series TEXT,
    kalshi_match_series TEXT,
    starts_at TEXT,
    ends_at TEXT
);
CREATE TABLE IF NOT EXISTS participants (
    id INTEGER PRIMARY KEY,
    tournament_id INTEGER REFERENCES tournaments(id),
    canonical_name TEXT NOT NULL,
    aliases TEXT DEFAULT '[]',
    eliminated INTEGER DEFAULT 0,
    UNIQUE (tournament_id, canonical_name)
);
CREATE TABLE IF NOT EXISTS markets (
    id INTEGER PRIMARY KEY,
    venue TEXT NOT NULL,
    market_id TEXT NOT NULL,
    kind TEXT CHECK (kind IN ('outright', 'match')),
    participant_id INTEGER REFERENCES participants(id),
    url TEXT,
    UNIQUE (venue, market_id)
);
CREATE TABLE IF NOT EXISTS price_snapshots (
    market_pk INTEGER REFERENCES markets(id),
    ts TEXT NOT NULL,
    bid REAL, ask REAL, last REAL, liquidity REAL,
    PRIMARY KEY (market_pk, ts)
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    tournament TEXT, participant TEXT, matches_left INTEGER,
    yes_pm_bid REAL, p_title REAL, p_source TEXT,
    overvaluation REAL, required REAL, roi_if_wins REAL, ev REAL,
    verdict TEXT, notes TEXT
);
-- Telegram alert log for de-duplication (notify.should_alert); ts is UTC ISO-8601.
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    tournament TEXT NOT NULL, participant TEXT NOT NULL, verdict TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS alerts_key ON alerts (tournament, participant, ts);
-- Manual position journal: the tool never places orders.
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY,
    signal_id INTEGER REFERENCES signals(id),
    state TEXT CHECK (state IN ('planned','no_bought','rolling','won','lost','closed_early')),
    budget REAL, no_price REAL, opened_at TEXT, closed_at TEXT, pnl REAL
);
CREATE TABLE IF NOT EXISTS bets (
    id INTEGER PRIMARY KEY,
    position_id INTEGER REFERENCES positions(id),
    round_no INTEGER, kalshi_ticker TEXT, price REAL, stake REAL,
    result TEXT CHECK (result IN ('pending','won','lost')), ts TEXT
);
-- Every position state transition, with timestamp (positions.py).
CREATE TABLE IF NOT EXISTS position_events (
    id INTEGER PRIMARY KEY,
    position_id INTEGER NOT NULL REFERENCES positions(id),
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    from_state TEXT, to_state TEXT NOT NULL,
    round_no INTEGER, bank REAL, pnl REAL,
    details TEXT DEFAULT '{}'
);
-- Events selected for full odds-history collection (docs/HISTORY.md).
CREATE TABLE IF NOT EXISTS watchlist (
    tournament TEXT PRIMARY KEY,          -- tournaments.name (config name)
    added_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    note TEXT
);
-- Settlement of every market we stored quotes for: the ground truth for post-factum analysis.
CREATE TABLE IF NOT EXISTS market_results (
    market_pk INTEGER PRIMARY KEY REFERENCES markets(id),
    result TEXT NOT NULL CHECK (result IN ('yes', 'no', 'void')),
    settled_at TEXT,
    source TEXT                           -- 'kalshi' | 'polymarket' | 'manual'
);
-- Parameters learned from finished tracked events (analysis.py); read by scan when enabled.
CREATE TABLE IF NOT EXISTS calibration (
    key TEXT PRIMARY KEY,                 -- e.g. 'v:0.60-0.70', 'pbias:kalshi_outright:0.30-0.40'
    value REAL NOT NULL,
    n INTEGER NOT NULL,                   -- observations behind the value
    updated_at TEXT NOT NULL,
    details TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS snapshots_ts ON price_snapshots (ts);
"""

# Columns added after the first schema version; applied with ALTER TABLE on old databases too.
_ADDED_COLUMNS = {
    "positions": {"tournament": "TEXT", "participant": "TEXT", "no_shares": "REAL"},
    # market metadata for history/analysis (docs/HISTORY.md)
    "markets": {"tournament_id": "INTEGER", "event_id": "TEXT", "side": "TEXT", "opponent": "TEXT",
                "title": "TEXT", "starts_at": "TEXT", "closes_at": "TEXT"},
    # scan output shown by the dashboard (liquidity depth, ranking, link)
    "signals": {"max_budget": "REAL", "days_locked": "REAL", "ev_per_day": "REAL", "url": "TEXT"},
}


def _migrate(con: sqlite3.Connection) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols.items():
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    con.commit()


def connect(path: str | Path = "data/scanner.db") -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def save_signal(con: sqlite3.Connection, s: Signal) -> int:
    cur = con.execute(
        """INSERT INTO signals (ts, tournament, participant, matches_left, yes_pm_bid, p_title,
           p_source, overvaluation, required, roi_if_wins, ev, verdict, notes,
           max_budget, days_locked, ev_per_day, url)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (s.created_at.isoformat(), s.tournament, s.participant, s.matches_left, s.yes_pm_bid,
         s.p_title, s.p_source, s.overvaluation, s.required, s.roi_if_wins, s.ev, s.verdict,
         json.dumps(s.notes, ensure_ascii=False), s.max_budget, s.days_locked, s.ev_per_day, s.url),
    )
    con.commit()
    return cur.lastrowid


_TOURNAMENT_COLS = ("sport", "format", "pm_slug", "kalshi_outright_series", "kalshi_match_series",
                    "starts_at", "ends_at")


def _iso(x) -> str | None:
    return None if x is None else (x.isoformat() if hasattr(x, "isoformat") else str(x))


def upsert_tournament(con: sqlite3.Connection, t: dict) -> int:
    """Insert or update a tournament by name (config dict). Fields absent in `t` keep their stored value."""
    vals = {c: _iso(t[c]) if c in ("starts_at", "ends_at") else t[c] for c in _TOURNAMENT_COLS if c in t}
    con.execute("INSERT OR IGNORE INTO tournaments (name) VALUES (?)", (t["name"],))
    if vals:
        sets = ", ".join(f"{c}=?" for c in vals)  # column names come from the fixed whitelist above
        con.execute(f"UPDATE tournaments SET {sets} WHERE name=?", (*vals.values(), t["name"]))
    con.commit()
    return con.execute("SELECT id FROM tournaments WHERE name=?", (t["name"],)).fetchone()[0]


def upsert_participant(con: sqlite3.Connection, tournament_id: int, canonical_name: str,
                       aliases: list[str] | None = None) -> int:
    con.execute("INSERT OR IGNORE INTO participants (tournament_id, canonical_name) VALUES (?,?)",
                (tournament_id, canonical_name))
    if aliases is not None:
        con.execute("UPDATE participants SET aliases=? WHERE tournament_id=? AND canonical_name=?",
                    (json.dumps(list(aliases), ensure_ascii=False), tournament_id, canonical_name))
    con.commit()
    return con.execute("SELECT id FROM participants WHERE tournament_id=? AND canonical_name=?",
                       (tournament_id, canonical_name)).fetchone()[0]


_MARKET_META = ("tournament_id", "event_id", "side", "opponent", "title", "starts_at", "closes_at")


def upsert_market(con: sqlite3.Connection, venue: str, market_id: str, kind: str,  # noqa: PLR0917
                  participant_id: int | None = None, url: str | None = None, **meta) -> int:
    """Insert or update a market by (venue, market_id). None values never overwrite stored ones.

    Optional metadata (docs/HISTORY.md): tournament_id, event_id, side, opponent, title,
    starts_at, closes_at (datetimes are stored as UTC ISO strings).
    """
    if kind not in ("outright", "match"):
        raise ValueError(f"unknown market kind: {kind!r}")
    unknown = set(meta) - set(_MARKET_META)
    if unknown:
        raise TypeError(f"unknown market metadata: {sorted(unknown)}")
    con.execute("INSERT OR IGNORE INTO markets (venue, market_id, kind) VALUES (?,?,?)",
                (str(venue), market_id, kind))
    cols = [c for c in _MARKET_META if meta.get(c) is not None]
    extra = "".join(f", {c}=COALESCE(?, {c})" for c in cols)  # names from the fixed whitelist
    con.execute(
        f"""UPDATE markets SET kind=?, participant_id=COALESCE(?, participant_id), url=COALESCE(?, url){extra}
           WHERE venue=? AND market_id=?""",
        (kind, participant_id, url, *(_iso(meta[c]) for c in cols), str(venue), market_id),
    )
    con.commit()
    return con.execute("SELECT id FROM markets WHERE venue=? AND market_id=?",
                       (str(venue), market_id)).fetchone()[0]


def save_snapshot(con: sqlite3.Connection, venue: str, market_id: str, kind: str,  # noqa: PLR0917
                  participant: int | None, quote: Quote, ts: datetime | str, **meta) -> int:
    """Store one price snapshot. `participant` is a participants.id (or None if not matched yet).

    `meta` is passed to upsert_market (market metadata). Returns the market primary key.
    Re-saving the same (market, ts) overwrites that row.
    """
    pk = upsert_market(con, venue, market_id, kind, participant, **meta)
    con.execute(
        "INSERT OR REPLACE INTO price_snapshots (market_pk, ts, bid, ask, last, liquidity) "
        "VALUES (?,?,?,?,?,?)",
        (pk, _iso(ts), quote.bid, quote.ask, quote.last, quote.liquidity_usd),
    )
    con.commit()
    return pk


# ---------------------------------------------------------------- watchlist (docs/HISTORY.md)

def watch_add(con: sqlite3.Connection, tournament: str, note: str | None = None,
              now: datetime | str | None = None) -> None:
    """Add (or re-activate) a tournament for full odds-history collection."""
    ts = _iso(now or datetime.now(UTC))
    con.execute("INSERT OR IGNORE INTO watchlist (tournament, added_at, active, note) VALUES (?,?,1,?)",
                (tournament, ts, note))
    con.execute("UPDATE watchlist SET active=1, note=COALESCE(?, note) WHERE tournament=?",
                (note, tournament))
    con.commit()


def watch_remove(con: sqlite3.Connection, tournament: str) -> bool:
    """Stop collecting (history already stored is kept). Returns False if it was not watched."""
    cur = con.execute("UPDATE watchlist SET active=0 WHERE tournament=? AND active=1", (tournament,))
    con.commit()
    return cur.rowcount > 0


def watch_list(con: sqlite3.Connection, active_only: bool = True) -> list[dict]:
    q = "SELECT tournament, added_at, active, note FROM watchlist"
    if active_only:
        q += " WHERE active=1"
    return [{"tournament": t, "added_at": a, "active": bool(ac), "note": n}
            for t, a, ac, n in con.execute(q + " ORDER BY added_at, tournament")]
