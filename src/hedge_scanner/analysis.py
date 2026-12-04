"""Post-factum analysis of watched tournaments and calibration (docs/HISTORY.md — the contract).

Pure functions over the SQLite history (`history.py` collects it, `settle_markets` adds results);
the report dicts are JSON-compatible and rendered by the dashboard, so keep their keys stable.

Definitions (same as the live scan):
- kalshi_p at a snapshot = Kalshi outright devig from two-sided quotes with spread ≤ 5¢ and the
  field sum within FIELD_SUM_BAND (scan._kalshi_fair) over all Kalshi outrights of that snapshot run.
- pm_yes = Polymarket YES bid of the same run; m = pm_yes / kalshi_p.
- match v = (ask + fee(ask)) / p_fair − 1, ask = last quote ≥ 1 h before starts_at, p_fair = devig
  of both sides of the event at that snapshot (own two-sided mid if the other side is missing).
- realized_roi_if_entered: winner -> YES_entry / ∏(ask_i + fee_i) − 1 over its matches after the
  entry ts (entry skipped if a remaining match has no pre-match quote); losers -> 0.
"""

from __future__ import annotations

import bisect
import json
import re
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import fmean

from .models import OutrightMarket, Quote, Venue
from .pricing import price_with_fee
from .scan import _kalshi_fair, two_sided_mid

PRE_MATCH_LEAD = timedelta(hours=1)
V_BUCKETS = [(round(0.5 + i / 10, 2), round(0.6 + i / 10, 2)) for i in range(5)]   # favourite price
P_BUCKETS = [(round(i / 10, 2), round((i + 1) / 10, 2)) for i in range(10)]
MIN_OBS_P = 0.005           # an eliminated participant's p is ~0: not an observation
MAX_OBS_P = 0.99            # after the final the winner's p is ~1: not a forecast
BACKTEST_MIN_KEEP_P = 0.08  # data/history keeps participants once their p reached this (see below)
EXPORT_STEP = 3 * 3600


# ---------------------------------------------------------------- loading

def _tournament(con: sqlite3.Connection, name: str) -> dict:
    row = con.execute("SELECT id, name, format, pm_slug, kalshi_outright_series, kalshi_match_series, "
                      "starts_at, ends_at FROM tournaments WHERE name=?", (name,)).fetchone()
    if row is None:
        raise ValueError(f"турнір {name!r} не знайдено в базі (спершу watch add + history collect)")
    keys = ("id", "name", "format", "pm_slug", "kalshi_outright_series", "kalshi_match_series",
            "starts_at", "ends_at")
    return dict(zip(keys, row, strict=True))


class _Data:
    """All markets, snapshots and results of one tournament."""

    def __init__(self, con: sqlite3.Connection, t: dict):
        tid = t["id"]
        self.names = dict(con.execute("SELECT id, canonical_name FROM participants WHERE tournament_id=?",
                                      (tid,)).fetchall())
        rows = con.execute(
            "SELECT m.id, m.venue, m.market_id, m.kind, m.participant_id, m.side, m.event_id, m.opponent, "
            "m.starts_at, r.result, r.settled_at FROM markets m "
            "LEFT JOIN market_results r ON r.market_pk = m.id "
            "WHERE m.tournament_id = ? "
            "OR m.participant_id IN (SELECT id FROM participants WHERE tournament_id=?) "
            # unmatched Kalshi outrights of the series (no participant, no tournament_id from older
            # snapshot rows) are still part of the field sum, as in scan._kalshi_fair
            "OR (m.venue = 'kalshi' AND m.kind = 'outright' AND ? <> '' AND m.market_id LIKE ? || '-%')",
            (tid, tid, t.get("kalshi_outright_series") or "",
             t.get("kalshi_outright_series") or "")).fetchall()
        keys = ("pk", "venue", "market_id", "kind", "pid", "side", "event_id", "opponent", "starts_at",
                "result", "settled_at")
        self.markets = {r[0]: dict(zip(keys, r, strict=True)) for r in rows}
        self.snaps: dict[int, dict[str, Quote]] = defaultdict(dict)
        if self.markets:
            marks = ",".join("?" * len(self.markets))
            for pk, ts, bid, ask, last in con.execute(
                    f"SELECT market_pk, ts, bid, ask, last FROM price_snapshots WHERE market_pk IN ({marks})",
                    tuple(self.markets)):
                self.snaps[pk][ts] = Quote(bid, ask, last)
        self.window = (_day(t.get("starts_at")), _day(t.get("ends_at"), end=True))

    def of(self, venue: str, kind: str) -> list[dict]:
        return [m for m in self.markets.values() if m["venue"] == venue and m["kind"] == kind]

    def outright(self, venue: str, pid: int) -> dict | None:
        return next((m for m in self.of(venue, "outright") if m["pid"] == pid), None)


