"""SQLite store (data/arb.db): scan runs, found opportunities, sent alerts and paper positions."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_DB = "data/arb.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, stats TEXT, health TEXT, spots TEXT
);
CREATE TABLE IF NOT EXISTS opportunities (
  run_id INTEGER NOT NULL, key TEXT NOT NULL, strategy TEXT, coin TEXT, apr REAL, min_profit REAL,
  capital REAL, passed INTEGER, data TEXT, PRIMARY KEY (run_id, key)
);
CREATE INDEX IF NOT EXISTS opp_key ON opportunities(key);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, ts TEXT NOT NULL, apr REAL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS channel_seen (key TEXT PRIMARY KEY, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS paper_positions (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL, opened TEXT NOT NULL, status TEXT NOT NULL,
  plan TEXT NOT NULL, closed TEXT, pnl REAL, mtm REAL, events TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS deals (anchor TEXT PRIMARY KEY, ts TEXT NOT NULL, key TEXT, plan TEXT NOT NULL);
-- the owner's positions, every scan: value now, spot, the price of each leg (for the chart and stats)
CREATE TABLE IF NOT EXISTS marks (pid INTEGER NOT NULL, ts TEXT NOT NULL, mtm REAL, spot REAL,
  bet REAL, opt REAL);
CREATE INDEX IF NOT EXISTS marks_pid ON marks(pid);
-- actions written by the trade page (branch `owner`, actions.json), each applied once
CREATE TABLE IF NOT EXISTS applied (id TEXT PRIMARY KEY, ts TEXT NOT NULL, ok INTEGER, result TEXT);
-- resolution text of the markets the deals use (kept once, not in every run)
CREATE TABLE IF NOT EXISTS rules (key TEXT PRIMARY KEY, ts TEXT NOT NULL, text TEXT NOT NULL);
"""
# columns added after the first release (sqlite has no ADD COLUMN IF NOT EXISTS)
MIGRATIONS = [("paper_positions", "source", "TEXT DEFAULT 'auto'"),   # auto | manual (the owner entered it)
              ("paper_positions", "chat_id", "TEXT"),
              ("paper_positions", "cid", "TEXT"),           # the trade page's own id of the position
              ("paper_positions", "verify", "TEXT")]        # verify.py: how it settled, checked


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def connect(path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:
        if col not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    return db


def _default(o):
    if isinstance(o, datetime):
        return iso(o)
    raise TypeError(type(o))


def dumps(x) -> str:
    return json.dumps(x, default=_default, ensure_ascii=False)


def save_run(db: sqlite3.Connection, res) -> int:
    # deal lifetime: carried over while the deal passes in consecutive scans
    prev = last_run(db)
    since = {}
    if prev:
        q = "SELECT key, data FROM opportunities WHERE run_id = ? AND passed = 1"
        for r in db.execute(q, (prev["id"],)):
            since[r["key"]] = json.loads(r["data"]).get("since") or prev["ts"]
    for o in (res.opportunities + res.cross + getattr(res, "digital", []) + getattr(res, "ladder", [])
              + getattr(res, "mirror", []) + getattr(res, "futures", [])):
        o.since = since.get(o.key) or iso(res.started)
    cur = db.execute("INSERT INTO runs(ts, stats, health, spots) VALUES (?,?,?,?)",
                     (iso(res.started), dumps(res.stats), dumps(res.health), dumps(res.spots)))
    run_id = cur.lastrowid
    good = (res.opportunities + res.cross + getattr(res, "digital", []) + getattr(res, "ladder", [])
            + getattr(res, "mirror", []) + getattr(res, "futures", []))
    rows = [(o, 1) for o in good] + [(o, 0) for o in res.rejected]
    for o, passed in rows:
        db.execute("INSERT OR REPLACE INTO opportunities VALUES (?,?,?,?,?,?,?,?,?)",
                   (run_id, o.key, o.strategy, o.coin, o.apr, o.min_profit, o.capital, passed,
                    dumps(o.to_dict())))
    db.commit()
    return run_id


SLIM_KEYS = ("strategy", "coin", "key", "anchor", "since", "apr", "min_profit", "capital", "days")


def prune(db: sqlite3.Connection, keep_days: float = 14.0, now: datetime | None = None) -> None:
    """Keep the DB small for the `data` branch (a scan every 5 min = 288 runs a day).

    Runs older than keep_days go. Of the rest, only the last two keep the full deal data (books, ladder,
    plan): older ones keep the few fields that lifetimes / history read, and stats without vol_gaps.
    Rejected rows are kept for the last run only."""
    cutoff = iso((now or datetime.now(UTC)) - timedelta(days=keep_days))
    old = [r[0] for r in db.execute("SELECT id FROM runs WHERE ts < ?", (cutoff,))]
    for rid in old:
        db.execute("DELETE FROM opportunities WHERE run_id = ?", (rid,))
        db.execute("DELETE FROM runs WHERE id = ?", (rid,))
    last = db.execute("SELECT MAX(id) FROM runs").fetchone()[0] or 0
    db.execute("DELETE FROM opportunities WHERE passed = 0 AND run_id < ?", (last,))
    keep = last - 1
    for r in db.execute("SELECT run_id, key, data FROM opportunities WHERE run_id < ? AND length(data) > 600",
                        (keep,)).fetchall():
        d = json.loads(r["data"])
        slim = {k: d.get(k) for k in SLIM_KEYS}
        db.execute("UPDATE opportunities SET data = ? WHERE run_id = ? AND key = ?",
                   (dumps(slim), r["run_id"], r["key"]))
    q = "SELECT id, stats FROM runs WHERE id < ? AND stats LIKE '%vol_gaps%'"
    for r in db.execute(q, (keep,)).fetchall():
        st = json.loads(r["stats"] or "{}")
        st.pop("vol_gaps", None)
        db.execute("UPDATE runs SET stats = ? WHERE id = ?", (dumps(st), r["id"]))
    db.execute("DELETE FROM marks WHERE ts < ? AND rowid NOT IN (SELECT MIN(rowid) FROM marks "
               "GROUP BY pid, substr(ts, 1, 13))", (iso(datetime.now(UTC) - timedelta(days=2)),))
    db.execute("DELETE FROM rules WHERE ts < ?", (iso(datetime.now(UTC) - timedelta(days=keep_days)),))
    db.commit()
    db.execute("VACUUM")


def meta_get(db: sqlite3.Connection, k: str) -> str | None:
    r = db.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
    return r["v"] if r else None


def meta_set(db: sqlite3.Connection, k: str, v: str) -> None:
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))
    db.commit()


