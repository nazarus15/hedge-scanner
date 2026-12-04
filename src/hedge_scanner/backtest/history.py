"""Historical datasets for the backtest (ROADMAP 3.1).

One JSON file per finished knockout tournament in data/history/<key>.json:

  key, name, format, pm_slug, kalshi_event, match_series, expected_matches
  winner        {"kalshi": name, "pm": name}
  step, ts      decision grid (unix seconds, every `step` s across the window)
  field_sum     sum of Kalshi outright mids of the whole live field at ts (for devig)
  participants  {kalshi_name: {"pm": pm_name, "pm_yes": [..], "k_mid": [..]}} aligned with ts
  winner_matches [{"event", "ticker", "opponent", "start_ts", "bid", "ask", "won"}]
  missing       free-text list of what could not be collected

Every grid value is an *as-of* value: the last observation with timestamp <= ts
(Kalshi candle end_period_ts, PM history point t). So data at ts never uses the future.
Match quotes are the last hourly candle that ended at or before the match start.

Network access goes only through collectors.http.HttpClient / PolymarketClient.
Kalshi moved markets settled before its cutoff (2026-10-04) to /historical/*;
KalshiClient has no method for those, so `KalshiHistory` below calls them via HttpClient.
"""

from __future__ import annotations

import bisect
import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..matching import match_all, match_name, normalize

HOUR = 3600
DAY = 86400
GRID_STEP = 3 * HOUR
PM_CHUNK = 14 * DAY          # CLOB /prices-history rejects longer startTs..endTs ranges
PRE_MATCH_LEAD = 6 * HOUR    # quote a match this long before Kalshi's occurrence time (it can lag kick-off)
FINAL_LEAD = 8 * HOUR        # final taken from the outright market: quote this long before it settled
MIN_KEEP_P = 0.08            # keep participants whose devig p reached this anywhere in the window

ALIASES = {"UConn": ["Connecticut", "UConn Huskies", "Connecticut Huskies"]}

_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
_DATE_CODE = re.compile(r"-(\d{2})([A-Z]{3})(\d{2})")


@dataclass(frozen=True)
class TournamentSpec:
    key: str
    name: str
    pm_slug: str
    kalshi_event: str
    match_series: str
    window_start: str            # ISO date, decision window (UTC)
    window_end: str
    expected_matches: int        # matches the eventual winner had to play in the window
    format: str = "knockout"
    match_days: tuple[str, ...] = ()   # restrict winner's matches to these date codes (e.g. NBA Cup)
    notes: str = ""
    opening_round: tuple[str, ...] = ()  # Kalshi names that play one extra match before ...
    opening_round_end: str = ""          # ... this ISO date (CFP first round; seeds 1-4 have a bye)