def _day(x, end: bool = False) -> str | None:
    if not x:
        return None
    d = datetime.fromisoformat(str(x)[:10]).replace(tzinfo=UTC)
    return (d + timedelta(days=2) if end else d).isoformat()   # US-evening finals are next-day UTC


def _won(result: str | None) -> bool | None:
    return {"yes": True, "no": False}.get(result or "")


def _kalshi_p_by_ts(d: _Data) -> dict[str, dict[int, float]]:
    """ts -> {kalshi market pk: devigged p} per snapshot run."""
    by_ts: dict[str, list[OutrightMarket]] = defaultdict(list)
    for m in d.of(Venue.KALSHI.value, "outright"):
        for ts, q in d.snaps[m["pk"]].items():
            by_ts[ts].append(OutrightMarket(Venue.KALSHI, "", str(m["pk"]), q, m["market_id"]))
    return {ts: {int(k): v for k, v in _kalshi_fair(ms).items()} for ts, ms in by_ts.items()}


# ---------------------------------------------------------------- matches

def _pre_match(d: _Data, m: dict) -> tuple[str | None, Quote | None]:
    """Last snapshot (ts, quote) of market m taken ≥ PRE_MATCH_LEAD before its start with an ask."""
    if not m["starts_at"]:
        return None, None
    limit = (datetime.fromisoformat(m["starts_at"]) - PRE_MATCH_LEAD).isoformat()
    ok = sorted(ts for ts, q in d.snaps[m["pk"]].items() if ts <= limit and q.ask)
    return (ok[-1], d.snaps[m["pk"]][ok[-1]]) if ok else (None, None)


def _match_rows(d: _Data) -> list[dict]:
    lo, hi = d.window
    by_event: dict[str, list[dict]] = defaultdict(list)
    for m in d.of(Venue.KALSHI.value, "match"):
        by_event[m["event_id"]].append(m)
    out = []
    for m in sorted(d.of(Venue.KALSHI.value, "match"), key=lambda m: (m["starts_at"] or "", m["market_id"])):
        if m["pid"] not in d.names:
            continue          # opponent outside the field: listed via the field side only
        others = [o for o in by_event[m["event_id"]] if o["pk"] != m["pk"]]
        if not others or not all(o["pid"] in d.names for o in others):
            continue          # opponent not in the tournament field: a different game (bowl, season)
        if m["starts_at"] and ((lo and m["starts_at"] < lo) or (hi and m["starts_at"] > hi)):
            continue          # not a tournament match (regular season etc.)
        ts, q = _pre_match(d, m)
        p_fair = v = None
        if q is not None:
            own = two_sided_mid(q)
            opp_q = next((d.snaps[o["pk"]].get(ts) for o in by_event[m["event_id"]] if o["pk"] != m["pk"]),
                         None)
            opp = two_sided_mid(opp_q) if opp_q else None
            if own is not None:
                p_fair = own / (own + opp) if opp else own
                v = price_with_fee(q.ask) / p_fair - 1.0 if 0 < q.ask < 1 else None
        out.append({"event_id": m["event_id"], "side": m["side"], "opponent": m["opponent"],
                    "starts_at": m["starts_at"], "ask_pre": q.ask if q else None,
                    "p_fair_pre": _r(p_fair), "v": _r(v), "won": _won(m["result"]),
                    "participant": d.names[m["pid"]], "quote_ts": ts, "bid_pre": q.bid if q else None,
                    "ticker": m["market_id"]})
    return out


def _r(x: float | None, nd: int = 4) -> float | None:
    return None if x is None else round(x, nd)


# ---------------------------------------------------------------- tournament report

