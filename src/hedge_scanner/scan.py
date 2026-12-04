"""Scan: config -> PM outrights + Kalshi outrights/matches -> independent p -> verdicts.

`evaluate_tournament` is a pure function over already-fetched market data (tested on real
fixtures); `run_scan` does the fetching. p NEVER comes from Polymarket (see CLAUDE.md):
  1. manual override in config (`participants.<name>.p_manual`)
  2. model/: Kalshi next-match price + Bradley–Terry fitted to the Kalshi outright (needs `bracket`)
  3. Kalshi outright, de-vigged
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from .arbitrage import outright_arbs
from .matching import find_next_match, match_all
from .model.bracket import Bracket
from .model.estimate import estimate_p
from .model.ranking import days_locked, ev_per_day, rank_key
from .model.ratings import fit_to_title_targets
from .models import MatchMarket, OutrightMarket, Signal
from .pricing import check_execution, devig, match_overhead_for, quote_overhead
from .strategy import MIN_P, Candidate, default_v, evaluate, green_roi

if TYPE_CHECKING:
    from .calibration import Calibration

DEFAULT_BUDGET = 1000.0   # NO shares the liquidity rule is checked against
MAX_SLIPPAGE = 0.01


def load_config(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)["tournaments"]


def load_settings(path: str | Path) -> dict:
    """Top-level config options besides `tournaments` (e.g. use_calibration)."""
    with open(path, encoding="utf-8") as f:
        return {k: v for k, v in (yaml.safe_load(f) or {}).items() if k != "tournaments"}


def wants_calibration(t: dict, settings: dict) -> bool:
    """`use_calibration` of the tournament, else the top-level one; off by default."""
    return bool(t.get("use_calibration", settings.get("use_calibration", False)))


def execution_for(t: dict, settings: dict) -> str:
    """`execution` (taker|maker) of the tournament, else the top-level one; taker by default."""
    return check_execution(str(t.get("execution", settings.get("execution", "taker"))))


@dataclass
class TournamentData:
    pm: list[OutrightMarket]
    kalshi_outrights: list[OutrightMarket] = field(default_factory=list)
    kalshi_matches: list[list[MatchMarket]] = field(default_factory=list)


def _parse_date(x) -> datetime | None:
    """Config date (YAML date or ISO string) -> end of that day, UTC. Money is locked until payout."""
    if not x:
        return None
    d = datetime.fromisoformat(str(x)) if not hasattr(x, "year") else datetime(x.year, x.month, x.day)
    return d.replace(hour=23, minute=59, tzinfo=UTC)


MAX_SPREAD = 0.05            # wider Kalshi quotes carry no price information (e.g. .01/.99 -> mid .50)
FIELD_SUM_BAND = (0.90, 1.25)  # sane sum of two-sided outright mids; outside -> no Kalshi p


def two_sided_mid(q) -> float | None:
    """Mid of a usable two-sided quote; None for one-sided, stale (`last`) or too wide quotes."""
    if not q.bid or not q.ask or q.ask - q.bid > MAX_SPREAD:
        return None
    return (q.bid + q.ask) / 2


def _kalshi_fair(outrights: list[OutrightMarket]) -> dict[str, float]:
    """De-vigged Kalshi title probabilities from two-sided, reasonably tight quotes only.

    - Markets with no bid (dozens of hopeless teams with a 1¢ ask and a stale 1¢ last trade) are
      dropped: their `last` inflated KXNCAAF's field sum to 1.52 on 2026-12-03.
    - Quotes wider than MAX_SPREAD are dropped (a .01/.99 market would add .50 to the field).
    - If the remaining mids don't sum to roughly 1 the field is not covered (or is mispriced):
      return {} so the verdict is ⏳ instead of a p biased in an unknown direction.
    """
    prices = {m.participant: mid for m in outrights if (mid := two_sided_mid(m.quote)) is not None}
    total = sum(prices.values())
    if not prices or not FIELD_SUM_BAND[0] <= total <= FIELD_SUM_BAND[1]:
        return {}
    return devig(prices)


def _next_match(t: dict, data: TournamentData, k_name: str, field_names: set[str],
                bracket: Bracket | None) -> MatchMarket | None:
    """Next Kalshi match of k_name, accepted only against a tournament opponent.

    Without this check a conference final or regular-season game would be taken as the
    tournament's next match (e.g. Georgia's SEC Championship before the CFP).
    """
    if not data.kalshi_matches:
        return None
    m = find_next_match(data.kalshi_matches, k_name, t.get("aliases"))
    if m is None or m.opponent is None:
        return None
    if bracket and k_name in bracket.alive:
        allowed = set(bracket.next_opponents(k_name))
    else:
        # no bracket: only matches on/after the tournament start date are tournament matches
        starts = t.get("starts_at")
        if not starts or m.starts_at is None or m.starts_at.date().isoformat() < str(starts):
            return None
        allowed = field_names
    opp = match_all([m.opponent], list(allowed), t.get("aliases"))
    if not opp:
        return None
    ends = _parse_date(t.get("ends_at"))
    if ends and m.starts_at and m.starts_at > ends + timedelta(days=1):  # US-evening finals are next-day UTC
        return None
    return m


def _devig_match(data: TournamentData, nm: MatchMarket) -> float:
    """Devigged probability of nm's side from both sides of the same Kalshi event."""
    own = two_sided_mid(nm.quote)
    opp = next((two_sided_mid(m.quote) for pair in data.kalshi_matches for m in pair
                if m.event_id == nm.event_id and m.market_id != nm.market_id), None)
    return own / (own + opp) if opp else own