SPECS: list[TournamentSpec] = [
    TournamentSpec("cfp-2025-26", "College Football Playoff 2025-26", "college-football-champion-2026-684",
                   "KXNCAAF-26", "KXNCAAFGAME", "2025-12-08", "2026-01-20", 3,
                   notes="12-team bracket; top-4 seeds have a bye (n=3), others play the first round (n=4)",
                   opening_round=("Oregon", "Ole Miss", "Miami (FL)", "Texas A&M", "Oklahoma", "Alabama",
                                  "Tulane", "James Madison"), opening_round_end="2025-12-21"),
    TournamentSpec("nbacup-2025", "NBA Cup 2025 (knockout)", "nba-cup-winner-164", "KXNBACUP-25", "KXNBAGAME",
                   "2025-12-06", "2025-12-17", 3, match_days=("25DEC09", "25DEC10", "25DEC13", "25DEC16")),
    TournamentSpec("ncaam-2026", "NCAA Men's Basketball 2026", "2026-ncaa-tournament-winner", "KXMARMAD-26",
                   "KXNCAAMBGAME", "2026-03-16", "2026-04-07", 6),
    TournamentSpec("ncaaw-2026", "NCAA Women's Basketball 2026", "2026-womens-ncaa-tournament-winner",
                   "KXWMARMAD-26", "KXNCAAWBGAME", "2026-03-16", "2026-04-06", 6),
    TournamentSpec("ao-men-2026", "Australian Open 2026 men", "2026-mens-australian-open-winner",
                   "KXAOMEN-26", "KXATPMATCH", "2026-01-15", "2026-02-02", 7),
    TournamentSpec("ao-women-2026", "Australian Open 2026 women", "2026-womens-australian-open-winner",
                   "KXAOWOMEN-26", "KXWTAMATCH", "2026-01-15", "2026-02-01", 7),
    TournamentSpec("fo-men-2026", "Roland Garros 2026 men", "2026-mens-french-open-winner", "KXFOMEN-26",
                   "KXATPMATCH", "2026-05-21", "2026-06-08", 7),
    TournamentSpec("fo-women-2026", "Roland Garros 2026 women", "2026-womens-french-open-winner",
                   "KXFOWOMEN-26", "KXWTAMATCH", "2026-05-21", "2026-06-07", 7),
    TournamentSpec("wim-men-2026", "Wimbledon 2026 men", "2026-mens-wimbledon-winner", "KXATP-26WIM",
                   "KXATPMATCH", "2026-06-26", "2026-07-13", 7),
    TournamentSpec("wim-women-2026", "Wimbledon 2026 women", "2026-womens-wimbledon-winner", "KXWTA-26WIM",
                   "KXWTAMATCH", "2026-06-26", "2026-07-12", 7),
    TournamentSpec("uso-men-2025", "US Open 2025 men", "2025-us-open-winner-m", "KXUSOMENSINGLES-25",
                   "KXATPMATCH", "2025-08-20", "2025-09-08", 7),
    TournamentSpec("uso-women-2025", "US Open 2025 women", "2025-us-open-winner-w", "KXUSOWOMENSINGLES-25",
                   "KXWTAMATCH", "2025-08-20", "2025-09-07", 7),
    TournamentSpec("vienna-2026", "ATP Vienna 2026", "atp-tournament-winner-2026-135035", "KXATP-26VIENNA",
                   "KXATPMATCH", "2026-10-22", "2026-11-03", 5, notes="ATP 500, 32 draw: 5 matches"),
    TournamentSpec("paris-2026", "ATP Paris Masters 2026", "atp-tournament-winner-2026-135039",
                   "KXATP-26PARIS",
                   "KXATPMATCH", "2026-10-29", "2026-11-10", 5, notes="top seeds have a first-round bye"),
    TournamentSpec("atpfinals-2026", "ATP Finals 2026", "nitto-atp-finals-2026-winner", "KXATP-26FINALS",
                   "KXATPMATCH", "2026-11-12", "2026-11-23", 5, format="groups",
                   notes="round robin (3 group matches) + SF + F; not a knockout"),
    TournamentSpec("uso-men-2026", "US Open 2026 men", "2026-mens-us-open-winner-tennis", "KXATP-26USO",
                   "KXATPMATCH", "2026-08-27", "2026-09-15", 7),
    TournamentSpec("uso-women-2026", "US Open 2026 women", "2026-womens-us-open-winner-tennis", "KXWTA-26USO",
                   "KXWTAMATCH", "2026-08-27", "2026-09-14", 7),
]


# ------------------------------------------------------------------ pure helpers

def iso_ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())


def parse_ts(s: str | None) -> int | None:
    if not s:
        return None
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def grid(start: int, end: int, step: int = GRID_STEP) -> list[int]:
    return list(range(start, end + 1, step))


def asof(points: Sequence[tuple[int, float | None]], t: int) -> float | None:
    """Last value with timestamp <= t (points sorted by ts); None before the first point."""
    i = bisect.bisect_right([p[0] for p in points], t)
    return points[i - 1][1] if i else None


def asof_series(points: Sequence[tuple[int, float | None]], ts: Iterable[int],
                valid_until: int | None = None, after: float | None = None) -> list[float | None]:
    """as-of values on a grid; after `valid_until` (market closed) the value becomes `after`."""
    keys = [p[0] for p in points]
    out = []
    for t in ts:
        if valid_until is not None and t > valid_until:
            out.append(after)
            continue
        i = bisect.bisect_right(keys, t)
        out.append(points[i - 1][1] if i else None)
    return out


