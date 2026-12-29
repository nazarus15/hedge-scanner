"""Telegram channel: a post for each new deal, a reply to it when the deal stops passing, an hourly digest.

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

from . import fill, storage
from .alerts import MANUAL, PAGE, _money, _rate, format_opportunity, limit_only, title
from .models import Opportunity, safe_cross

log = logging.getLogger(__name__)
API = "https://api.telegram.org"
MAX_LEN = 3800             # Telegram limit is 4096 characters per message
MAX_NEW_PER_RUN = 8
KYIV = ZoneInfo("Europe/Kyiv")
QUIET = (0, 7)              # Kyiv hours without single posts; the digest only every 3 h
QUIET_DIGEST_MIN = 180.0
GONE_AFTER_MIN = 15.0       # a deal missing this long is "gone"; a shorter gap is not worth two posts
FORGET_H = 48               # a deal gone this long and back is a new one (no reply to its old post)
MAX_TRIES = 3
DIGEST_TOL = 0.20           # a profit that moved less than this does not make a digest "changed"
DOWN_ALERT_MIN = 30.0       # a source that fails this long gets one post (and one when it is back)


def quiet(now: datetime) -> bool:
    h = now.astimezone(KYIV).hour
    return QUIET[0] <= h < QUIET[1]


# ---------- what the channel already knows about each deal ----------
#
# meta `posts`: {deal key: {ref, line, seen, state, msg, tries}}. States:
#   queued  handed to the job `post`, not confirmed yet     live  the post is in the channel (msg = its id)
#   known   open at the channel's very first run: never posted alone      gone  "no longer passes" was posted
#   retry   the post failed: sent again by the next scan

def load_posts(db) -> dict[str, dict]:
    return json.loads(storage.meta_get(db, "posts") or "{}")


def save_posts(db, posts: dict[str, dict]) -> None:
    storage.meta_set(db, "posts", json.dumps(posts, ensure_ascii=False))


def delivered(db, report: dict) -> list[str]:
    """Match the queued posts with the report of the job `post` (outbox.py). A post that did not reach the
    channel is marked `retry`. Returns log lines."""
    posts, out = load_posts(db), []
    sent = report.get("sent") or {}
    for p in posts.values():
        if p["state"] != "queued":
            continue
        if p["ref"] in sent:
            p.update(state="live", msg=sent[p["ref"]], tries=0)
        else:                       # refused, or the job never got to it
            p["tries"] = p.get("tries", 0) + 1
            p["state"] = "retry" if p["tries"] < MAX_TRIES else "known"
            out.append(f"post not delivered (try {p['tries']}): {p['ref']}")
    save_posts(db, posts)
    return out


def _down(key: str, health: dict) -> bool:
    """A source of the deal is failing: its absence from the scan says nothing."""
    return any(not h.get("ok", True) and f"{v}:" in key for v, h in health.items())


def same_digest(prev: dict | None, cur: dict) -> bool:
    """The same deals with the same flags and about the same profit (within DIGEST_TOL)."""
    if prev is None or prev.keys() != cur.keys():
        return False
    return all(prev[k][1] == v[1] and abs(prev[k][0] - v[0]) <= DIGEST_TOL * max(abs(prev[k][0]), 1.0)
               for k, v in cur.items())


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
    """Deals that pass the filters now — the same set the page lists in its main tables, best APR first.
    A limit that will hardly fill (fill.LOW) stays in a folded list of the page and is not posted."""
    cross = [o for o in res.cross if safe_cross(o.contract, o.other_contract)]
    extra = getattr(res, "digital", []) + getattr(res, "ladder", [])
    return sorted((o for o in res.opportunities + cross + extra if o.fill != fill.LOW), key=lambda o: -o.apr)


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
    if o.uncovered_days > 0:
        line += f" · ⚠️ останні {o.uncovered_days * 24:.0f} год без захисту"
    if limit_only(o):
        line += " · ⏳ лімітом"
    if o.fill:
        line += f" · шанс ліміту {fill.UA[o.fill]}"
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

    def send(self, text: str, ref: str | None = None, reply_to: int | None = None) -> bool:
        """Post `text`, as a reply when reply_to is given. last_id: id of the (first) message, if known."""
        self.last_id: int | None = None
        if not self.token or not self.channel:
            print(f"[channel] {text}")
            return False
        for i, part in enumerate(split_message(text)):   # over 4,096 characters Telegram refuses it whole
            kw = ({"reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True}}
                  if reply_to and i == 0 else {})
            r = self.call("sendMessage", chat_id=self.channel, text=part, parse_mode="HTML",
                          disable_web_page_preview=True, **kw)
            if i == 0 and isinstance(r, dict):
                self.last_id = r.get("message_id")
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
        self.messages: list[dict] = []

    def send(self, text: str, ref: str | None = None, reply_to: int | None = None) -> bool:
        self.last_id = None          # known after the job `post` (delivered)
        if not self.token or not self.channel:
            print(f"[channel] {text}")
            return False
        parts = [{"text": x, "ref": None, "reply_to": None} for x in split_message(text)]
        parts[0].update(ref=ref, reply_to=reply_to)
        self.messages += parts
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


def _post_new(db, posts: dict, deals: list[Opportunity], now: datetime, tg: Telegram) -> int:
    """A post for every open deal the channel has not been told about; one that came back replies to its
    old post. What does not fit into this scan (MAX_NEW_PER_RUN) goes out with the next one."""
    from .bot import TRADE

    n = 0
    for o in deals:
        p = posts.get(o.key)
        if p and p["state"] not in ("gone", "retry"):
            continue
        if n >= MAX_NEW_PER_RUN:
            break
        back = bool(p) and p["state"] == "gone"
        head = headline(o).replace("🆕 Нова зв'язка", "🔁 Знову проходить") if back else headline(o)
        ref = f"{o.anchor}@{storage.iso(now)}"
        if not tg.send(head + "\n\n" + format_opportunity(o, f"{TRADE}#/d/"), ref=ref,
                       reply_to=p.get("msg") if back else None):
            continue
        posts[o.key] = {"ref": ref, "line": one_line(o), "seen": storage.iso(now), "msg": tg.last_id,
                        "state": "live" if tg.last_id else "queued", "tries": (p or {}).get("tries", 0)}
        n += 1
    return n


def _post_gone(posts: dict, now: datetime, tg: Telegram, health: dict, after_min: float) -> int:
    """'No longer passes' as a reply to the deal's own post, once it has been missing for after_min."""
    n = 0
    for k, p in list(posts.items()):
        missing = now - datetime.fromisoformat(p["seen"])
        if missing < timedelta(minutes=after_min) or _down(k, health):
            continue
        if p["state"] in ("known", "retry"):         # never posted alone: nothing to close
            del posts[k]
        elif p["state"] == "gone":
            if missing > timedelta(hours=FORGET_H):
                del posts[k]
        elif n < MAX_NEW_PER_RUN and tg.send(f"⌛ <b>Більше не проходить</b>\n{p['line']}",
                                             reply_to=p.get("msg")):
            p["state"] = "gone"
            n += 1
    return n