def _context_notes(t: dict, row: OutrightMarket, nm: MatchMarket | None, has_bracket: bool) -> list[str]:
    notes = []
    if t.get("kalshi_match_series") and nm is None:
        notes.append("немає відкритого матчу турніру на Kalshi"
                     + ("" if has_bracket or t.get("starts_at") else " (у конфігу немає bracket/starts_at)"))
    elif nm:
        when = nm.starts_at.strftime("%d.%m %H:%M UTC") if nm.starts_at else "?"
        notes.append(f"наступний матч: {nm.participant} vs {nm.opponent} ({when}), "
                     f"Kalshi {nm.quote.bid}/{nm.quote.ask}")
    if row.taker_fee_rate:
        notes.append(f"PM taker fee {row.taker_fee_rate:.0%}: входити лімітним ордером")
    return notes


def _finalize(s: Signal, row: OutrightMarket, notes: list[str], *, now: datetime,
              depth_fn: Callable[[OutrightMarket], float | None] | None, budget: float,
              _ends_at: datetime | None = None) -> Signal:
    s.notes = s.notes + notes
    s.url = row.url
    closes = _ends_at or row.closes_at
    if closes:
        s.days_locked = days_locked(now, closes)
        s.ev_per_day = ev_per_day(s.ev, s.days_locked)
    if depth_fn and s.verdict.startswith(("🟢", "🟡")):
        s.max_budget = depth_fn(row)
        if s.max_budget is not None and s.max_budget < budget:
            s.notes.append(f"глибина NO ≤1¢: {s.max_budget:,.0f} шт < бюджету {budget:,.0f}")
    return s


@dataclass
class _Path:
    n: int
    p_model: float | None = None
    source: str = "bt_model"
    overheads: list[float] | None = None
    fair_probs: list[float] = field(default_factory=list)   # model price of each remaining match
    real_first: bool = False                                # overheads[0] from a real Kalshi quote


def _path(t: dict, data: TournamentData, ov: dict, k_name: str | None,  # noqa: PLR0917
          nm: MatchMarket | None, bracket: Bracket | None, strengths, match_mids: dict,
          execution: str = "taker") -> _Path:
    """matches_left, model p and per-match overheads of one participant."""
    dv = default_v(execution)
    out = _Path(n=ov.get("matches_left", t["matches_left"]))
    nm_ok = nm is not None and two_sided_mid(nm.quote) is not None
    if bracket and strengths and k_name in bracket.alive:
        est = estimate_p(bracket, k_name, strengths=strengths, scheduled_match_prices=match_mids)
        out.p_model, out.source = est.p, est.source
        out.n = ov.get("matches_left", bracket.matches_left(k_name))
        out.overheads = ([match_overhead_for(f, execution) for f in est.path_probs]
                         if est.path_probs else None)
        out.fair_probs = list(est.path_probs or [])
        if out.overheads and nm_ok and out.source == "matches+model":
            # v1 against the SAME fair price that is inside p (devigged match prob), so that
            # p·(1+v1) = actual cost of the bet and the match overround is not lost
            out.overheads[0] = quote_overhead(nm.quote.bid, nm.quote.ask, est.path_probs[0], execution)
            out.real_first = True
    elif nm_ok and out.n >= 1:
        # no bracket: real cost of the first match vs its devigged price, default for the rest
        out.overheads = ([quote_overhead(nm.quote.bid, nm.quote.ask, _devig_match(data, nm), execution)]
                         + [dv] * (out.n - 1))
        out.real_first = True
    n = out.n
    if out.overheads and len(out.overheads) != n:   # manual matches_left override
        out.overheads = (out.overheads[:1] + [dv] * (n - 1)) if n >= 1 else None
        out.fair_probs = out.fair_probs[:1]
    return out


