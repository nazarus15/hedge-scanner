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
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from . import storage
from .alerts import MANUAL, PAGE, _money, _rate, format_opportunity, title
from .models import Opportunity, safe_cross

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
                out.append(f"✅ {escape(v)} знову працює")
            if since:
                storage.meta_set(db, f"down:{v}", "")
                storage.meta_set(db, f"down_told:{v}", "")
            continue
        if not since:
            storage.meta_set(db, f"down:{v}", storage.iso(now))
        elif not told and now - datetime.fromisoformat(since) >= timedelta(minutes=DOWN_ALERT_MIN):
            mins = (now - datetime.fromisoformat(since)).total_seconds() / 60
            err = escape(str(h.get("error", ""))[:150])
            out.append(f"⚠️ <b>{escape(v)} не відповідає {mins:.0f} хв</b>\n{err}")
            storage.meta_set(db, f"down_told:{v}", storage.iso(now))
    return out


# ---------- what to post ----------

def openable(res) -> list[Opportunity]:
    """Deals that pass the filters now — the same set the page lists in its main tables, best APR first."""
    cross = [o for o in res.cross if safe_cross(o.contract, o.other_contract)]
    extra = getattr(res, "digital", []) + getattr(res, "ladder", [])
    return sorted(res.opportunities + cross + extra, key=lambda o: -o.apr)


GROUPS = [("reverse_hedge", "🛡 Хедж ставка + опціон"), ("cross_venue", "🔀 Між майданчиками"),
          ("ladder", "🪜 Драбина рівнів"), ("digital_spread", "🎯 Ставка проти спреду")]


HOT_APR = 0.50      # above this APR a post is flagged with HOT in its first line (the notification preview)
HOT = "‼️"


def hot(o: Opportunity) -> bool:
    """APR above HOT_APR. Deals shorter than 2 days show no APR (it is meaningless there), so never hot."""
    return o.days >= 2 and o.apr > HOT_APR


def headline(o: Opportunity) -> str:
    """First line of a new-deal post: a hot deal says so before anything else, so the preview shows it."""
    return f"{HOT} APR {o.apr:.0%} · Нова зв'язка" if hot(o) else "🆕 Нова зв'язка"


def one_line(o: Opportunity) -> str:
    """'🛡 BTC ↑65,000 · до 01.01 — +$7.27 · APR 19% · 17 дн', the name links to the page card;
    a hot deal starts with HOT."""
    line = f"{title(o, f'{PAGE}#{o.anchor}')[2:]} — <b>{_money(o.min_profit)}</b> · {_rate(o)}"
    return f"{HOT} {line}" if hot(o) else line


def digest(deals: list[Opportunity], now: datetime) -> list[str]:
    """Hourly digest split into messages under the Telegram limit."""
    n_hot = sum(1 for o in deals if hot(o))
    head = (f"{HOT + ' ' if n_hot else ''}🕐 <b>Зведення · {now:%d.%m %H:%M} UTC</b>\n"
            f"Зараз можна відкривати: {len(deals)}"
            + (f" · {HOT} APR понад {HOT_APR:.0%}: {n_hot}" if n_hot else ""))
    tail = f"\n\n<a href=\"{PAGE}\">Усі угоди на сайті</a>\n<i>{MANUAL}</i>"
    if not deals:
        return [f"{head}\n\nЗараз жодна зв'язка не проходить фільтри.{tail}"]
    msgs, cur = [], head + "\n"
    groups = [(name, [o for o in deals if o.strategy == s]) for s, name in GROUPS]
    for name, items in groups:
        if not items:
            continue
        block = [f"\n<b>{name}</b>"] + [f"• {one_line(o)}" for o in items]
        for line in block:
            line = line if line.startswith("\n") else "\n" + line
            if len(cur) + len(line) > MAX_LEN:
                msgs.append(cur)
                cur = f"<b>Зведення · {now:%d.%m %H:%M} UTC</b> (далі)\n"
            cur += line
    if len(cur) + len(tail) <= MAX_LEN:
        msgs.append(cur + tail)
    else:
        msgs += [cur, tail.strip()]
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
        try:
            r = self.http.post(f"{API}/bot{self.token}/{method}", json=params)
            d = r.json()
        except Exception as e:      # an httpx error's text may carry the URL, i.e. the token: type only
            raise RuntimeError(f"Telegram {method}: {type(e).__name__}") from None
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
        for part in split_message(text):     # Telegram refuses a message over 4,096 characters whole
            self.call("sendMessage", chat_id=self.channel, text=part, parse_mode="HTML",
                      disable_web_page_preview=True)
            time.sleep(1.0)        # channels: stay far below 20 messages per minute
        return True


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Parts of at most `limit` characters, cut between lines (a tag never spans lines in these texts)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if len(line) > limit and cur:               # keep the order: what came before goes first
            parts.append(cur)
            cur = ""
        while len(line) > limit:                    # one huge line: cut hard
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    return [*parts, cur] if cur else parts


class Outbox(Telegram):
    """Collects the messages instead of sending them: the workflow posts them once the page with the same
    deals is live (job `post`), so a link in the channel never points to a page that does not have it yet."""

    def __init__(self, tg: Telegram):
        super().__init__(tg.token, tg.channel, tg._http)
        self.messages: list[str] = []

    def send(self, text: str) -> bool:
        if not self.token or not self.channel:
            print(f"[channel] {text}")
            return False
        self.messages.extend(split_message(text))
        return True

    def write(self, path: str) -> None:
        Path(path).write_text(json.dumps({"chat_id": self.channel, "messages": self.messages},
                                          ensure_ascii=False), encoding="utf-8")


def resolve(db, configured: str | None, http=None) -> Telegram:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    env = (os.getenv("TELEGRAM_CHANNEL_ID") or "").strip()      # a pasted secret may end in a newline
    channel = env or configured or storage.meta_get(db, "channel_id")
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
    from .bot import TRADE

    enter = f"{TRADE}#/d/"
    for o in fresh[:MAX_NEW_PER_RUN]:
        if tg.send(headline(o) + "\n\n" + format_opportunity(o, enter)):
            posted["new"] += 1
            announce(db, o)
    if len(fresh) > MAX_NEW_PER_RUN:
        tg.send(f"…і ще {len(fresh) - MAX_NEW_PER_RUN} нових — <a href=\"{PAGE}\">на сайті</a>")
    if gone_lines and not first and not hush:
        tg.send("⌛ <b>Більше не проходять</b>\n\n" + "\n".join(f"• {x}" for x in gone_lines[:15]))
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