def run(db, res, now: datetime, tg: Telegram, digest_every_min: float = 60.0,
        gone_after_min: float = GONE_AFTER_MIN) -> dict:
    """Post new deals, deals that stopped passing (as replies), outages, and the digest when it is due and
    says something new. First run: the digest only, the deals open now are remembered silently."""
    deals = openable(res)
    health = getattr(res, "health", {}) or {}
    posted = {"new": 0, "digest": 0}
    live = bool(tg.token and tg.channel)
    first = not live or storage.meta_get(db, "channel_started") is None
    posts = load_posts(db)
    hush = quiet(now)               # night in Kyiv: what is still open in the morning is posted then
    if live:
        for o in deals:
            if o.key in posts and posts[o.key]["state"] != "gone":
                posts[o.key]["seen"] = storage.iso(now)
        if first:
            storage.meta_set(db, "channel_started", storage.iso(now))
            for o in deals:
                posts[o.key] = {"ref": "", "line": one_line(o), "seen": storage.iso(now), "msg": None,
                                "state": "known"}
        elif not hush:
            try:
                posted["new"] = _post_new(db, posts, deals, now, tg)
                n = _post_gone(posts, now, tg, health, gone_after_min)
                if n:
                    posted["gone"] = n
            finally:                # a failed call must not repeat the posts already sent
                save_posts(db, posts)
        save_posts(db, posts)
    if not hush:
        for m in outages(db, health, now):
            tg.send(m)
            posted["outage"] = posted.get("outage", 0) + 1
    if sum(posted.values()):
        storage.meta_set(db, "posted_since_digest", "1")
    every = QUIET_DIGEST_MIN if hush else digest_every_min
    last = storage.meta_get(db, "last_digest")
    if first or last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=every - 5):
        cur = {o.key: [round(o.min_profit, 2), hot(o)] for o in deals}
        prev = json.loads(storage.meta_get(db, "digest_state") or "null")
        if not first and not storage.meta_get(db, "posted_since_digest") and same_digest(prev, cur):
            posted["digest_skipped"] = 1        # the channel's last message already says this
        else:
            for m in digest(deals, now):
                tg.send(m)
                posted["digest"] += 1
            if live:
                storage.meta_set(db, "digest_state", json.dumps(cur))
                storage.meta_set(db, "posted_since_digest", "")
        if live:
            storage.meta_set(db, "last_digest", storage.iso(now))
    return posted