def _calibrated_overheads(cal: Calibration, overheads: list[float] | None, fair_probs: list[float | None],
                          real_first: bool, n: int) -> tuple[list[float] | None, str | None]:
    """Replace v of matches without a real quote by the calibrated bucket value (if n is enough).
    Calibrated v are measured taker costs: used for taker execution only (see evaluate_tournament)."""
    if n < 1:
        return overheads, None
    out = list(overheads) if overheads else [default_v("taker")] * n
    used: list[int] = []
    for i in range(n):
        if i == 0 and real_first:
            continue
        hit = cal.v_for(fair_probs[i] if i < len(fair_probs) else None)
        if hit:
            out[i] = hit[0]
            used.append(hit[1])
    if not used:
        return overheads, None
    return out, f"калібровано: v з {min(used)} матчів"


def _calibrate(cal: Calibration, overheads, fair_probs, real_first: bool, n: int,  # noqa: PLR0917
               p_k: float | None, p_model: float | None, source: str, *, calibrate_v: bool = True):
    """(overheads, p_k, p_model, notes) with calibrated v and p-bias applied where n is enough."""
    note_v = None
    if calibrate_v:
        overheads, note_v = _calibrated_overheads(cal, overheads, fair_probs, real_first, n)
    p_k, note_k = cal.adjust_p("kalshi_outright", p_k)
    p_model, note_m = cal.adjust_p(source, p_model)
    return overheads, p_k, p_model, [x for x in (note_v, note_k, note_m) if x]


def evaluate_tournament(t: dict, data: TournamentData, *, now: datetime | None = None,
                        depth_fn: Callable[[OutrightMarket], float | None] | None = None,
                        budget: float = DEFAULT_BUDGET,
                        calibration: Calibration | None = None,
                        execution: str = "taker") -> list[Signal]:
    """Verdicts for one tournament. `calibration` (opt-in, see calibration.py) replaces the default
    v of matches without a real quote and corrects p by the learned bias; None = defaults.
    `execution`: taker (ask + 7 % fee formula) or maker (limit order at the bid + maker fee; the fill
    is not guaranteed). Outright arbitrage PM vs Kalshi is checked for every participant."""
    now = now or datetime.now(UTC)
    check_execution(execution)
    k_fair = _kalshi_fair(data.kalshi_outrights)
    pm_to_k = match_all([r.participant for r in data.pm], list(k_fair), t.get("aliases"))
    overrides = t.get("participants") or {}

    bracket = strengths = None
    if t.get("bracket"):
        bracket = Bracket.from_slots(t["bracket"], t.get("eliminated", ()))
        targets = {k: v for k, v in k_fair.items() if k in bracket.alive and 0 < v < 1}
        # fit only when Kalshi prices the whole alive field; otherwise teams without a target
        # would be pushed to ~0 by the normalized targets and inflate everybody else
        if len(targets) >= 2 and set(targets) == set(bracket.alive):
            strengths = fit_to_title_targets(bracket, targets)

    next_matches: dict[str, MatchMarket] = {}
    for k_name in k_fair:
        m = _next_match(t, data, k_name, set(k_fair) - {k_name}, bracket)
        if m:
            next_matches[k_name] = m
    match_mids = {k: mid for k, m in next_matches.items() if (mid := two_sided_mid(m.quote)) is not None}

    signals = []
    for row in data.pm:
        if row.quote.bid is None:
            continue
        k_name = pm_to_k.get(row.participant)
        ov = overrides.get(row.participant, {}) or (overrides.get(k_name, {}) if k_name else {})
        p_k = k_fair.get(k_name) if k_name else None
        nm = next_matches.get(k_name) if k_name else None
        path = _path(t, data, ov, k_name, nm, bracket, strengths, match_mids, execution)
        n, p_model, source, overheads = path.n, path.p_model, path.source, path.overheads
        cal_notes: list[str] = []
        if calibration is not None:
            overheads, p_k, p_model, cal_notes = _calibrate(calibration, overheads, path.fair_probs,
                                                            path.real_first, n, p_k, p_model, source,
                                                            calibrate_v=execution == "taker")

        p_ref = ov.get("p_manual", p_model if p_model is not None else p_k)
        if p_ref is not None and p_ref < MIN_P:
            continue
        if p_ref is None and row.quote.bid < MIN_P:
            continue  # long shot without independent p: not worth a row

        notes = _context_notes(t, row, nm, has_bracket=bracket is not None) + cal_notes
        if execution == "maker":
            notes.append(MAKER_NOTE)

        cand = Candidate(
            tournament=t["name"], participant=row.participant, format=t["format"],
            matches_left=n, yes_pm_bid=row.quote.bid, p_kalshi=p_k, p_manual=ov.get("p_manual"),
            same_settlement_rules=t.get("same_settlement_rules", True),
            p_model=p_model, p_model_source=source, overheads=overheads,
        )
        sig = evaluate(cand, default_v(execution), green_roi(execution))
        signals.append(_finalize(sig, row, notes, now=now, depth_fn=depth_fn, budget=budget,
                                 _ends_at=_parse_date(t.get("ends_at"))))
    signals += arbitrage_signals(t, data, now=now)
    return sorted(signals, key=rank_key)