def _num(x) -> float | None:
    if x in (None, ""):
        return None
    v = float(x)
    return v


def parse_candles_any(data: dict) -> list[dict]:
    """Kalshi candlesticks in both formats: live (`close_dollars`) and /historical (`close` strings)."""
    out = []
    for c in data.get("candlesticks", []) or []:
        def g(block: str, fld: str = "close", c: dict = c) -> float | None:
            b = c.get(block) or {}
            v = b.get(f"{fld}_dollars")
            if v in (None, ""):
                v = b.get(fld)
            return _num(v)
        out.append({"ts": int(c["end_period_ts"]), "bid": g("yes_bid"), "ask": g("yes_ask"),
                    "price": g("price")})
    return out


def candle_mid(c: dict) -> float | None:
    """Mid of a candle: (bid+ask)/2; a one-sided quote counts the missing side as 0 / 1."""
    bid, ask = c.get("bid"), c.get("ask")
    if bid is None and ask is None:
        return c.get("price")
    bid = bid or 0.0
    ask = ask if ask not in (None, 0.0) else 1.0
    if ask < bid:
        return c.get("price")
    return (bid + ask) / 2.0


def two_sided_mid(c: dict) -> float | None:
    """Mid for the devig denominator: only markets with a real bid count; a bare ask (bid 0, ask 1¢..)
    contributes 0 - otherwise dozens of dead long shots at 0.5¢ inflate the field sum (CFP: 1.65)."""
    bid, ask = c.get("bid"), c.get("ask")
    if bid is None and ask is None:
        return None
    if not bid:
        return 0.0
    if ask is None or ask <= 0.0 or ask >= 1.0 or ask < bid:
        return bid
    return (bid + ask) / 2.0


def ask_before(candles: Sequence[dict], start_ts: int) -> tuple[float | None, float | None]:
    """(bid, ask) of the last candle that ended at or before start_ts with a usable ask."""
    best = (None, None)
    for c in sorted(candles, key=lambda c: c["ts"]):
        if c["ts"] > start_ts:
            break
        if c.get("ask") is not None and 0.0 < c["ask"] < 1.0:
            best = (c.get("bid"), c["ask"])
    return best


def date_code(ticker: str) -> datetime | None:
    """KXATPMATCH-26JAN25ALCDJO -> 2026-01-25."""
    m = _DATE_CODE.search(ticker)
    if not m or m.group(2) not in _MONTHS:
        return None
    return datetime(2000 + int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3)), tzinfo=UTC)


def surname(name: str) -> str:
    toks = normalize(name).split()
    return toks[-1] if toks else ""


def candidate_match_events(events: Sequence[dict], winner: str, start: datetime, end: datetime,
                           match_days: Sequence[str] = ()) -> list[dict]:
    """Match events of `winner` in [start, end] by the date code and the title (surname/team word)."""
    sur = surname(winner)
    full = normalize(winner)
    out = []
    for e in events:
        d = date_code(e["t"])
        if d is None or not (start - timedelta(days=1) <= d <= end + timedelta(days=1)):
            continue
        if match_days and not any(f"-{code}" in e["t"] for code in match_days):
            continue
        title = normalize(f"{e.get('title') or ''} {e.get('sub') or ''}")
        words = title.split()
        if full in title or sur in words:
            out.append(e)
    return out


def round4(xs: Iterable[float | None]) -> list[float | None]:
    return [None if x is None else round(x, 4) for x in xs]


