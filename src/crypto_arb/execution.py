"""Execution layer. Today only the paper executor exists: it records what a bot WOULD do and tracks it.

The `Executor` protocol is the seam for a future live bot (spec §6): open(plan) / close(position, reason).
A live implementation is deliberately absent — per CLAUDE.md the tool places no orders and stores no
trading keys until the owner decides otherwise (Phase 4).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from . import audit, storage
from .fees import bet_fee, option_fee
from .models import TOUCH_DOWN, Opportunity
from .pricing import bs_price

TOUCHED_YES_BID = 0.98      # an open contract whose YES bid is this high is treated as touched
NEAR_BARRIER = 0.02         # notify when spot is within 2 % of the barrier
MIN_PAPER_DISTANCE = 0.02   # the scanner's own positions open only >= 2 % from the barrier
MAX_SAME_LEVEL = 2          # ... and at most 2 at once on one coin / direction / level / deadline day
EXIT_SLIPPAGE = 0.01        # early close: 1 % of the legs' value lost walking down the bids
OVERDUE_HOURS = 24.0        # no settlement this long after the deadline: tell the owner once
PENDING_HOURS = 24.0        # maker: nothing filled by then -> cancel; option only -> bet at market or sell it


def void_invalid(db, now: datetime) -> list[str]:
    """Positions built on quotes that could not be real (audit.invalid) never existed: their stored result is
    replaced by a void with 0 P&L, so every page and total shows the corrected record (live #78)."""
    out = []
    for r in db.execute("SELECT * FROM paper_positions WHERE status != 'invalid'").fetchall():
        why = audit.invalid(json.loads(r["plan"]))
        if not why:
            continue
        was = f"{r['status']}, P&L ${(r['pnl'] if r['pnl'] is not None else r['mtm'] or 0.0):+,.2f}"
        storage.update_position(db, r["id"], status="invalid", pnl=0.0, mtm=0.0, now=now,
                                event=f"voided (was {was}): impossible quotes")
        out.append(f"#{r['id']} voided: {why}")
    return out


def too_close(o: Opportunity, min_dist: float = MIN_PAPER_DISTANCE) -> bool:
    """Spot within min_dist of the barrier: the touch is likely before the option can be sold calmly (#200
    opened 1.5 % away). Strategies without a barrier path (digital spread) are never too close."""
    c = o.contract
    if o.strategy == "digital_spread" or not o.spot or not c.level:
        return False
    d = (o.spot - c.level) / c.level if c.kind == TOUCH_DOWN else (c.level - o.spot) / c.level
    return d < min_dist


def plan_of(o: Opportunity, capital_cap: float) -> dict:
    """A serializable trade plan scaled to `capital_cap` (lots are not re-rounded: paper only)."""
    s = min(1.0, capital_cap / o.capital) if o.capital > 0 else 0.0
    c = o.contract
    p = {
        "strategy": o.strategy, "coin": o.coin, "scale": s,
        "contract": {"venue": c.venue, "market_id": c.market_id, "key": c.key, "kind": c.kind,
                     "level": c.level, "window_end": storage.iso(c.window_end),
                     "window_start": storage.iso(c.window_start), "source": c.source, "family": c.family,
                     "title": c.title, "url": c.url, "rules": c.rules[:1500]},
        "n": o.n_contracts * s, "q": o.option_qty * s, "capital": o.capital * s,
        "profit_not_touched": o.profit_not_touched * s, "profit_touched": o.profit_touched * s,
        "apr": o.apr, "recovery_level": o.recovery_level, "min_profit": o.min_profit * s,
        "anchor": o.anchor, "days": o.days, "uncovered_days": o.uncovered_days,
        "recovery_buffer": o.recovery_buffer,
        "legs": [dict(leg.__dict__, qty=leg.qty * s, est_cost_usd=leg.est_cost_usd * s,
                      est_fee_usd=leg.est_fee_usd * s) for leg in o.legs],
        "exits": [e.__dict__ for e in o.exits],
        "execution": o.execution, "leg_exec": o.leg_exec, "spot": o.spot,
        "fill": o.fill,           # the estimate at entry, to compare with what really filled
        # limit prices: bet $/contract; second leg: option $/coin or the other market's $/contract
        "limits": {"bet": o.cost_bet / o.n_contracts if o.n_contracts else 0.0,
                   "opt": (o.cost_option / o.option_qty) if o.option_qty else
                          (o.cost_option / o.n_contracts if o.n_contracts else 0.0)},
        # a market leg (maker mode, wide spread) is bought at once; limit legs wait in the book
        "filled": {leg: o.execution != "maker" or (o.leg_exec or {}).get(leg) == "market"
                   for leg in ("bet", "opt")},
    }
    if o.strategy == "mirror_hedge":
        # per coin: the bid it was sold at, the worst buyback modelled at the touch; margin scales with q
        p["mirror"] = {"bid": o.premium / o.option_qty if o.option_qty else 0.0, "buyback": o.buyback,
                       "margin": o.margin * s, "iv": o.option_iv}
    if o.strategy == "futures_hedge":
        lg = o.legs[1]
        p["limits"]["opt"] = lg.limit_price          # the perp's entry price, not margin per coin
        p["perp"] = {"venue": lg.venue, "inst": lg.instrument, "entry": lg.limit_price,
                     "side": "long" if lg.side == "buy" else "short", "fee": lg.est_fee_usd * s,
                     "rr": o.recovery_level, "funding": 0.0, "bet_vol": o.bet_vol, "iv": o.option_iv}
    if o.option:
        p["option"] = {"venue": o.option.venue, "instrument": o.option.instrument, "key": o.option.key,
                       "opt_type": o.option.opt_type, "strike": o.option.strike,
                       "expiry": storage.iso(o.option.expiry), "fee_rate": o.option.fee_rate,
                       "fee_cap": o.option.fee_cap, "settlement": o.option.settlement,
                       "min_qty": o.option.min_qty, "qty_step": o.option.qty_step}
    if o.short_option:
        sh = o.short_option
        p["short"] = {"venue": sh.venue, "instrument": sh.instrument, "key": sh.key, "opt_type": sh.opt_type,
                      "strike": sh.strike, "fee_rate": sh.fee_rate, "fee_cap": sh.fee_cap,
                      "expiry": storage.iso(sh.expiry)}
    if o.other_contract:
        oc = o.other_contract
        p["other"] = {"venue": oc.venue, "market_id": oc.market_id, "key": oc.key, "title": oc.title,
                      "url": oc.url, "kind": oc.kind, "level": oc.level, "source": oc.source,
                      "window_start": storage.iso(oc.window_start), "window_end": storage.iso(oc.window_end),
                      "rules": oc.rules[:1500]}
    return p


def scale_plan(p: dict, capital: float, up: bool = False) -> dict:
    """The same plan for another amount (down only, unless `up`: the books shown held no more)."""
    s = capital / p["capital"] if p["capital"] > 0 else 0.0
    s = s if up else min(1.0, s)
    q = dict(p, scale=p.get("scale", 1.0) * s, n=p["n"] * s, q=p["q"] * s, capital=p["capital"] * s,
             profit_not_touched=p["profit_not_touched"] * s, profit_touched=p["profit_touched"] * s,
             min_profit=p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"])) * s)
    q["legs"] = [dict(lg, qty=lg["qty"] * s, est_cost_usd=lg["est_cost_usd"] * s,
                      est_fee_usd=lg["est_fee_usd"] * s) for lg in p["legs"]]
    return q


def for_owner(ev: str) -> str:
    """A paper event rewritten for a position the owner holds for real: what to do now."""
    ev = ev.replace("paper ", "")
    return ev.replace("ТОРКНУЛОСЬ — опціон продано", "ТОРКНУЛОСЬ — продавай опціон зараз; оцінка за bid")


class Executor(Protocol):
    def open(self, o: Opportunity) -> int | None: ...
    def monitor(self, res, venues) -> list[str]: ...


@dataclass
class PaperExecutor:
    db: object
    capital: float = 1000.0
    early_close: bool = True       # simulations: close early when closing now beats the plan (see _early)
    early_gain: float = 0.0        # ... by more than this many USD

    def open(self, o: Opportunity, now: datetime | None = None) -> int | None:
        if storage.has_position(self.db, o.key) or too_close(o):
            return None
        plan = plan_of(o, self.capital)
        if storage.same_level_open(self.db, plan, "auto") >= MAX_SAME_LEVEL:
            return None
        status = "open" if all(plan["filled"].values()) else "pending"
        return storage.insert_position(self.db, o.key, plan, now or datetime.now(UTC), status)

    def open_manual(self, plan: dict, key: str, now: datetime, chat_id: str | None,  # noqa: PLR0917
                    capital: float | None = None, cid: str | None = None) -> int:
        """The owner says they entered this deal: track it from the prices shown (both legs filled)."""
        p = scale_plan(plan, capital, up=True) if capital else dict(plan)
        p["filled"] = {"bet": True, "opt": True}
        return storage.insert_position(self.db, key, p, now, "open", source="manual", chat_id=chat_id,
                                       cid=cid)

    def monitor(self, res, venues, now: datetime | None = None) -> list[str]:
        """Update every open paper position from this scan's data; returns human events for alerts.
        Events of the owner's own positions are also kept in self.manual as (chat_id, text)."""
        now = now or datetime.now(UTC)
        self.manual: list[tuple[str | None, str]] = []
        self.sim: list[str] = []           # simulation events: logged, not sent
        contracts = {c.key: c for c in res.contracts}
        options = {o.key: o for o in res.options}
        events = []
        for row in storage.open_positions(self.db):
            p = json.loads(row["plan"])
            try:
                self._px: dict = {}
                if row["status"] == "pending":
                    if p["filled"].get("opt") and p["strategy"] == "reverse_hedge" and p.get("option"):
                        self._settle_option(row["id"], p, res.spots.get(p["coin"]), now)
                    ev = self._fill(row, p, contracts, options, venues, now)
                else:
                    ev = self._step(row, p, contracts, options, res.spots.get(p["coin"]), venues, now)
            except Exception as e:  # noqa: BLE001 - one position must not stop the monitor
                ev = None
                msg = f"monitor error: {e}"[:200]
                last = (json.loads(row["events"] or "[]") or [{}])[-1].get("event")
                if msg != last:     # a venue down for a day would add the same line every scan (288 a day)
                    storage.update_position(self.db, row["id"], event=msg, now=now)
            manual = (row["source"] if "source" in row.keys() else "auto") == "manual"
            if not ev and self.early_close and row["source"] == "sim" and p["strategy"] != "futures_hedge":
                ev = self._early(row, p, now)
            if manual or row["source"] == "sim":       # one mark per scan: the audit reads the path
                now_row = storage.get_position(self.db, row["id"])
                val = now_row["mtm"] if now_row["status"] in ("open", "pending") else now_row["pnl"]
                storage.add_mark(self.db, row["id"], now, val, res.spots.get(p["coin"]),
                                 self._px.get("bet"), self._px.get("opt"))
            if ev and manual:
                self.manual.append((row["chat_id"], for_owner(ev)))
            elif ev and row["source"] == "sim" and not ev.startswith("⏰"):   # a hang is told to the owner
                self.sim.append(ev)
            elif ev:
                events.append(ev)
        return events

    def _fill(self, row, p: dict, contracts: dict, options: dict, venues, now: datetime) -> str | None:
        """Maker: a resting limit is filled once the market offers at or below it (best ask <= limit)."""
        pid, lim, filled = row["id"], p["limits"], p["filled"]
        title = f"#{pid} {p['coin']} {p['contract']['title']}"
        cross = "other" in p          # cross_venue and ladder: two prediction markets
        c = contracts.get(p["contract"]["key"])
        if c is None or (c.yes_bid or 0) >= TOUCHED_YES_BID:      # resolved or touched while pending
            touched, settled_no = c is not None, False
            if c is None:
                # gone from the scan is NOT a touch by itself (#88, #91 were booked as touched losses; the
                # price never reached the level): ask the venue, on the settlement schedule
                due, late = self._status_due(row, p, now)
                if not due:
                    return late
                st = self._state(p["contract"], contracts, venues)
                touched = st["yes_won"] is True or \
                    (not st["closed"] and (st["yes_bid"] or 0) >= TOUCHED_YES_BID)
                settled_no = st["closed"] and st["yes_won"] is False
                if not (touched or settled_no):
                    return None
            if filled["bet"] and not filled["opt"]:
                bet = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
                wins = touched if cross else settled_no      # cross: the bet leg is YES; reverse hedge: NO
                pnl = (p["n"] if wins else 0.0) - bet
                status = "closed" if cross else ("touched" if touched else "not_touched")
                storage.update_position(self.db, pid, status=status, pnl=pnl, now=now,
                                        event=f"{'touched' if touched else 'resolved'} with one leg filled")
                what = "торкнулось" if touched else "розраховано"
                return f"⚠️ paper {title}: {what}, коли виконалась лише одна нога — P&L ${pnl:+.2f}"
            if filled["opt"] and not filled["bet"] and not cross:     # hedge first: only the option is held
                return self._sell_option(row, p, options, touched, now)
            storage.update_position(self.db, pid, status="cancelled", pnl=0.0,
                                    event="cancelled: market moved before the limits filled", now=now)
            return None
        bet_ask = c.yes_ask if cross else c.no_ask
        if not filled["bet"] and bet_ask is not None and bet_ask <= lim["bet"] + 1e-9:
            filled["bet"] = True
        if cross:
            oc = contracts.get(p["other"]["key"])
            second_ask = oc.no_ask if oc else None
        else:
            oq = options.get(p["option"]["key"])
            second_ask = oq.ask if oq else None
        if not filled["opt"] and second_ask is not None and second_ask <= lim["opt"] + 1e-9:
            filled["opt"] = True
        storage.update_plan(self.db, pid, p)
        if filled["bet"] and filled["opt"]:
            storage.update_position(self.db, pid, status="open", event="limits filled", now=now)
            return f"📄 paper {title}: обидва ліміти виконані — позиція відкрита"
        if not filled["bet"] and not filled["opt"]:
            opened = datetime.fromisoformat(row["opened"])
            if (now - opened).total_seconds() / 3600.0 >= PENDING_HOURS:
                storage.update_position(self.db, pid, status="cancelled", pnl=0.0, now=now,
                                        event=f"cancelled: limits not filled in {PENDING_HOURS:.0f} h")
            return None
        if filled["opt"] and not filled["bet"] and not cross:
            # hedge first: holding only the option is safe (a touch pays it), so the bet limit may wait
            hours = (now - datetime.fromisoformat(row["opened"])).total_seconds() / 3600.0
            if hours < PENDING_HOURS:
                return None
            extra = max((bet_ask or 9.9) - lim["bet"], 0.0) * p["n"]
            if bet_ask is None or min(p["profit_not_touched"], p["profit_touched"]) - extra <= 0:
                return self._sell_option(row, p, options, False, now)
        # one leg filled: finish the other at market AT ONCE (legging cost reduces both branches). Waiting for
        # the limit left the bet unhedged: 7 of the first 33 simulated reverse hedges were touched in that gap
        # and lost the whole bet (-$2,586 against a plan of +$90) - far more than the spread the limit saves.
        leg = "opt" if filled["bet"] else "bet"
        ask = second_ask if leg == "opt" else bet_ask
        if ask is None:
            return None
        qty = (p["q"] if not cross else p["n"]) if leg == "opt" else p["n"]
        extra = max(ask - lim[leg], 0.0) * qty
        locked = min(p["profit_not_touched"], p["profit_touched"]) - extra
        if locked < 0:
            # the pair at market would lock in a loss (#8, #12, #157, #173, #183: plans of +$10..+$18 turned
            # into -$11..-$43): sell the filled prediction leg back at its bid if that loses less
            back = self._sell_back(p, "opt" if leg == "bet" else "bet", c, contracts)
            if back is not None and back[0] > locked:
                pnl, px = back
                storage.update_position(self.db, pid, status="unfilled", pnl=pnl, now=now,
                                        event=f"pair too dear at {ask:.4g}: filled leg sold back at {px:.4g}")
                return (f"📄 paper {title}: друга нога подорожчала ({ask:.4g}) — виконану ногу продано, "
                        f"P&L ${pnl:+.2f} замість ${locked:+.2f}")
        p["capital"] += extra
        p["profit_not_touched"] -= extra
        p["profit_touched"] -= extra
        filled[leg] = True
        storage.update_plan(self.db, pid, p)
        storage.update_position(self.db, pid, status="open", now=now,
                                event=f"legging: {leg} leg bought at market {ask:.4g}, +${extra:.2f}")
        return f"⚠️ paper {title}: друга нога докуплена маркетом за {ask:.4g}, дорожче на ${extra:.2f}"

    def _status_due(self, row, p: dict, now: datetime) -> tuple[bool, str | None]:
        """When to ask a venue whether a market that left the scan has settled. Before the deadline a missing
        market was most likely touched (one-touch markets resolve at once): every scan. After it, settlement
        takes minutes to hours: every scan for the first hour, every 15 min up to 6 h, then hourly. A market
        still unsettled a day after its deadline is reported once (21.12: 31 positions hung for up to 6.5 days
        unnoticed while Polymarket's status call missed closed markets)."""
        end = datetime.fromisoformat(p["contract"]["window_end"])
        age_h = (now - end).total_seconds() / 3600.0
        last = p.get("status_checked")
        every = 0.0 if age_h <= 1.0 else 15.0 if age_h <= 6.0 else 60.0
        if last and every and (now - datetime.fromisoformat(last)).total_seconds() / 60.0 < every:
            seen = {e["event"] for e in json.loads(row["events"] or "[]")}
            if age_h > OVERDUE_HOURS and "overdue" not in seen:
                storage.update_position(self.db, row["id"], event="overdue", now=now)
                return False, (f"⏰ paper #{row['id']} {p['coin']} {p['contract']['title']}: дедлайн минув "
                               f"{age_h:.0f} год тому, біржа ще не розрахувала — перевір вручну")
            return False, None
        p["status_checked"] = storage.iso(now)
        storage.update_plan(self.db, row["id"], p)
        return True, None

    def _settle_option(self, pid: int, p: dict, spot, now: datetime) -> None:
        """An option expiring before the bet settles to its intrinsic value at the spot of the first scan
        after expiry (verify then takes the venue's own settlement price)."""
        opt = p["option"]
        if datetime.fromisoformat(opt["expiry"]) > now or p.get("opt_settled") is not None or not spot:
            return
        k = opt["strike"]
        p["opt_settled"] = p["q"] * (max(k - spot, 0.0) if opt["opt_type"] == "put" else max(spot - k, 0.0))
        storage.update_plan(self.db, pid, p)

    def _sell_back(self, p: dict, held: str, c, contracts: dict) -> tuple[float, float] | None:
        """P&L and price of selling a filled prediction leg back at its bid (an option is sold by
        _sell_option). held: 'bet' (YES on a cross deal, NO on a reverse hedge) or 'opt' (cross: the other
        market's NO). None where the leg is an option or there is no bid."""
        cross = "other" in p
        if held == "opt" and not cross:
            return None
        mk = c if held == "bet" else contracts.get(p["other"]["key"])
        if mk is None:
            return None
        bid = (mk.yes_bid if cross else mk.no_bid) if held == "bet" else mk.no_bid
        if not bid:
            return None
        n = p["n"]
        leg = p["legs"][0 if held == "bet" else 1]
        fee = bet_fee(mk.venue, n, bid, mk.fee_rate, mk.fee_exponent)
        pnl = n * bid - fee - leg["est_cost_usd"] - leg["est_fee_usd"]
        return pnl, bid

    def _sell_option(self, row, p: dict, options: dict, touched: bool, now: datetime) -> str:
        """Hedge first, the bet never filled: sell the option back at its bid (at a touch, at least its
        intrinsic value at the barrier). The result is the option's round trip, usually a small loss."""
        opt, q = p["option"], p["q"]
        oq = options.get(opt["key"])
        bid = oq.bid if oq and oq.bid else 0.0
        lvl = p["contract"]["level"]
        k = opt["strike"]
        intrinsic = max(k - lvl, 0.0) if opt["opt_type"] == "put" else max(lvl - k, 0.0)
        expired = datetime.fromisoformat(opt["expiry"]) <= now
        # expired: settled at its intrinsic value (no fee), not sold
        px = (p.get("opt_settled") or 0.0) / q if expired and q else max(bid, intrinsic if touched else 0.0)
        leg = p["legs"][1]
        cost = leg["est_cost_usd"] + leg["est_fee_usd"]
        fee = option_fee(px, lvl, q, opt["fee_rate"], opt["fee_cap"]) if px and not expired else 0.0
        pnl = q * px - fee - cost
        # its own status: the bet was never held, so there is no venue settlement to check (verify.DONE)
        status = "unfilled"
        storage.update_position(self.db, row["id"], status=status, pnl=pnl, now=now,
                                event=f"bet never filled: option sold back at {px:.4g}")
        how = "торкнулось до виконання ставки" if touched else "ставка не виконалась"
        return (f"📄 paper #{row['id']} {p['coin']} {p['contract']['title']}: {how} — опціон "
                f"продано, P&L ${pnl:+.2f}")

    def _state(self, cp: dict, contracts: dict, venues) -> dict:
        c = contracts.get(cp["key"])
        if c:
            return {"closed": False, "yes_won": None, "yes_bid": c.yes_bid, "yes_ask": c.yes_ask}
        st = venues.status(cp["venue"], cp["market_id"])
        st.setdefault("yes_ask", None)
        return st

    def _step(self, row, p: dict, contracts: dict, options: dict, spot, venues, now: datetime) -> str | None:
        pid, n, q, cap = row["id"], p["n"], p["q"], p["capital"]
        title = f"#{pid} {p['coin']} {p['contract']['title']}"
        if p["contract"]["key"] not in contracts:          # gone from the scan: ask the venue, on a schedule
            if p["strategy"] in ("reverse_hedge",) and p.get("option"):
                self._settle_option(pid, p, spot, now)    # at the first scan after expiry, not the next check
            due, late = self._status_due(row, p, now)
            if not due:
                return late
        st = self._state(p["contract"], contracts, venues)

        if p["strategy"] == "digital_spread":
            return self._digital(row, p, st, options, spot, now)
        if p["strategy"] == "mirror_hedge":
            return self._mirror(row, p, st, options, spot, now)
        if p["strategy"] == "futures_hedge":
            return self._futures(row, p, st, venues, spot, now)

        if "other" in p:              # cross_venue and ladder: YES on one market + NO on another
            if not st["closed"] or st["yes_won"] is None:
                oc = contracts.get(p["other"]["key"])
                if not st["closed"] and oc and st.get("yes_bid") is not None and oc.no_bid is not None:
                    mtm = n * st["yes_bid"] + n * oc.no_bid - cap
                    self._px = {"bet": st["yes_bid"], "opt": oc.no_bid}
                    storage.update_position(self.db, pid, mtm=mtm, now=now)
                return None
            other = venues.status(p["other"]["venue"], p["other"]["market_id"])
            if not other["closed"] or other["yes_won"] is None:
                return None
            pnl = n * float(st["yes_won"]) + n * float(not other["yes_won"]) - cap
            storage.update_position(self.db, pid, status="closed", pnl=pnl, event="resolved", now=now)
            return f"📄 paper {title}: розрахунок, P&L ${pnl:+.2f}"

        opt = p["option"]
        oq = options.get(opt["key"])
        bid = oq.bid if oq and oq.bid else 0.0
        expired = datetime.fromisoformat(opt["expiry"]) <= now
        # an option that expires before the bet settles to its intrinsic value: cash kept by the position
        # (21.12: #119 was booked +$39.52 with the expired call at 0; it had settled in the money, +$524.91)
        self._settle_option(pid, p, spot, now)
        settled = (p.get("opt_settled") or 0.0) if expired else 0.0
        touched = st["yes_won"] is True or (not st["closed"] and (st["yes_bid"] or 0) >= TOUCHED_YES_BID)
        if touched:
            value = settled if expired else q * bid
            if not bid and not expired:   # no quote: intrinsic at the current spot (the barrier if none)
                k, at = opt["strike"], spot or p["contract"]["level"]
                value = q * max(k - at, 0.0) if opt["opt_type"] == "put" else q * max(at - k, 0.0)
            fee = 0.0 if expired else option_fee(value / q if q else 0.0, spot or p["contract"]["level"], q,
                                                 opt["fee_rate"], opt["fee_cap"])   # settled: no sale, no fee
            pnl = value - fee - cap
            how = f"option expired, settled at ${value:.2f}" if expired else \
                f"option sold at {bid:.2f}" if bid else (
                f"no bid: option valued at intrinsic {value / q if q else 0.0:.2f} on spot {spot:g}" if value
                else "option sold at 0.00")
            storage.update_position(self.db, pid, status="touched", pnl=pnl, event=f"touched: {how}", now=now)
            return (f"📄 paper {title}: ТОРКНУЛОСЬ — опціон продано, P&L ${pnl:+.2f} "
                    f"(план B ${p['profit_touched']:+.2f})")
        if st["closed"] and st["yes_won"] is False:
            # the option left over is sold at its bid, with the sale fee (as at a touch); expired: settled
            fee = option_fee(bid, spot or p["contract"]["level"], q, opt["fee_rate"], opt["fee_cap"]) \
                if bid and not expired else 0.0
            pnl = n + (q * bid - fee if not expired else settled) - cap
            storage.update_position(self.db, pid, status="not_touched", pnl=pnl, event="resolved NO", now=now)
            return f"📄 paper {title}: не торкнулось, NO = $1, P&L ${pnl:+.2f}"

        no_bid = 1.0 - st["yes_ask"] if st.get("yes_ask") else 1.0 - (st.get("yes_bid") or 0.0) - 0.01
        mtm = n * no_bid + (settled if expired else q * bid) - cap
        self._px = {"bet": no_bid, "opt": bid}
        storage.update_position(self.db, pid, mtm=mtm, now=now)
        lvl = p["contract"]["level"]
        seen = {e["event"] for e in json.loads(row["events"] or "[]")}
        # uncovered only while the bet's window is still running: after its end the bet is just settling
        if expired and "uncovered" not in seen and datetime.fromisoformat(p["contract"]["window_end"]) > now:
            storage.update_position(self.db, pid, event="uncovered", now=now)
            return f"⚠️ paper {title}: опціон сплив, ставка ще відкрита — вікно без покриття"
        if spot:
            dist = (spot - lvl) / lvl if p["contract"]["kind"] == TOUCH_DOWN else (lvl - spot) / lvl
            if dist < NEAR_BARRIER and "near" not in seen:
                storage.update_position(self.db, pid, event="near", now=now)
                return (f"⚠️ paper {title}: ціна {spot:g} за {dist:.1%} від бар'єра {lvl:g} — "
                        f"готуйся продати опціон (H* = {p['recovery_level']:.6g})")
        return None

    def _early(self, row, p: dict, now: datetime) -> str | None:
        """Simulation: if selling both legs now (at this scan's bids, minus exit fees estimated as the entry
        fees) gives more than the plan's guaranteed minimum, close now: more money, sooner, no tail risk."""
        cur = storage.get_position(self.db, row["id"])
        if cur["status"] != "open" or cur["mtm"] is None:
            return None
        # selling the whole size moves through the bids: the best bid x size overstates it (25 of 25 early
        # closes beat the plan by 2x). EXIT_SLIPPAGE of the legs' value is taken off as well.
        exit_fees = sum(lg.get("est_fee_usd") or 0.0 for lg in p["legs"])
        exit_fees += EXIT_SLIPPAGE * max(cur["mtm"] + p["capital"], 0.0)
        now_val = cur["mtm"] - exit_fees
        plan = p.get("min_profit", min(p["profit_not_touched"], p["profit_touched"]))
        if now_val <= 0 or now_val <= plan + self.early_gain:
            return None
        # confirmed only by the previous scan too: one scan's quotes can be stale, crossed or in wrong units
        # (live #78 jumped from +$3k to +$44.7k in one scan), and the legs are quoted minutes apart
        prev = [m["mtm"] for m in storage.get_marks(self.db, row["id"]) if m["mtm"] is not None]
        if not prev or prev[-1] - exit_fees <= max(plan + self.early_gain, 0.0):
            return None
        storage.update_position(self.db, row["id"], status="early", pnl=now_val, now=now,
                                event=f"early close: ${now_val:.2f} now vs plan ${plan:.2f}")
        return (f"📄 sim #{row['id']} {p['coin']} {p['contract']['title']}: закрито достроково — "
                f"${now_val:+.2f} зараз проти плану ${plan:+.2f}")

    def _futures(self, row, p: dict, st: dict, venues, spot, now: datetime) -> str | None:
        """YES + perpetual (futhedge.py): funding charged every scan; closed on the touch (the bet pays), at
        the deadline (the bet is lost) or at RR 1.0 (the perp has paid for the bet: perp closed, bet sold)."""
        pid, n, q, f = row["id"], p["n"], p["q"], p["perp"]
        title = f"#{pid} {p['coin']} {p['contract']['title']}"
        perp = venues.perp(p["coin"]) if hasattr(venues, "perp") else None
        px = (perp or {}).get("price") or spot
        if not px:
            return None
        d = 1.0 if f["side"] == "long" else -1.0
        last = datetime.fromisoformat(f.get("ts") or row["opened"])
        hours = max((now - last).total_seconds() / 3600.0, 0.0)
        f["funding"] = f.get("funding", 0.0) + d * q * px * (perp or {}).get("funding", 0.0) * hours / 8.0
        f["ts"] = storage.iso(now)
        storage.update_plan(self.db, pid, p)
        fut = d * q * (px - f["entry"])
        yes = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
        base = fut - f["funding"] - 2.0 * f["fee"] - yes
        self._px = {"bet": st.get("yes_bid"), "opt": px}
        touched = st["yes_won"] is True or (not st["closed"] and (st.get("yes_bid") or 0) >= TOUCHED_YES_BID)
        if touched:
            pnl = n + base
            storage.update_position(self.db, pid, status="touched", pnl=pnl, now=now,
                                    event=f"touched: bet paid, perp closed at {px:g}")
            return (f"📄 sim {title}: ТОРКНУЛОСЬ — ставка заплатила, ф'ючерс закрито по {px:g}, "
                    f"P&L ${pnl:+.2f}")
        if st["closed"] and st["yes_won"] is False:
            storage.update_position(self.db, pid, status="not_touched", pnl=base, now=now,
                                    event=f"resolved NO: perp closed at {px:g}")
            return (f"📄 sim {title}: не торкнулось — ставка згоріла, ф'ючерс закрито по {px:g}, "
                    f"P&L ${base:+.2f}")
        yb = st.get("yes_bid") or 0.0
        mtm = n * yb + base
        if fut - f["funding"] >= yes:                   # RR 1.0: the perp has paid for the bet
            storage.update_position(self.db, pid, status="early", pnl=mtm, now=now,
                                    event=f"RR 1.0: perp closed at {px:g}, bet sold at {yb:.3f}")
            return (f"📄 sim {title}: RR 1.0 — ф'ючерс закрито по {px:g}, ставку продано по {yb:.3f}, "
                    f"P&L ${mtm:+.2f}")
        storage.update_position(self.db, pid, mtm=mtm, now=now)
        return None

    def _mirror(self, row, p: dict, st: dict, options: dict, spot, now: datetime) -> str | None:
        """YES + sold option: touched -> buy the option back at the ask of this scan; the option expired
        untouched -> it settles at its intrinsic value on the spot (estimate); marked as YES bid - buyback."""
        pid, n, q, opt, m = row["id"], p["n"], p["q"], p["option"], p["mirror"]
        title = f"#{pid} {p['coin']} {p['contract']['title']}"
        yes = p["legs"][0]["est_cost_usd"] + p["legs"][0]["est_fee_usd"]
        kept = q * m["bid"] - p["legs"][1]["est_fee_usd"]
        k, call = opt["strike"], opt["opt_type"] == "call"
        expired = datetime.fromisoformat(opt["expiry"]) <= now
        if expired and m.get("settled") is None and spot:
            m["settled"] = q * (max(spot - k, 0.0) if call else max(k - spot, 0.0))
            storage.update_plan(self.db, pid, p)
            storage.update_position(self.db, pid, now=now,
                                    event=f"option expired: short settled ${m['settled']:.2f} "
                                          f"at spot {spot:g}")
        oq = options.get(opt["key"])
        px = spot or p["contract"]["level"]

        def back() -> float | None:          # what closing the short costs now, fees included
            if expired:
                return m.get("settled")
            ask = oq.ask if oq and oq.ask else None
            if ask is None:
                t = (datetime.fromisoformat(opt["expiry"]) - now).total_seconds() / (365.0 * 86400.0)
                ask = bs_price(opt["opt_type"], px, k, t, m.get("iv") or 0.6)
            return q * (ask + option_fee(ask, px, 1.0, opt["fee_rate"], opt["fee_cap"]))

        touched = st["yes_won"] is True or (not st["closed"] and (st.get("yes_bid") or 0) >= TOUCHED_YES_BID)
        if touched:
            cost = back() or 0.0
            pnl = n - yes + kept - cost
            storage.update_position(self.db, pid, status="touched", pnl=pnl, now=now,
                                    event=f"touched: short option closed for ${cost:.2f}")
            return (f"📄 sim {title}: ТОРКНУЛОСЬ — YES виграв, опціон викуплено за ${cost:,.2f}, "
                    f"P&L ${pnl:+.2f} (план B ${p['profit_touched']:+.2f})")
        if st["closed"] and st["yes_won"] is False:
            pnl = kept - yes - (back() or 0.0)
            storage.update_position(self.db, pid, status="not_touched", pnl=pnl, event="resolved NO", now=now)
            return f"📄 sim {title}: не торкнулось, премія лишилась, P&L ${pnl:+.2f}"
        cost = back()
        if cost is None or st.get("yes_bid") is None:
            return None
        mtm = n * st["yes_bid"] - yes + kept - cost
        self._px = {"bet": st["yes_bid"], "opt": cost / q if q else None}
        storage.update_position(self.db, pid, mtm=mtm, now=now)
        return None

    def _digital(self, row, p: dict, st: dict, options: dict, spot, now: datetime) -> str | None:
        """R2: marked as bet bid + long bid - short ask; settled at the expiry on the spot (estimate)."""
        pid, n, q, cap = row["id"], p["n"], p["q"], p["capital"]
        title = f"#{pid} {p['coin']} {p['contract']['title']}"
        lo, sh = p["option"], p["short"]
        side = p["legs"][0]["outcome"]
        if datetime.fromisoformat(lo["expiry"]) <= now:
            if not spot:
                return None
            x, k_lo, k_sh = p["contract"]["level"], lo["strike"], sh["strike"]
            bet = n * float(spot < x if side == "NO" else spot >= x)
            if lo["opt_type"] == "call":
                spread = q * min(max(spot - k_lo, 0.0), k_sh - k_lo)
            else:
                spread = q * min(max(k_lo - spot, 0.0), k_lo - k_sh)
            pnl = bet + spread - cap
            storage.update_position(self.db, pid, status="closed", pnl=pnl, now=now,
                                    event=f"settled (estimate at spot {spot:g})")
            return f"📄 paper {title}: розрахунок (оцінка за спотом {spot:g}), P&L ${pnl:+.2f}"
        ol, os_ = options.get(lo["key"]), options.get(sh["key"])
        if st.get("yes_bid") is None or not (ol and os_ and ol.bid and os_.ask):
            return None
        bet_bid = st["yes_bid"] if side == "YES" else 1.0 - (st.get("yes_ask") or st["yes_bid"] + 0.01)
        mtm = n * bet_bid + q * (ol.bid - os_.ask) - cap
        self._px = {"bet": bet_bid, "opt": ol.bid - os_.ask}
        storage.update_position(self.db, pid, mtm=mtm, now=now)
        return None