def alerted_recently(db: sqlite3.Connection, key: str, hours: float, now: datetime) -> bool:
    r = db.execute("SELECT ts FROM alerts WHERE key = ?", (key,)).fetchone()
    return bool(r) and datetime.fromisoformat(r["ts"]) > now - timedelta(hours=hours)


def mark_alerted(db: sqlite3.Connection, key: str, apr: float, now: datetime) -> None:
    db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?)", (key, iso(now), apr))
    db.commit()


def last_run(db: sqlite3.Connection) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()


def previous_run(db: sqlite3.Connection, run_id: int):
    return db.execute("SELECT id, ts FROM runs WHERE id < ? ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()


def run_opportunities(db: sqlite3.Connection, run_id: int) -> list[dict]:
    rows = db.execute("SELECT data, passed FROM opportunities WHERE run_id = ? ORDER BY apr DESC", (run_id,))
    return [dict(json.loads(r["data"]), passed=bool(r["passed"])) for r in rows]


def lifetimes(db: sqlite3.Connection, days: float = 3.0) -> dict:
    """How long deals keep passing in consecutive scans (ended runs only): {n, median_min, single_share}.
    The question it answers: is there time to place the orders by hand?"""
    since = iso(datetime.now(UTC) - timedelta(days=days))
    runs = [(r["id"], datetime.fromisoformat(r["ts"])) for r in
            db.execute("SELECT id, ts FROM runs WHERE ts >= ? ORDER BY id", (since,))]
    if len(runs) < 2:
        return {"n": 0}
    pos = {rid: i for i, (rid, _) in enumerate(runs)}
    seen: dict[str, list[int]] = {}
    q = ("SELECT run_id, key FROM opportunities WHERE passed = 1 "
         "AND strategy NOT IN ('mirror_hedge', 'futures_hedge') "
         "AND run_id >= ?")
    for r in db.execute(q, (runs[0][0],)):
        if r["run_id"] in pos:
            seen.setdefault(r["key"], []).append(pos[r["run_id"]])
    ended = []
    for idx in seen.values():
        idx.sort()
        start = prev = idx[0]
        for x in [*idx[1:], None]:
            if x is not None and x == prev + 1:
                prev = x
                continue
            if prev < len(runs) - 1:          # the streak ended before the last scan
                ended.append((runs[prev][1] - runs[start][1]).total_seconds() / 60.0)
            if x is not None:
                start = prev = x
    if not ended:
        return {"n": 0}
    ended.sort()
    return {"n": len(ended), "median_min": ended[len(ended) // 2],
            "single_share": sum(1 for x in ended if x == 0) / len(ended)}


def history(db: sqlite3.Connection, days: float = 7.0) -> list[sqlite3.Row]:
    """Per-run counts for the trend table."""
    cutoff = iso(datetime.now(UTC) - timedelta(days=days))
    return db.execute(
        "SELECT r.ts, r.stats, SUM(o.passed) AS n, MAX(CASE WHEN o.passed=1 THEN o.apr END) AS best "
        "FROM runs r LEFT JOIN opportunities o ON o.run_id = r.id "
        "AND o.strategy NOT IN ('mirror_hedge', 'futures_hedge') "
        "WHERE r.ts >= ? "
        "GROUP BY r.id ORDER BY r.id DESC LIMIT 200", (cutoff,)).fetchall()


# ---------- paper positions ----------

def cache_deals(db: sqlite3.Connection, items: list[tuple[str, str, dict]], now: datetime,
                keep_hours: float = 48.0) -> None:
    """(anchor, key, full-size plan) of every deal shown now: "I entered" works after the deal is gone."""
    for anchor, key, plan in items:
        db.execute("INSERT OR REPLACE INTO deals(anchor, ts, key, plan) VALUES (?,?,?,?)",
                   (anchor, iso(now), key, dumps(plan)))
    db.execute("DELETE FROM deals WHERE ts < ?", (iso(now - timedelta(hours=keep_hours)),))
    db.commit()


def get_deal(db: sqlite3.Connection, anchor: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM deals WHERE anchor = ?", (anchor,)).fetchone()


def my_positions(db: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM paper_positions WHERE source = 'manual' ORDER BY id DESC LIMIT ?",
                      (limit,)).fetchall()


def by_cid(db: sqlite3.Connection, cid: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM paper_positions WHERE cid = ?", (cid,)).fetchone()


def applied_ids(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT id FROM applied")}


def mark_applied(db: sqlite3.Connection, aid: str, now: datetime, ok: bool, result: str) -> None:
    db.execute("INSERT OR REPLACE INTO applied(id, ts, ok, result) VALUES (?,?,?,?)",
               (aid, iso(now), int(ok), result))
    db.commit()


def applied_rows(db: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM applied ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()


def get_position(db: sqlite3.Connection, pid: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM paper_positions WHERE id = ?", (pid,)).fetchone()


def add_mark(db: sqlite3.Connection, pid: int, now: datetime, mtm: float | None, spot: float | None,  # noqa: PLR0917
             bet: float | None = None, opt: float | None = None) -> None:
    db.execute("INSERT INTO marks(pid, ts, mtm, spot, bet, opt) VALUES (?,?,?,?,?,?)",
               (pid, iso(now), mtm, spot, bet, opt))
    db.commit()


def get_marks(db: sqlite3.Connection, pid: int) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM marks WHERE pid = ? ORDER BY ts", (pid,)).fetchall()


def rescale_position(db: sqlite3.Connection, pid: int, plan: dict, now: datetime, note: str) -> None:
    update_plan(db, pid, plan)
    update_position(db, pid, event=note, now=now)


def open_positions(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM paper_positions WHERE status IN ('open', 'pending') "
                      "ORDER BY id").fetchall()


def all_positions(db: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    """Auto paper positions (opened by the scanner itself)."""
    return db.execute("SELECT * FROM paper_positions WHERE COALESCE(source, 'auto') = 'auto' "
                      "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def sim_positions(db: sqlite3.Connection, limit: int = 500) -> list[sqlite3.Row]:
    """Positions the scanner opened by itself in the short-expiry simulation."""
    return db.execute("SELECT * FROM paper_positions WHERE source = 'sim' ORDER BY id DESC LIMIT ?",
                      (limit,)).fetchall()


def ever_position(db: sqlite3.Connection, key: str, source: str) -> bool:
    return db.execute("SELECT 1 FROM paper_positions WHERE key = ? AND source = ?",
                      (key, source)).fetchone() is not None


def set_verify(db: sqlite3.Connection, pid: int, v: dict) -> None:
    db.execute("UPDATE paper_positions SET verify = ? WHERE id = ?", (dumps(v), pid))
    db.commit()


def save_rules(db: sqlite3.Connection, texts: dict[str, str], now: datetime) -> None:
    for k, t in texts.items():
        if t:
            db.execute("INSERT INTO rules(key, ts, text) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
                       "SET ts = excluded.ts, text = excluded.text", (k, iso(now), t))
    db.commit()


def get_rules(db: sqlite3.Connection) -> dict[str, str]:
    return {r["key"]: r["text"] for r in db.execute("SELECT key, text FROM rules")}


def same_level_open(db: sqlite3.Connection, plan: dict, source: str) -> int:
    """Open positions of `source` on the same coin, direction, level and deadline day as `plan`: one move of
    the price settles all of them together (21.12: up to 5 simulations on SOL ↓40 at once)."""
    c = plan["contract"]
    return db.execute(
        "SELECT count(*) FROM paper_positions WHERE source = ? AND status IN ('open', 'pending') "
        "AND json_extract(plan, '$.coin') = ? AND json_extract(plan, '$.contract.kind') = ? "
        "AND json_extract(plan, '$.contract.level') = ? "
        "AND substr(json_extract(plan, '$.contract.window_end'), 1, 10) = ?",
        (source, plan["coin"], c["kind"], c["level"], (c.get("window_end") or "")[:10])).fetchone()[0]


def has_position(db: sqlite3.Connection, key: str) -> bool:
    return db.execute("SELECT 1 FROM paper_positions WHERE key = ? AND status IN ('open', 'pending')",
                      (key,)).fetchone() is not None


def insert_position(db: sqlite3.Connection, key: str, plan: dict, now: datetime, status: str = "open",  # noqa: PLR0917
                    source: str = "auto", chat_id: str | None = None, cid: str | None = None) -> int:
    cur = db.execute("INSERT INTO paper_positions(key, opened, status, plan, source, chat_id, cid) "
                     "VALUES (?,?,?,?,?,?,?)", (key, iso(now), status, dumps(plan), source, chat_id, cid))
    db.commit()
    return cur.lastrowid


def update_plan(db: sqlite3.Connection, pid: int, plan: dict) -> None:
    db.execute("UPDATE paper_positions SET plan = ? WHERE id = ?", (dumps(plan), pid))
    db.commit()


def update_position(db: sqlite3.Connection, pid: int, *, status: str | None = None, pnl: float | None = None,
                    mtm: float | None = None, event: str | None = None, now: datetime | None = None) -> None:
    row = db.execute("SELECT * FROM paper_positions WHERE id = ?", (pid,)).fetchone()
    events = json.loads(row["events"] or "[]")
    if event:
        events.append({"ts": iso(now or datetime.now(UTC)), "event": event})
    db.execute("UPDATE paper_positions SET status = ?, pnl = ?, mtm = ?, events = ?, closed = ? WHERE id = ?",
               (status or row["status"], pnl if pnl is not None else row["pnl"],
                mtm if mtm is not None else row["mtm"], dumps(events),
                iso(now or datetime.now(UTC)) if status and status != "open" else row["closed"], pid))
    db.commit()