def _winner(d: _Data) -> tuple[int | None, dict[int, bool | None]]:
    won: dict[int, bool | None] = {}
    for venue in (Venue.POLYMARKET.value, Venue.KALSHI.value):
        for m in d.of(venue, "outright"):
            if m["pid"] in d.names and _won(m["result"]) is not None and won.get(m["pid"]) is None:
                won[m["pid"]] = _won(m["result"])
    winner = next((pid for pid, w in won.items() if w), None)
    if winner is not None:
        won = {pid: pid == winner for pid in d.names}
    return winner, won


def tournament_report(con: sqlite3.Connection, tournament: str) -> dict:
    """Post-factum report of one tournament (format: docs/HISTORY.md)."""
    t = _tournament(con, tournament)
    d = _Data(con, t)
    kp = _kalshi_p_by_ts(d)
    winner, won = _winner(d)
    matches = _match_rows(d)
    sigs = con.execute("SELECT ts, participant, verdict, roi_if_wins FROM signals "
                       "WHERE tournament=? ORDER BY ts",
                       (tournament,)).fetchall()
    participants, diffs = [], []
    for pid, name in sorted(d.names.items(), key=lambda x: x[1]):
        pm = d.outright(Venue.POLYMARKET.value, pid)
        if pm is None:
            continue
        ko = d.outright(Venue.KALSHI.value, pid)
        aliases = {name} | {m["side"] for m in d.markets.values() if m["pid"] == pid and m["side"]}
        series = {"ts": [], "pm_yes": [], "kalshi_p": [], "m": []}
        for ts in sorted(d.snaps[pm["pk"]]):
            yes = d.snaps[pm["pk"]][ts].bid
            p = kp.get(ts, {}).get(ko["pk"]) if ko else None
            series["ts"].append(ts)
            series["pm_yes"].append(yes)
            series["kalshi_p"].append(_r(p))
            series["m"].append(_r(yes / p) if yes and p else None)
            if yes is not None and p is not None:
                diffs.append(yes - p)
        own_matches = [m for m in matches if m["participant"] == name]
        participants.append({
            "name": name, "won": won.get(pid),
            "series": series,
            "signals": [{"ts": ts, "verdict": v, "roi_pred": _r(roi)} for ts, part, v, roi in sigs
                        if part in aliases],
            "realized_roi_if_entered": _realized(series, own_matches, won.get(pid),
                                                 _settled_at(d, pid) if won.get(pid) else None),
        })
    vs = [m["v"] for m in matches if m["v"] is not None]
    green = {p["name"] for p in participants if any(s["verdict"].startswith("🟢") for s in p["signals"])}
    return {
        "tournament": tournament,
        "status": "finished" if winner is not None else "running",
        "winner": d.names.get(winner) if winner is not None else None,
        "participants": participants,
        "matches": [{k: m[k] for k in ("event_id", "side", "opponent", "starts_at", "ask_pre", "p_fair_pre",
                                       "v", "won")} for m in matches],
        "summary": {"signals": len(green),
                    "hit": sum(1 for p in participants if p["name"] in green and p["won"]),
                    "mean_v": _r(fmean(vs)) if vs else None,
                    "pm_minus_kalshi_mean": _r(fmean(diffs)) if diffs else None},
    }


FINAL_GAP = timedelta(hours=36)   # last stored match this long before the title settled = final missing


def _settled_at(d: _Data, pid: int) -> str | None:
    for venue in (Venue.KALSHI.value, Venue.POLYMARKET.value):
        m = d.outright(venue, pid)
        if m and m["result"] == "yes" and m["settled_at"]:
            return m["settled_at"]
    return None


