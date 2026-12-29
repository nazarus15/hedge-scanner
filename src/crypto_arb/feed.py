"""Option quotes from venues that GitHub's US runners cannot reach (Bybit, Binance), collected on the
owner's own computer (Ukraine: both venues serve it) and handed to the cloud scan through a git branch.

  owner's PC, every 10 min:  python -m crypto_arb feed --push
      reads contracts.json (written by the cloud scan to the `data` branch, public raw URL),
      fetches Bybit/Binance option quotes + order books of the candidates, pushes feed.json to `feed`
  GitHub Actions scan:      restores feed.json; LiveVenues serves Bybit/Binance from it while fresh

Only public market data is read; nothing here logs in or trades. The push uses the owner's own git
credentials (Git Credential Manager on Windows), never a token stored in the repository.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .collectors import binance, bybit
from .config import Config
from .engine import candidates, contract_ok, option_matches
from .http import Http, VenueUnavailable
from .models import Contract, OptionQuote, contract_from_dict, option_from_dict

log = logging.getLogger(__name__)

FEED_VENUES = ("bybit", "binance")
FEED_BRANCH = "feed"
CONTRACTS_URL = "https://raw.githubusercontent.com/nazarus15/hedge-scanner/data/contracts.json"
MAX_BOOKS = 400
FETCH = {
    "bybit": lambda h, coin, spec, cache: bybit.fetch(h, coin, spec["bybit"]),
    "binance": lambda h, coin, spec, cache: binance.fetch(h, coin, spec["binance"], cache),
}
ASKS = {"bybit": bybit.asks, "binance": binance.asks}


def _ser(x):
    if isinstance(x, datetime):
        return x.astimezone(UTC).isoformat()
    raise TypeError(type(x))


# ---------- written by the cloud scan ----------

def contracts_doc(contracts: list[Contract], spots: dict[str, float], now: datetime) -> dict:
    return {"ts": now.isoformat(), "spots": spots, "contracts": [
        {k: v for k, v in asdict(c).items() if k != "rules"} for c in contracts]}


def write_contracts(path: str | Path, contracts, spots, now: datetime) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(contracts_doc(contracts, spots, now), default=_ser), encoding="utf-8")


# ---------- collected on the owner's PC ----------

def load_contracts(http: Http, source: str | None = None) -> tuple[list[Contract], dict[str, float]]:
    source = source or CONTRACTS_URL
    try:
        if source.startswith(("http://", "https://")):
            d = http.get(source)
        else:
            d = json.loads(Path(source).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 - without contracts the feed still carries quotes
        log.warning("contracts: %s", e)
        return [], {}
    return [contract_from_dict(c) for c in d.get("contracts", [])], d.get("spots", {})


def collect(cfg: Config, http: Http, contracts: list[Contract], spots: dict[str, float],
            now: datetime | None = None) -> dict:
    """{'ts', 'health', 'options': [...], 'books': {key: [[price, size], ...]}}."""
    now = now or datetime.now(UTC)
    f = cfg.filters
    health: dict[str, dict] = {}
    options: list[OptionQuote] = []
    cache: dict = {}
    blocked: set[str] = set()
    for coin, spec in cfg.coins.items():
        for v in FEED_VENUES:
            if not spec.get(v) or not cfg.enabled(v) or v in blocked:
                continue
            h = health.setdefault(v, {"ok": True, "n": 0, "error": ""})
            try:
                got = FETCH[v](http, coin, spec, cache)
                h["n"] += len(got)
                h.setdefault("by_coin", {})[coin] = len(got)    # before the hedging filter (diagnostics)
                options += got
            except VenueUnavailable as e:
                blocked.add(v)
                h.update(ok=False, error=str(e))
            except Exception as e:  # noqa: BLE001
                h.update(ok=False, error=f"{type(e).__name__}: {e}"[:200])
    if contracts:   # keep the feed small: only options that could hedge some open contract
        by_coin: dict[str, list[Contract]] = {}
        for c in contracts:
            by_coin.setdefault(c.coin, []).append(c)
        options = [o for o in options if any(option_matches(c, o, f) for c in by_coin.get(o.coin, []))]
    # order books only for the options the engine would price (top-of-book edge > 0)
    want: dict[str, OptionQuote] = {}
    for c in contracts:
        spot = spots.get(c.coin)
        if contract_ok(c, spot, f, now):
            continue
        for _, o in candidates(c, [o for o in options if o.coin == c.coin], f, cfg.execution):
            want.setdefault(o.key, o)
    books = {}
    for o in list(want.values())[:MAX_BOOKS]:
        try:
            books[o.key] = [[lv.price, lv.size] for lv in ASKS[o.venue](http, o)]
        except Exception as e:  # noqa: BLE001
            log.warning("book %s: %s", o.key, e)
    return {"ts": now.isoformat(), "health": health, "options": [asdict(o) for o in options], "books": books}


def push(feed: dict, repo_url: str, branch: str = FEED_BRANCH) -> None:
    """Force-push feed.json as a single commit to `branch` (owner's git credentials)."""
    tmp = Path(tempfile.mkdtemp(prefix="arbfeed-"))
    try:
        (tmp / "feed.json").write_text(json.dumps(feed, default=_ser), encoding="utf-8")
        (tmp / "relay").mkdir()      # no Vercel build (the relay project) for this branch
        (tmp / "relay" / "vercel.json").write_text('{"git": {"deploymentEnabled": false}}\n', encoding="utf-8")
        git = ["git", "-C", str(tmp), "-c", "user.name=hedge-scanner feed",
               "-c", "user.email=feed@users.noreply.github.com"]
        subprocess.run([*git, "init", "-q", "-b", branch], check=True)
        subprocess.run([*git, "add", "feed.json", "relay"], check=True)
        subprocess.run([*git, "commit", "-qm", f"feed {feed['ts']}"], check=True)
        subprocess.run([*git, "push", "-qf", repo_url, f"HEAD:{branch}"], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- read by the cloud scan ----------

class Feed:
    def __init__(self, doc: dict, now: datetime | None = None):
        self.ts = datetime.fromisoformat(doc["ts"])
        self.age_min = ((now or datetime.now(UTC)) - self.ts).total_seconds() / 60.0
        self.health = doc.get("health", {})
        self.options = [option_from_dict(o) for o in doc.get("options", [])]
        self.books = doc.get("books", {})

    @classmethod
    def load(cls, path: str | Path, now: datetime | None = None) -> Feed | None:
        p = Path(path)
        if not p.exists():
            return None
        try:
            return cls(json.loads(p.read_text(encoding="utf-8")), now)
        except (ValueError, KeyError, TypeError) as e:
            log.warning("feed %s unreadable: %s", path, e)
            return None