MAKER_NOTE = ("виконання: мейкер (лімітні ордери Kalshi за bid, заповнення до матчу не гарантоване); "
              "🟢 лише при ROI_win > 10 %")
ARB_VERDICT = "💰 Арбітраж"


def arbitrage_signals(t: dict, data: TournamentData, *, now: datetime) -> list[Signal]:
    """Outright arbitrage PM vs Kalshi on the same winner market, any participant (no p needed)."""
    if not data.kalshi_outrights:
        return []
    k_rows = {m.participant: m for m in data.kalshi_outrights}
    pm_to_k = match_all([r.participant for r in data.pm], list(k_rows), t.get("aliases"))
    out = []
    for row in data.pm:
        k = k_rows.get(pm_to_k.get(row.participant, ""))
        if k is None:
            continue
        for a in outright_arbs(row.participant, row.quote.bid, row.quote.ask, k.quote.bid, k.quote.ask):
            notes = [f"{a.leg}: PM {a.pm_price:.3f} + Kalshi {a.k_price:.3f} (+fee) = {a.cost:.3f} "
                     "за $1 виплати",
                     "перевір правила розрахунку обох майданчиків (зняття, walkover, 50/50) — "
                     "ноги мають бути еквівалентні",
                     "PM — лімітним ордером (taker fee з'їдає маржу); ціни можуть зникнути до виконання",
                     "Рішення і виконання — вручну"]
            s = Signal(t["name"], row.participant, 0, row.quote.bid, None, "arbitrage", None, a.cost,
                       a.roi, a.roi, ARB_VERDICT, notes, url=row.url)
            closes = _parse_date(t.get("ends_at")) or row.closes_at
            if closes:
                s.days_locked = days_locked(now, closes)
                s.ev_per_day = ev_per_day(s.ev, s.days_locked)
            out.append(s)
    return out


def fetch_tournament(t: dict, pm, ks) -> TournamentData:
    data = TournamentData(pm=pm.outrights(t["pm_slug"]))
    if t.get("kalshi_outright_series"):
        data.kalshi_outrights = ks.outrights(t["kalshi_outright_series"], t["name"])
    if t.get("kalshi_match_series"):
        data.kalshi_matches = ks.open_matches(t["kalshi_match_series"])
    return data


def active_tournaments(config: list[dict], only: str | None = None) -> list[dict]:
    out = [t for t in config if t.get("enabled", True) and t.get("pm_slug")]
    if only:
        out = [t for t in out if only.lower() in t["name"].lower()]
    return out


def run_scan(config_path: str, notify: bool = False, db_path: str = "data/scanner.db",
             only: str | None = None, sheets: bool = False) -> list[Signal]:
    """Backwards-compatible entry point; see jobs.scan_job."""
    from .jobs import scan_job  # noqa: PLC0415

    return scan_job(config_path, db_path, notify=notify, sheets=sheets, only=only)