def field_sums(mids_by_market: dict[str, list[float | None]], n: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(n):
        vals = [v[i] for v in mids_by_market.values() if v[i] is not None]
        out.append(sum(vals) if vals else None)
    return out


def spec_fields(spec: TournamentSpec) -> dict:
    return {"opening_round": {"names": list(spec.opening_round),
                              "until": iso_ts(spec.opening_round_end) if spec.opening_round_end else None}}


# ------------------------------------------------------------------ dataset IO

def load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_all(directory: str | Path) -> list[dict]:
    return [load(p) for p in sorted(Path(directory).glob("*.json"))]


def save(ds: dict, directory: str | Path) -> Path:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{ds['key']}.json"
    p.write_text(json.dumps(ds, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return p


# ------------------------------------------------------------------ network builder

class KalshiHistory:
    """Read-only access to live + /historical Kalshi endpoints through collectors.http.HttpClient."""

    def __init__(self, http):
        self.http = http

    def _paged(self, path: str, key: str, params: dict, max_pages: int = 30) -> list[dict]:
        items, cursor = [], None
        for _ in range(max_pages):
            p = dict(params, limit=200, **({"cursor": cursor} if cursor else {}))
            data = self.http.get_json(path, p)
            items += data.get(key) or []
            cursor = data.get("cursor")
            if not cursor:
                break
        return items

    def event_markets(self, event_ticker: str) -> list[dict]:
        ms = self._paged("/markets", "markets", {"event_ticker": event_ticker})
        if not ms:
            ms = self._paged("/historical/markets", "markets", {"event_ticker": event_ticker})
        return ms

    def candles(self, series: str, ticker: str, start: int, end: int, period: int = 60) -> list[dict]:
        params = {"start_ts": start, "end_ts": end, "period_interval": period}
        try:
            data = self.http.get_json(f"/historical/markets/{ticker}/candlesticks", params)
            out = parse_candles_any(data)
            if out:
                return out
        except Exception:  # noqa: BLE001 - fall back to the live endpoint
            pass
        try:
            return parse_candles_any(self.http.get_json(f"/series/{series}/markets/{ticker}/candlesticks",
                                                        params))
        except Exception:  # noqa: BLE001
            return []

    def series_events(self, series: str, oldest: datetime, max_pages: int = 60) -> list[dict]:
        """Events of a series, newest first, paging until date codes are older than `oldest`."""
        items, cursor = [], None
        for _ in range(max_pages):
            p = {"series_ticker": series, "limit": 200, **({"cursor": cursor} if cursor else {})}
            data = self.http.get_json("/events", p)
            evs = data.get("events") or []
            items += [{"t": e["event_ticker"], "title": e.get("title"), "sub": e.get("sub_title")}
                      for e in evs]
            cursor = data.get("cursor")
            dates = [d for e in evs if (d := date_code(e["event_ticker"])) is not None]
            if not cursor or (dates and max(dates) < oldest - timedelta(days=3)):
                break
        return items


@dataclass
class Builder:
    kalshi: KalshiHistory
    pm: object                      # collectors.polymarket.PolymarketClient
    log: Callable[[str], None] = print
    events_cache: dict[str, list[dict]] = field(default_factory=dict)

    def build(self, spec: TournamentSpec) -> dict:
        missing: list[str] = []
        start, end = iso_ts(spec.window_start), iso_ts(spec.window_end)
        ts = grid(start, end)
        series = spec.kalshi_event.split("-")[0]

        # --- Kalshi outright field
        markets = self.kalshi.event_markets(spec.kalshi_event)
        winners = [m.get("yes_sub_title") for m in markets if m.get("result") == "yes"]
        if not markets:
            raise RuntimeError(f"no Kalshi markets for {spec.kalshi_event}")
        winner_k = winners[0] if winners else None
        if not winner_k:
            missing.append("kalshi winner not settled")
        mids, fsum, fsum_all, n_live = self._field(series, markets, ts, start, end)
        if len(mids) < n_live:
            missing.append(f"kalshi candles for {n_live - len(mids)}/{n_live} field markets")
        keep = [name for name, vals in mids.items()
                if any(v is not None and s and v / s >= MIN_KEEP_P for v, s in zip(vals, fsum, strict=True))]
        if winner_k and winner_k not in keep and winner_k in mids:
            keep.append(winner_k)

        # --- Polymarket outright history for the kept participants
        event = self.pm.event_by_slug(spec.pm_slug)
        if not event:
            raise RuntimeError(f"no PM event {spec.pm_slug}")
        pm_markets = {(m.get("groupItemTitle") or m.get("question") or "").strip(): m
                      for m in event.get("markets", [])}
        mapping = match_all(keep, list(pm_markets), aliases=ALIASES)
        participants = {}
        for name in keep:
            pm_name = mapping.get(name)
            pm_yes: list[float | None] = [None] * len(ts)
            if pm_name is None:
                missing.append(f"no PM market matched for {name}")
            else:
                tokens = json.loads(pm_markets[pm_name].get("clobTokenIds") or "[]")
                pts = self._pm_history(tokens[0], start - DAY, end) if tokens else []
                if not pts:
                    missing.append(f"no PM price history for {pm_name}")
                pm_yes = asof_series(pts, ts)
            participants[name] = {"pm": pm_name, "pm_yes": round4(pm_yes), "k_mid": round4(mids[name])}
        winner_pm = mapping.get(winner_k) if winner_k else None

        # --- the eventual winner's Kalshi match markets
        wmk = next((m for m in markets if m.get("result") == "yes"), None)
        wm = self._winner_matches(spec, winner_k, wmk, missing) if winner_k else []

        return {
            "key": spec.key, "name": spec.name, "format": spec.format, "pm_slug": spec.pm_slug,
            "kalshi_event": spec.kalshi_event, "match_series": spec.match_series,
            "expected_matches": spec.expected_matches, "notes": spec.notes,
            "winner": {"kalshi": winner_k, "pm": winner_pm},
            "step": GRID_STEP, "ts": ts, "field_sum": round4(fsum), "field_sum_all_mids": round4(fsum_all),
            "field_markets": len(mids), "participants": participants,
            "winner_matches": wm, "missing": missing, **spec_fields(spec),
        }

    def _field(self, series: str, markets: list[dict], ts: list[int], start: int, end: int):
        """Per-market as-of two-sided mids of the live field (k_mid) and two field sums for devig:
        two-sided quotes only (default) and all mids (one-sided long shots counted at ask/2)."""
        live = [m for m in markets
                if (parse_ts(m.get("close_time")) or 0) >= start
                and (parse_ts(m.get("open_time")) or 0) <= end]
        self.log(f"  kalshi field {len(markets)} markets, {len(live)} live in window")
        mids: dict[str, list[float | None]] = {}
        two: dict[str, list[float | None]] = {}
        for m in live:
            cs = self.kalshi.candles(series, m["ticker"], start - DAY, end, 60)
            if not cs:
                continue
            close = parse_ts(m.get("close_time"))
            after = 1.0 if m.get("result") == "yes" else 0.0
            name = m.get("yes_sub_title") or m["ticker"]
            mids[name] = asof_series([(c["ts"], candle_mid(c)) for c in cs], ts, valid_until=close,
                                     after=after)
            two[name] = asof_series([(c["ts"], two_sided_mid(c)) for c in cs], ts, valid_until=close,
                                    after=after)
        # k_mid (the devig numerator) uses the same two-sided rule as the default denominator: with
        # candle_mid an eliminated player's empty book (no bid, no ask) read as 0.5 and gave p ≈ 0.5
        return two, field_sums(two, len(ts)), field_sums(mids, len(ts)), len(live)

    def refresh_field(self, ds: dict, spec: TournamentSpec) -> dict:
        """Re-collect the Kalshi outright field (k_mid, field sums) of an existing dataset."""
        start, end = iso_ts(spec.window_start), iso_ts(spec.window_end)
        markets = self.kalshi.event_markets(spec.kalshi_event)
        mids, fsum, fsum_all, _ = self._field(spec.kalshi_event.split("-")[0], markets, ds["ts"], start, end)
        ds["field_sum"], ds["field_sum_all_mids"] = round4(fsum), round4(fsum_all)
        ds["field_markets"] = len(mids)
        for name, p in ds["participants"].items():
            if name in mids:
                p["k_mid"] = round4(mids[name])
        return ds

    def refresh_matches(self, ds: dict, spec: TournamentSpec) -> dict:
        """Re-collect only the winner's match quotes (and spec-derived fields) of an existing dataset."""
        missing = [m for m in ds["missing"] if not m.startswith(("winner matches", "no pre-match", "final"))]
        markets = self.kalshi.event_markets(spec.kalshi_event)
        wmk = next((m for m in markets if m.get("result") == "yes"), None)
        ds["winner_matches"] = self._winner_matches(spec, ds["winner"]["kalshi"], wmk, missing)
        ds["missing"] = missing
        ds.update(spec_fields(spec))
        return ds

    def _pm_history(self, token: str, start: int, end: int) -> list[tuple[int, float]]:
        pts: list[tuple[int, float]] = []
        a = start
        while a < end:
            b = min(a + PM_CHUNK, end)
            try:
                pts += self.pm.price_history(token, fidelity=60, start_ts=a, end_ts=b)
            except Exception as e:  # noqa: BLE001
                self.log(f"    pm history error {e!s:.80}")
            a = b
        return sorted(set(pts))

    def _winner_matches(self, spec: TournamentSpec, winner: str, outright: dict | None,
                        missing: list[str]) -> list[dict]:
        ws = datetime.fromisoformat(spec.window_start).replace(tzinfo=UTC)
        we = datetime.fromisoformat(spec.window_end).replace(tzinfo=UTC)
        if spec.match_series not in self.events_cache:
            self.events_cache[spec.match_series] = self.kalshi.series_events(spec.match_series, ws)
        else:
            oldest = min((d for e in self.events_cache[spec.match_series]
                          if (d := date_code(e["t"])) is not None), default=ws)
            if oldest > ws - timedelta(days=2):
                self.events_cache[spec.match_series] = self.kalshi.series_events(spec.match_series, ws)
        evs = candidate_match_events(self.events_cache[spec.match_series], winner, ws, we, spec.match_days)
        out = []
        for e in evs:
            ms = self.kalshi.event_markets(e["t"])
            sides = [m.get("yes_sub_title") or "" for m in ms]
            name = match_name(winner, sides)
            if name is None:
                continue
            m = next(m for m in ms if m.get("yes_sub_title") == name)
            opp = next((s for s in sides if s != name), None)
            start_ts = parse_ts(m.get("occurrence_datetime") or m.get("expected_expiration_time"))
            if start_ts is None:
                continue
            q_ts = start_ts - PRE_MATCH_LEAD
            cs = self.kalshi.candles(spec.match_series, m["ticker"], q_ts - 3 * DAY, q_ts + HOUR, 60)
            bid, ask = ask_before(cs, q_ts)
            out.append({"event": e["t"], "ticker": m["ticker"], "opponent": opp, "start_ts": start_ts,
                        "quote_ts": q_ts, "bid": bid, "ask": ask, "won": m.get("result") == "yes"})
        out.sort(key=lambda x: x["start_ts"])
        close = parse_ts(outright.get("close_time")) if outright else None
        if (len(out) == spec.expected_matches - 1 and close
                and (not out or close > out[-1]["start_ts"] + DAY)):
            # the final is often listed only as the outright event itself ("Final: A vs B"):
            # once two are left, the outright YES ask *is* the final's price
            q_ts = close - FINAL_LEAD
            series = spec.kalshi_event.split("-")[0]
            cs = self.kalshi.candles(series, outright["ticker"], q_ts - 3 * DAY, q_ts + HOUR, 60)
            bid, ask = ask_before(cs, q_ts)
            out.append({"event": spec.kalshi_event, "ticker": outright["ticker"], "opponent": None,
                        "start_ts": close - 4 * HOUR, "quote_ts": q_ts, "bid": bid, "ask": ask, "won": True,
                        "from_outright": True})
            missing.append("final quoted from the outright market (two left), start ~ close-4h")
        if len(out) != spec.expected_matches:
            missing.append(f"winner matches found {len(out)} of expected {spec.expected_matches}")
        if any(x["ask"] is None for x in out):
            missing.append("no pre-match ask for some winner matches")
        return out
