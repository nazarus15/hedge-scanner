# ruff: noqa: E501 - one-off migration, SQL reads better unwrapped
"""Put back history that a run lost: merge an OLDER database into the current one.

On 18.12.2026 a network error made the workflow start an empty database and force-push it over the history
(fixed in collect.yml). The current database then holds only what came after. `merge(old_dir, data_dir)`
rebuilds data_dir/arb.db and data_dir/scanner.db as: the old database + everything the current one added,
with the current rows renumbered after the old ones. Rows that the empty restart only repeated are dropped:
  * a position whose (key, source) the old database already has (re-opened because the history was gone),
    and the manual positions replayed from the owner's old actions (same `cid`) - the old ones stay;
  * owner actions (`applied`) already applied in the old database (the replay failed on the empty one).
Idempotent: merging the same old database twice changes nothing more (rows already present are skipped).

    python -m crypto_arb.dbmerge OLD_DIR DATA_DIR
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path

LIVE_META = ("down:", "down_told:", "announced")   # meta keys whose current value is the live one


def _cols(db, schema: str, table: str) -> list[str]:
    return [r[1] for r in db.execute(f"PRAGMA {schema}.table_info({table})")]


def merge_arb(old: Path, cur: Path, out: Path) -> dict:
    """out = old + what cur added. Returns counts of the rows taken from cur."""
    tmp = out.with_suffix(".merging")
    shutil.copyfile(old, tmp)
    db = sqlite3.connect(tmp)
    db.execute("ATTACH ? AS c", (str(cur),))
    got: dict[str, int] = {}
    if db.execute("SELECT 1 FROM c.meta WHERE k = 'merged_from'").fetchone():
        db.close()
        tmp.unlink()
        return {"already": 1}

    # runs and their opportunities: renumbered after the old runs (skip runs at a time the old one has)
    off = db.execute("SELECT COALESCE(MAX(id), 0) FROM main.runs").fetchone()[0]
    have = {r[0] for r in db.execute("SELECT ts FROM main.runs")}
    runs = [r for r in db.execute("SELECT id, ts, stats, health, spots FROM c.runs ORDER BY id") if r[1] not in have]
    rmap = {r[0]: off + i + 1 for i, r in enumerate(runs)}
    db.executemany("INSERT INTO main.runs VALUES (?,?,?,?,?)", [(rmap[r[0]],) + tuple(r[1:]) for r in runs])
    oc = _cols(db, "c", "opportunities")
    rows = db.execute(f"SELECT {','.join(oc)} FROM c.opportunities").fetchall()
    ri = oc.index("run_id")
    opp = [tuple(rmap[v] if i == ri else v for i, v in enumerate(r)) for r in rows if r[ri] in rmap]
    db.executemany(f"INSERT OR IGNORE INTO main.opportunities ({','.join(oc)}) VALUES ({','.join('?' * len(oc))})",
                   opp)
    got["runs"], got["opportunities"] = len(runs), len(opp)

    # positions: drop the restart's duplicates, renumber the rest; their marks follow
    pc = _cols(db, "c", "paper_positions")
    seen = {(k, s) for k, s in db.execute("SELECT key, source FROM main.paper_positions")}
    cids = {c for (c,) in db.execute("SELECT cid FROM main.paper_positions WHERE cid IS NOT NULL")}
    poff = db.execute("SELECT COALESCE(MAX(id), 0) FROM main.paper_positions").fetchone()[0]
    pmap: dict[int, int] = {}
    keep = []
    for r in db.execute(f"SELECT {','.join(pc)} FROM c.paper_positions ORDER BY id").fetchall():
        d = dict(zip(pc, r, strict=True))
        if (d["key"], d["source"]) in seen or (d.get("cid") and d["cid"] in cids):
            continue
        pmap[d["id"]] = poff + len(pmap) + 1
        d["id"] = pmap[d["id"]]
        keep.append(tuple(d[k] for k in pc))
    db.executemany(f"INSERT INTO main.paper_positions ({','.join(pc)}) VALUES ({','.join('?' * len(pc))})", keep)
    marks = [(pmap[r[0]],) + tuple(r[1:]) for r in db.execute("SELECT pid, ts, mtm, spot, bet, opt FROM c.marks")
             if r[0] in pmap]
    db.executemany("INSERT INTO main.marks VALUES (?,?,?,?,?,?)", marks)
    got["positions"], got["marks"] = len(keep), len(marks)
    got["positions_dropped"] = db.execute("SELECT COUNT(*) FROM c.paper_positions").fetchone()[0] - len(keep)

    # keyed tables: the old row wins, except where the current one is newer by nature
    for t in ("alerts", "deals", "applied"):
        n0 = db.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0]
        db.execute(f"INSERT OR IGNORE INTO main.{t} SELECT * FROM c.{t}")
        got[t] = db.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0] - n0
    db.execute("INSERT OR REPLACE INTO main.rules SELECT * FROM c.rules")
    db.execute("""INSERT INTO main.channel_seen SELECT * FROM c.channel_seen WHERE true
                  ON CONFLICT(key) DO UPDATE SET first_seen = MIN(first_seen, excluded.first_seen),
                                                 last_seen = MAX(last_seen, excluded.last_seen)""")
    for k, v in db.execute("SELECT k, v FROM c.meta").fetchall():
        live = k.startswith(LIVE_META)
        db.execute(f"INSERT OR {'REPLACE' if live else 'IGNORE'} INTO main.meta VALUES (?, ?)", (k, v))
    db.execute("INSERT OR REPLACE INTO main.meta VALUES ('merged_from', ?)", (str(old),))
    db.commit()
    db.execute("DETACH c")
    db.close()
    tmp.replace(out)
    return got


def merge_scanner(old: Path, cur: Path, out: Path) -> dict:
    """Tournament collector: ids remapped by natural keys (tournament name, participant, venue market id)."""
    tmp = out.with_suffix(".merging")
    shutil.copyfile(old, tmp)
    db = sqlite3.connect(tmp)
    db.execute("ATTACH ? AS c", (str(cur),))
    got: dict[str, int] = {}
    tmap = {}
    for r in db.execute("SELECT * FROM c.tournaments").fetchall():
        db.execute("INSERT OR IGNORE INTO main.tournaments (name, sport, format, pm_slug, kalshi_outright_series, "
                   "kalshi_match_series, starts_at, ends_at) VALUES (?,?,?,?,?,?,?,?)", r[1:])
        tmap[r[0]] = db.execute("SELECT id FROM main.tournaments WHERE name = ?", (r[1],)).fetchone()[0]
    pmap = {}
    for r in db.execute("SELECT id, tournament_id, canonical_name, aliases, eliminated FROM c.participants").fetchall():
        t = tmap.get(r[1])
        db.execute("INSERT OR IGNORE INTO main.participants (tournament_id, canonical_name, aliases, eliminated) "
                   "VALUES (?,?,?,?)", (t, r[2], r[3], r[4]))
        db.execute("UPDATE main.participants SET eliminated = MAX(eliminated, ?) WHERE tournament_id IS ? AND "
                   "canonical_name = ?", (r[4], t, r[2]))
        pmap[r[0]] = db.execute("SELECT id FROM main.participants WHERE tournament_id IS ? AND canonical_name = ?",
                                (t, r[2])).fetchone()[0]
    mc = _cols(db, "c", "markets")
    mmap = {}
    for r in db.execute(f"SELECT {','.join(mc)} FROM c.markets").fetchall():
        d = dict(zip(mc, r, strict=True))
        cid = d.pop("id")
        d["participant_id"] = pmap.get(d["participant_id"])
        d["tournament_id"] = tmap.get(d["tournament_id"])
        db.execute(f"INSERT OR IGNORE INTO main.markets ({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                   tuple(d.values()))
        mmap[cid] = db.execute("SELECT id FROM main.markets WHERE venue = ? AND market_id = ?",
                               (d["venue"], d["market_id"])).fetchone()[0]
    n0 = db.execute("SELECT COUNT(*) FROM main.price_snapshots").fetchone()[0]
    db.executemany("INSERT OR IGNORE INTO main.price_snapshots VALUES (?,?,?,?,?,?)",
                   [(mmap[r[0]],) + tuple(r[1:]) for r in db.execute("SELECT * FROM c.price_snapshots")
                    if r[0] in mmap])
    got["snapshots"] = db.execute("SELECT COUNT(*) FROM main.price_snapshots").fetchone()[0] - n0
    db.executemany("INSERT OR IGNORE INTO main.market_results VALUES (?,?,?,?)",
                   [(mmap[r[0]],) + tuple(r[1:]) for r in db.execute("SELECT * FROM c.market_results")
                    if r[0] in mmap])
    have = {r[0] for r in db.execute("SELECT ts FROM main.signals")}
    sc = [c for c in _cols(db, "c", "signals") if c != "id"]
    sig = [r for r in db.execute(f"SELECT {','.join(sc)} FROM c.signals").fetchall() if r[0] not in have]
    db.executemany(f"INSERT INTO main.signals ({','.join(sc)}) VALUES ({','.join('?' * len(sc))})", sig)
    got["signals"] = len(sig)
    db.execute("INSERT OR IGNORE INTO main.watchlist SELECT * FROM c.watchlist")
    db.commit()
    db.execute("DETACH c")
    db.close()
    tmp.replace(out)
    return got


def merge(old_dir: Path, data_dir: Path) -> dict:
    old_dir, data_dir = Path(old_dir), Path(data_dir)
    out = {}
    if (old_dir / "arb.db").exists() and (data_dir / "arb.db").exists():
        out["arb"] = merge_arb(old_dir / "arb.db", data_dir / "arb.db", data_dir / "arb.db")
    if (old_dir / "scanner.db").exists() and (data_dir / "scanner.db").exists() and "already" not in out.get("arb", {}):
        out["scanner"] = merge_scanner(old_dir / "scanner.db", data_dir / "scanner.db", data_dir / "scanner.db")
    return out


if __name__ == "__main__":
    print(merge(Path(sys.argv[1]), Path(sys.argv[2])))