def _final_missing(matches: list[dict], settled_at: str | None) -> bool:
    """The title settled long after the winner's last stored match: the final had no match market,
    so a product over the stored matches would leave out its cost (docs/HISTORY.md: not computed)."""
    if not settled_at:
        return False
    starts = [m["starts_at"] for m in matches if m["starts_at"]]
    if not starts:
        return True
    last = datetime.fromisoformat(max(starts))
    when = datetime.fromisoformat(settled_at.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when - last > FINAL_GAP


def _realized(series: dict, matches: list[dict], won: bool | None,
              settled_at: str | None = None) -> list[dict]:
    if won is None:
        return []
    if won and _final_missing(matches, settled_at):
        return []
    out = []
    for ts, yes in zip(series["ts"], series["pm_yes"], strict=True):
        if yes is None:
            continue
        if not won:
            out.append({"ts": ts, "roi": 0.0})
            continue
        rem = [m for m in matches if m["starts_at"] and m["starts_at"] > ts]
        if not rem or any(m["ask_pre"] is None for m in rem):
            continue
        cost = 1.0
        for m in rem:
            cost *= price_with_fee(m["ask_pre"])
        out.append({"ts": ts, "roi": _r(yes / cost - 1.0)})
    return out


# ---------------------------------------------------------------- calibration

def _bucket(x: float, buckets: list[tuple[float, float]]) -> tuple[float, float] | None:
    for lo, hi in buckets:
        if lo <= x < hi or (hi == buckets[-1][1] and x == hi):
            return lo, hi
    return None


def _key(lo: float, hi: float) -> str:
    return f"{lo:.2f}-{hi:.2f}"


def _daily(points: list[tuple[str, float]]) -> list[float]:
    """Last value of every UTC day (ts ISO strings or unix ints) - one observation per day."""
    by_day: dict[str, tuple] = {}
    for ts, v in sorted(points, key=lambda x: str(x[0]) if isinstance(x[0], str) else x[0]):
        day = (datetime.fromtimestamp(ts, UTC).date().isoformat() if isinstance(ts, int) else str(ts)[:10])
        by_day[day] = (ts, v)
    return [v for _, v in by_day.values()]


POBS = list[tuple[str, float, int, str]]   # (source, p, outcome 0/1, group = tournament:participant)
VOBS = list[tuple[float, float]]          # (p_fair, v)


def _own_observations(con: sqlite3.Connection) -> tuple[POBS, VOBS]:
    p_obs, v_obs = [], []
    for (name,) in con.execute("SELECT name FROM tournaments ORDER BY name").fetchall():
        rep = tournament_report(con, name)
        v_obs += [(m["p_fair_pre"], m["v"]) for m in rep["matches"] if m["v"] is not None]
        if rep["status"] != "finished":
            continue
        for p in rep["participants"]:
            o = int(bool(p["won"]))
            s = p["series"]
            for src, key in (("kalshi_outright", "kalshi_p"), ("polymarket", "pm_yes")):
                pts = [(ts, x) for ts, x in zip(s["ts"], s[key], strict=True)
                       if x and MIN_OBS_P < x < MAX_OBS_P]
                p_obs += [(src, x, o, f"{name}:{p['name']}") for x in _daily(pts)]
        # p of other sources (model, manual) as the scan saw it
        # signals whose p was already shifted by a stored p-bias are skipped: calibrating on them
        # would measure the leftover bias and overwrite the correction with it (feedback loop)
        sig_rows = con.execute("SELECT p_source, participant, ts, p_title FROM signals "
                               "WHERE tournament=? AND p_title IS NOT NULL "
                               "AND COALESCE(notes, '') NOT LIKE '%калібровано: p%'", (name,)).fetchall()
        won = {p["name"]: int(bool(p["won"])) for p in rep["participants"]}
        by: dict[tuple[str, str], list] = defaultdict(list)
        for src, part, ts, pt in sig_rows:
            if part in won and src not in ("kalshi_outright",):   # kalshi_outright already counted above
                by[(src, part)].append((ts, pt))
        for (src, part), pts in by.items():
            p_obs += [(src, x, won[part], f"{name}:{part}") for x in _daily(pts)]
    return p_obs, v_obs


def _backtest_observations(directory: str | Path, skip_slugs: frozenset = frozenset()) -> tuple[POBS, VOBS]:
    """Observations from data/history/*.json (own exports, `source` = own_snapshots, and datasets
    whose pm_slug is a tournament of the database are skipped: they are already counted).

    v is measured against the side's own mid (one side only, no devig), which is not the contract's
    p_fair; these v are returned for the report but never stored as calibration (see _observations).

    The datasets keep only participants whose Kalshi p reached 8 % somewhere in the window, which
    selects on the future; observations are therefore taken only from the first time p ≥ 8 %.
    """
    from .backtest.history import load_all  # noqa: PLC0415
    from .scan import FIELD_SUM_BAND, MAX_SPREAD  # noqa: PLC0415

    p_obs, v_obs = [], []
    for ds in load_all(directory):
        if ds.get("source") == "own_snapshots" or (ds.get("pm_slug") and ds["pm_slug"] in skip_slugs):
            continue
        winner = ds["winner"]["kalshi"]
        for name, pp in ds["participants"].items():
            o = int(name == winner)
            k_pts, pm_pts, started = [], [], False
            for ts, s, mid, yes in zip(ds["ts"], ds["field_sum"], pp["k_mid"], pp["pm_yes"], strict=True):
                if not s or mid is None or not FIELD_SUM_BAND[0] <= s <= FIELD_SUM_BAND[1]:
                    continue
                p = mid / s
                started = started or p >= BACKTEST_MIN_KEEP_P
                if not started or not MIN_OBS_P < p < MAX_OBS_P:
                    continue
                k_pts.append((ts, p))
                if yes is not None and MIN_OBS_P < yes < MAX_OBS_P:
                    pm_pts.append((ts, yes))
            grp = f"{ds['key']}:{name}"
            p_obs += [("kalshi_outright", x, o, grp) for x in _daily(k_pts)]
            p_obs += [("polymarket", x, o, grp) for x in _daily(pm_pts)]
        for m in ds.get("winner_matches", []):
            bid, ask = m.get("bid"), m.get("ask")
            if not bid or not ask or not 0 < bid <= ask < 1 or ask - bid > MAX_SPREAD:
                continue
            mid = (bid + ask) / 2
            v_obs.append((mid, price_with_fee(ask) / mid - 1.0))
    return p_obs, v_obs


MIN_TOURNAMENTS = 10   # a p-bias needs this many independent tournaments (one winner each)
BIAS_Z = 2.0           # ... and |bias| ≥ BIAS_Z · cluster-robust standard error


def _bias_stats(xs: list[tuple[float, int, str]]) -> dict:
    """Bias of a p bucket that respects the data's dependence structure.

    Each participant contributes one residual r_i = mean(o − p) over its daily samples (a participant
    with 60 days must not outweigh one with 3). Participants of one tournament are correlated (exactly
    one winner), so the standard error is cluster-robust by tournament:
        bias = mean_i r_i,  se = sqrt(T/(T−1) · Σ_t (Σ_{i∈t} (r_i − bias))²) / N.
    Groups are "<tournament>:<participant>".
    """
    per: dict[str, list[float]] = defaultdict(list)
    for p, o, g in xs:
        per[g].append(o - p)
    r = {g: fmean(v) for g, v in per.items()}
    n = len(r)
    bias = fmean(r.values())
    clusters: dict[str, float] = defaultdict(float)
    for g, ri in r.items():
        clusters[g.split(":", 1)[0]] += ri - bias
    t = len(clusters)
    se = (t / (t - 1) * sum(c * c for c in clusters.values())) ** 0.5 / n if t > 1 else None
    return {"bias": bias, "se": se, "tournaments": t, "n": n}   # se None: one tournament, unknown


def _aggregate(p_obs, v_obs) -> dict:
    buckets = []
    # n = independent observations: distinct (tournament, participant) in the bucket. Daily samples
    # of one participant are strongly correlated, so they only refine mean_p / freq (`samples`).
    for src in sorted({x[0] for x in p_obs}):
        for lo, hi in P_BUCKETS:
            xs = [(p, o, g) for s, p, o, g in p_obs if s == src and _bucket(p, P_BUCKETS) == (lo, hi)]
            if xs:
                st = _bias_stats(xs)
                buckets.append({"source": src, "lo": lo, "hi": hi, "n": len({g for _, _, g in xs}),
                                "samples": len(xs), "mean_p": _r(fmean(p for p, _, _ in xs)),
                                "freq": _r(fmean(o for _, o, _ in xs)),
                                "bias": _r(st["bias"]), "se": _r(st["se"]),
                                "tournaments": st["tournaments"]})
    v_buckets = []
    for lo, hi in V_BUCKETS:
        xs = [v for p, v in v_obs if p is not None and _bucket(p, V_BUCKETS) == (lo, hi)]
        if xs:
            v_buckets.append({"lo": lo, "hi": hi, "n": len(xs), "mean_v": _r(fmean(xs))})
    brier = {}
    for src in sorted({x[0] for x in p_obs}):
        xs = [(p - o) ** 2 for s, p, o, _ in p_obs if s == src]
        brier[src] = _r(fmean(xs))
    return {"buckets": buckets, "v_buckets": v_buckets, "brier": brier,
            "n_obs": {"p": len(p_obs), "v": len(v_obs)}}


def _observations(con, include_backtest_dir):
    """p observations from own data + backtest files; v only from own data (two-sided devig)."""
    p_obs, v_obs = _own_observations(con)
    if include_backtest_dir and Path(include_backtest_dir).is_dir():
        slugs = frozenset(s for (s,) in con.execute("SELECT pm_slug FROM tournaments") if s)
        bp, _bv = _backtest_observations(include_backtest_dir, slugs)
        p_obs = p_obs + bp
    return p_obs, v_obs


def calibration_report(con: sqlite3.Connection, include_backtest_dir: str | Path | None = None) -> dict:
    """Reliability buckets per p source, match-cost buckets, Brier scores and stored params."""
    rep = _aggregate(*_observations(con, include_backtest_dir))
    rep["params"] = dict(con.execute("SELECT key, value FROM calibration ORDER BY key").fetchall())
    return rep


def update_calibration(con: sqlite3.Connection, min_n: int = 30,
                       include_backtest_dir: str | Path | None = None,
                       now: datetime | None = None) -> dict[str, tuple[float, int]]:
    """Write `calibration` keys (docs/HISTORY.md). Returns {key: (value, n)}.

    v:<lo>-<hi>              mean match cost in the favourite-price bucket (every bucket with data;
                             the scan uses it only when n ≥ its own minimum)
    pbias:<src>:<lo>-<hi>    participant-weighted mean(result − p) (_bias_stats); stored as 0 unless
                             n ≥ min_n participants, ≥ MIN_TOURNAMENTS tournaments and
                             |bias| ≥ BIAS_Z · cluster-robust se (otherwise it is noise)
    Old v:/pbias:/brier: keys are removed first, so a bucket without data now is not applied.
    brier:<src>              Brier score of the source (informational)
    """
    rep = _aggregate(*_observations(con, include_backtest_dir))
    ts = (now or datetime.now(UTC)).isoformat()
    out: dict[str, tuple[float, int, dict]] = {}
    for b in rep["v_buckets"]:
        out[f"v:{_key(b['lo'], b['hi'])}"] = (b["mean_v"], b["n"], {})
    for b in rep["buckets"]:
        bias, se = b["bias"], b["se"]
        ok = (b["n"] >= min_n and b["tournaments"] >= MIN_TOURNAMENTS and se is not None
              and abs(bias) >= BIAS_Z * se)
        out[f"pbias:{b['source']}:{_key(b['lo'], b['hi'])}"] = (
            round(bias, 4) if ok else 0.0, b["n"],
            {"mean_p": b["mean_p"], "freq": b["freq"], "raw_bias": bias, "se": se,
             "tournaments": b["tournaments"], "samples": b["samples"], "min_n": min_n,
             "min_tournaments": MIN_TOURNAMENTS, "z": BIAS_Z})
    for src, val in rep["brier"].items():
        n = sum(b["samples"] for b in rep["buckets"] if b["source"] == src)
        out[f"brier:{src}"] = (val, n, {})
    src_note = {"backtest_dir": str(include_backtest_dir) if include_backtest_dir else None}
    con.execute("DELETE FROM calibration WHERE key LIKE 'v:%' OR key LIKE 'pbias:%' OR key LIKE 'brier:%'")
    con.executemany("INSERT OR REPLACE INTO calibration (key, value, n, updated_at, details) "
                    "VALUES (?,?,?,?,?)",
                    [(k, v, n, ts, json.dumps({**det, **src_note}, ensure_ascii=False))
                     for k, (v, n, det) in out.items()])
    con.commit()
    return {k: (v, n) for k, (v, n, _) in out.items()}


# ---------------------------------------------------------------- export for the backtest

def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _unix(ts: str) -> int:
    return int(datetime.fromisoformat(ts).timestamp())


def export_backtest(con: sqlite3.Connection, tournament: str) -> dict:
    """The tournament in the data/history/*.json format (backtest/history.py), from own snapshots.

    Values on the 3-hour grid are as-of the last snapshot run at or before the grid time; a market
    absent from that run is None, or 0.0 once its outright settled NO (eliminated), as in the backtest.
    """
    from .backtest.history import MIN_KEEP_P  # noqa: PLC0415

    t = _tournament(con, tournament)
    d = _Data(con, t)
    winner, _won_map = _winner(d)
    if winner is None:
        raise ValueError(f"{tournament}: переможець ще невідомий (спершу settle після завершення)")
    runs = sorted({ts for m in d.markets.values() for ts in d.snaps[m["pk"]]})
    if not runs:
        raise ValueError(f"{tournament}: немає знімків")
    run_unix = [_unix(r) for r in runs]
    grid = list(range(run_unix[0], run_unix[-1] + 1, EXPORT_STEP))
    run_at = [runs[i - 1] if (i := bisect.bisect_right(run_unix, g)) else None for g in grid]

    kmarkets = d.of(Venue.KALSHI.value, "outright")
    fsum, fsum_all = [], []
    for r in run_at:
        qs = [d.snaps[m["pk"]].get(r) for m in kmarkets]
        fsum.append(_r(sum(two_sided_mid(q) or 0.0 for q in qs if q)) if r else None)
        fsum_all.append(_r(sum(q.mid or 0.0 for q in qs if q)) if r else None)

    def value(m: dict | None, r: str | None, g: int, fn) -> float | None:
        if m is None or r is None:
            return None
        q = d.snaps[m["pk"]].get(r)
        if q is None:
            gone = m["result"] == "no" and (not m["settled_at"] or _unix_any(m["settled_at"]) <= g)
            return 0.0 if gone else None
        return _r(fn(q))

    participants, pm_name_of_winner, k_name_of_winner = {}, d.names[winner], d.names[winner]
    for pid, name in d.names.items():
        ko = d.outright(Venue.KALSHI.value, pid)
        pm = d.outright(Venue.POLYMARKET.value, pid)
        if ko is None:
            continue
        k_mid = [value(ko, r, g, lambda q: q.mid) for r, g in zip(run_at, grid, strict=True)]
        p_max = max((k / s for k, s in zip(k_mid, fsum, strict=True) if k and s), default=0.0)
        if p_max < MIN_KEEP_P and pid != winner:
            continue
        pm_yes = [value(pm, r, g, lambda q: q.mid) for r, g in zip(run_at, grid, strict=True)]
        participants[ko["side"] or name] = {"pm": pm["side"] if pm else None, "pm_yes": pm_yes,
                                            "k_mid": k_mid}
        if pid == winner:
            k_name_of_winner = ko["side"] or name
            pm_name_of_winner = pm["side"] if pm else name

    wm = []
    for m in _match_rows(d):
        if m["participant"] != d.names[winner] or not m["starts_at"]:
            continue
        wm.append({"event": m["event_id"], "ticker": m["ticker"], "opponent": m["opponent"],
                   "start_ts": _unix(m["starts_at"]),
                   "quote_ts": _unix(m["quote_ts"]) if m["quote_ts"] else None,
                   "bid": m["bid_pre"], "ask": m["ask_pre"], "won": m["won"]})
    missing = [] if wm else ["no Kalshi match quotes for the winner"]
    if any(m["ask"] is None for m in wm):
        missing.append("some winner matches have no quote ≥1h before start")
    return {
        "key": f"own-{_slug(tournament)}", "name": tournament, "format": t["format"] or "knockout",
        "pm_slug": t["pm_slug"], "kalshi_event": t["kalshi_outright_series"],
        "match_series": t["kalshi_match_series"], "expected_matches": len(wm),
        "notes": "exported from own 15-min snapshots (history job); final may be missing if Kalshi "
                 "priced it only via the outright market",
        "source": "own_snapshots",
        "winner": {"kalshi": k_name_of_winner, "pm": pm_name_of_winner},
        "step": EXPORT_STEP, "ts": grid, "field_sum": fsum, "field_sum_all_mids": fsum_all,
        "participants": participants, "winner_matches": wm, "missing": missing,
        "opening_round": {"names": [], "until": None},
    }


def _unix_any(ts: str) -> int:
    return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())


__all__ = ["calibration_report", "export_backtest", "tournament_report", "update_calibration"]
