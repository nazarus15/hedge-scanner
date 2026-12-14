"""Telegram channel: hourly digest of every deal that can be opened now + a post for each new deal.

Runs inside every scan (GitHub Actions, every 5 min). Needs the bot token (TELEGRAM_BOT_TOKEN, a
repository secret) and the bot added to the channel as an administrator allowed to post. The channel is
taken from TELEGRAM_CHANNEL_ID / config `channel.id`, or discovered automatically: when the bot is made
an admin of a channel, Telegram reports it in getUpdates and the id is remembered in data/arb.db.
Without a token or a channel the posts are printed to the log. Nothing here trades.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hedge_scanner.notify import DISCLAIMER

from . import storage
from .alerts import PAGE, format_opportunity
from .models import TOUCH_DOWN, Opportunity

log = logging.getLogger(__name__)
API = "https://api.telegram.org"
MAX_LEN = 3800             # Telegram limit is 4096 characters per message
MAX_NEW_PER_RUN = 8
KYIV = ZoneInfo("Europe/Kyiv")
QUIET = (0, 7)              # Kyiv hours without single posts; the digest only every 3 h
QUIET_DIGEST_MIN = 180.0
DOWN_ALERT_MIN = 30.0       # a source that fails this long gets one post (and one when it is back)


def quiet(now: datetime) -> bool:
    h = now.astimezone(KYIV).hour
    return QUIET[0] <= h < QUIET[1]


def gone(db, deals: list[Opportunity]) -> list[str]:
    """Lines of the deals announced in the channel ("🆕") that no longer pass (state kept in meta)."""
    announced = json.loads(storage.meta_get(db, "announced") or "{}")
    cur = {o.key for o in deals}
    out = [line for k, line in announced.items() if k not in cur]
    storage.meta_set(db, "announced", json.dumps({k: v for k, v in announced.items() if k in cur},
                                                 ensure_ascii=False))
    return out


def announce(db, o: Opportunity) -> None:
    announced = json.loads(storage.meta_get(db, "announced") or "{}")
    announced[o.key] = one_line(o)
    storage.meta_set(db, "announced", json.dumps(announced, ensure_ascii=False))


def outages(db, health: dict, now: datetime) -> list[str]:
    """'Source down for 30+ min' / 'back' messages, each once per outage."""
    out = []
    for v, h in health.items():
        since, told = storage.meta_get(db, f"down:{v}"), storage.meta_get(db, f"down_told:{v}")
        if h.get("ok", True):
            if told:
                out.append(f"✅ {v} знову працює")
            if since:
                storage.meta_set(db, f"down:{v}", "")
                storage.meta_set(db, f"down_told:{v}", "")
            continue
        if not since:
            storage.meta_set(db, f"down:{v}", storage.iso(now))
        elif not told and now - datetime.fromisoformat(since) >= timedelta(minutes=DOWN_ALERT_MIN):
            mins = (now - datetime.fromisoformat(since)).total_seconds() / 60
            out.append(f"⚠️ {v} не відповідає {mins:.0f} хв: {str(h.get('error', ''))[:150]}")
            storage.meta_set(db, f"down_told:{v}", storage.iso(now))
    return out


# ---------- what to post ----------

def openable(res) -> list[Opportunity]:
    """Deals that pass the filters now: reverse hedges and safe-direction cross pairs, best APR first."""
    cross = [o for o in res.cross if o.contract.venue == "polymarket"]
    extra = getattr(res, "digital", []) + getattr(res, "ladder", [])
    return sorted(res.opportunities + cross + extra, key=lambda o: -o.apr)


def one_line(o: Opportunity) -> str:
    c = o.contract
    arrow = "↓" if c.kind == TOUCH_DOWN else "↑"
    le = o.leg_exec or {}
    mode = ("маркет" if o.execution != "maker" else
            "ліміт" if set(le.values()) <= {"limit"} else "ліміт+маркет")
    if o.strategy == "digital_spread":
        return (f"🎯 {o.coin} вище {c.level:,.6g} о {c.window_end:%d.%m %H:%M} · "
                f"{o.legs[0].outcome} kalshi + {o.option.opt_type}-спред {o.option.venue} · "
                f"кап ${o.capital:,.0f} · "
                f"мін ${o.min_profit:,.2f}")
    if o.strategy == "ladder":
        oc = o.other_contract
        return (f"🪜 {o.coin} YES {arrow}{c.level:,.6g} до {c.window_end:%d.%m} "
                f"+ NO {arrow}{oc.level:,.6g} до {oc.window_end:%d.%m} ({c.venue}) · "
                f"кап ${o.capital:,.0f} · мін ${o.min_profit:,.2f} · "
                f"APR {o.apr:.0%} ({mode})")
    if o.strategy == "cross_venue":
        legs = f"YES {c.venue} + NO {o.other_contract.venue}"
        icon = "🔀"
    else:
        legs = f"NO {c.venue} + {o.option.opt_type} {o.option.venue} {o.option.instrument}"
        icon = "🛡"
    return (f"{icon} {o.coin} {arrow}{c.level:,.6g} до {c.window_end:%d.%m} · {legs} · "
            f"кап ${o.capital:,.0f} · мін ${o.min_profit:,.2f} · APR {o.apr:.0%} ({mode})")


def digest(deals: list[Opportunity], now: datetime) -> list[str]:
    """Hourly digest split into messages under the Telegram limit."""
    head = f"🕐 Зведення {now:%d.%m %H:%M} UTC — угод, які можна відкривати: {len(deals)}"
    if not deals:
        return [f"{head}\nЗараз жодна зв'язка не проходить фільтри.\n{PAGE}\n{DISCLAIMER}"]
    msgs, cur = [], head
    for i, o in enumerate(deals, 1):
        line = f"\n{i}. {one_line(o)}"
        if len(cur) + len(line) > MAX_LEN:
            msgs.append(cur)
            cur = f"{head} (продовження)"
        cur += line
    tail = f"\n\nДеталі і стакани: {PAGE}\n{DISCLAIMER}"
    msgs.append(cur + tail if len(cur) + len(tail) <= MAX_LEN else cur)
    if len(cur) + len(tail) > MAX_LEN:
        msgs.append(tail.strip())
    return msgs


def new_deals(db, deals: list[Opportunity], now: datetime, window_min: float) -> list[Opportunity]:
    """Deals not seen during the last window_min minutes; every current deal is marked as seen."""
    fresh = []
    cutoff = now - timedelta(minutes=window_min)
    for o in deals:
        r = db.execute("SELECT last_seen FROM channel_seen WHERE key = ?", (o.key,)).fetchone()
        if r is None or datetime.fromisoformat(r["last_seen"]) < cutoff:
            fresh.append(o)
    for o in deals:
        db.execute("INSERT INTO channel_seen(key, first_seen, last_seen) VALUES (?,?,?) "
                   "ON CONFLICT(key) DO UPDATE SET last_seen = excluded.last_seen",
                   (o.key, storage.iso(now), storage.iso(now)))
    db.commit()
    return fresh


# ---------- Telegram ----------

class Telegram:
    def __init__(self, token: str | None, channel: str | None, http=None):
        self.token, self.channel = token, channel
        self._http = http

    @property
    def http(self):
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=20)
        return self._http

    def call(self, method: str, **params) -> dict:
        r = self.http.post(f"{API}/bot{self.token}/{method}", json=params)
        d = r.json()
        if not d.get("ok"):
            # never log the URL: it contains the token
            raise RuntimeError(f"Telegram {method}: {d.get('error_code')} {d.get('description')}")
        return d["result"]

    def discover_channel(self) -> str | None:
        """Id of a channel where this bot was made an administrator (from pending updates)."""
        try:
            ups = self.call("getUpdates", allowed_updates=["my_chat_member", "channel_post"], timeout=0)
        except Exception as e:  # noqa: BLE001
            print(f"::warning::discover channel: {e}")
            return None
        objs = [next((v for v in u.values() if isinstance(v, dict)), {}) for u in ups]
        seen = sorted({str(x.get("chat", {}).get("type")) for x in objs})
        print(f"channel discovery: {len(ups)} updates, chat types {seen}")
        for u in reversed(ups):
            m = u.get("my_chat_member") or {}
            chat = m.get("chat") or (u.get("channel_post") or {}).get("chat") or {}
            status = (m.get("new_chat_member") or {}).get("status")
            if chat.get("type") == "channel" and (status in (None, "administrator", "member")):
                return str(chat["id"])
        return None

    def send(self, text: str) -> bool:
        if not self.token or not self.channel:
            print(f"[channel] {text}")
            return False
        self.call("sendMessage", chat_id=self.channel, text=text, disable_web_page_preview=True)
        time.sleep(1.0)        # channels: stay far below 20 messages per minute
        return True


def resolve(db, configured: str | None, http=None) -> Telegram:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    channel = os.getenv("TELEGRAM_CHANNEL_ID") or configured or storage.meta_get(db, "channel_id")
    tg = Telegram(token, channel, http)
    if token and not channel:
        found = tg.discover_channel()
        if found:
            storage.meta_set(db, "channel_id", found)
            tg.channel = found
            print(f"channel discovered: {found}")
        else:
            print("::warning::no Telegram channel yet: create one and add the bot as an administrator")
    return tg


def run(db, res, now: datetime, tg: Telegram, digest_every_min: float = 60.0,
        new_window_min: float = 120.0) -> dict:
    """Post new deals now and the digest when due. First run: remember the current deals silently."""
    deals = openable(res)
    live = bool(tg.token and tg.channel)
    # until the bot can post, only the "seen" table is kept: the first real post is the digest
    first = not live or storage.meta_get(db, "channel_started") is None
    fresh = new_deals(db, deals, now, new_window_min)
    posted = {"new": 0, "digest": 0}
    if first:
        if live:
            storage.meta_set(db, "channel_started", storage.iso(now))
        fresh = []
    gone_lines = gone(db, deals)
    hush = quiet(now)
    if hush:
        fresh = []          # night in Kyiv: the morning digest lists them
    for o in fresh[:MAX_NEW_PER_RUN]:
        if tg.send("🆕 Нова зв'язка\n" + format_opportunity(o)):
            posted["new"] += 1
            announce(db, o)
    if len(fresh) > MAX_NEW_PER_RUN:
        tg.send(f"…і ще {len(fresh) - MAX_NEW_PER_RUN} нових зв'язок: {PAGE}")
    if gone_lines and not first and not hush:
        tg.send("⌛ Більше не проходять:\n" + "\n".join(f"• {x}" for x in gone_lines[:15]))
        posted["gone"] = len(gone_lines)
    if not hush:
        for m in outages(db, getattr(res, "health", {}) or {}, now):
            tg.send(m)
            posted["outage"] = posted.get("outage", 0) + 1
    every = QUIET_DIGEST_MIN if hush else digest_every_min
    last = storage.meta_get(db, "last_digest")
    if first or last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=every - 5):
        for m in digest(deals, now):
            tg.send(m)
            posted["digest"] += 1
        if live:
            storage.meta_set(db, "last_digest", storage.iso(now))
    return posted
