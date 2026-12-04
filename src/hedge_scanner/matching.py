"""Cross-venue participant matching: aliases first, then token rules, fuzzy fallback (stdlib difflib).

Real pairs this must handle (Polymarket vs Kalshi, 2026-12):
  "Georgia Bulldogs" ~ "Georgia", "Miami Hurricanes" ~ "Miami (FL)", "Texas Longhorns" ~ "Texas",
  "Texas Tech Red Raiders" ~ "Texas Tech", "San Antonio Spurs" ~ "San Antonio",
  "Los Angeles Clippers" ~ "Los Angeles C" (Kalshi match side), "Carlos Alcaraz" ~ "Alcaraz".
and must never pair "Texas" with "Texas Tech" (or "Ohio" with "Ohio State").

Rules, in order (score in [0, 1], match if >= threshold 0.85):
  1. Equal normalized names -> 1.0.
  2. Token prefix: one name's tokens start the other's ("texas" / "texas longhorns") -> 0.90..0.98,
     more shared tokens = higher. Rejected when the first extra token is a disambiguating
     qualifier ("tech", "state", ...), so "Texas" never matches "Texas Tech".
  3. Abbreviated last token: "los angeles c" / "los angeles clippers" -> 0.88.
  4. Single-token surname: "alcaraz" / "carlos alcaraz" -> 0.90.
  5. difflib ratio of the joined names.
Parenthesised qualifiers ("Miami (FL)") are stripped from the core name; if both names carry
one and they differ, the score is 0.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from difflib import SequenceMatcher

from .models import MatchMarket

THRESHOLD = 0.85
_DROP_TOKENS = {"fc", "the", "team"}
# A longer name whose first extra token is one of these is a different school/team.
QUALIFIERS = {
    "tech", "state", "am", "southern", "northern", "eastern", "western", "central", "international",
    "christian", "atlantic", "poly", "valley", "city", "methodist", "baptist", "university", "college",
    "north", "south", "east", "west",
}
_PARENS = re.compile(r"\(([^)]*)\)")


def _tokens(name: str) -> tuple[list[str], str]:
    """Return (core tokens, parenthesised qualifier) of a name."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    qual = " ".join(_PARENS.findall(s)).strip()
    s = _PARENS.sub(" ", s).replace("a&m", "am").replace("'", "")
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t and t not in _DROP_TOKENS]
    # "Ohio St." -> "ohio state"; a leading "St." is Saint and is kept as is
    toks = [("state" if t == "st" and i > 0 else t) for i, t in enumerate(toks)]
    qual = " ".join(re.split(r"[^a-z0-9]+", qual)).strip()
    return toks, qual


def normalize(name: str) -> str:
    toks, qual = _tokens(name)
    return " ".join(toks) + (f" ({qual})" if qual else "")


def _token_rules(short: list[str], long_: list[str]) -> float | None:
    """Rules 2-4 on token lists (`short` has fewer tokens/chars); None if none applies."""
    k = len(short)
    if long_[:k] == short:  # 2. token prefix
        return 0.0 if long_[k] in QUALIFIERS else 0.90 + 0.02 * min(k, 4)
    if (k >= 2 and long_[:k - 1] == short[:-1] and long_[k - 1].startswith(short[-1])
            and (len(long_) == k or long_[k] not in QUALIFIERS)):
        return 0.88  # 3. abbreviated last token ("los angeles c")
    if k == 1 and short[0] not in QUALIFIERS and long_[-1] == short[0]:
        return 0.90  # 4. surname only ("alcaraz" vs "carlos alcaraz")
    return None


def similarity(a: str, b: str) -> float:
    """Score in [0, 1] that `a` and `b` name the same participant (no aliases)."""
    ta, qa = _tokens(a)
    tb, qb = _tokens(b)
    if not ta or not tb or (qa and qb and qa != qb):
        return 0.0
    if ta == tb:
        return 1.0
    short, long_ = (ta, tb) if (len(ta), len("".join(ta))) <= (len(tb), len("".join(tb))) else (tb, ta)
    score = _token_rules(short, long_)
    if score is not None:
        return score
    if (set(ta) ^ set(tb)) & QUALIFIERS:  # 5. fuzzy, never across a qualifier split
        return 0.0
    return SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()


def build_alias_index(aliases: dict[str, list[str]] | None) -> dict[str, str]:
    """{'Carlos Alcaraz': ['Alcaraz', 'C. Alcaraz']} -> normalized alias -> canonical."""
    idx: dict[str, str] = {}
    for canonical, alts in (aliases or {}).items():
        for a in [canonical, *(alts or [])]:
            idx[normalize(a)] = canonical
    return idx


def _score(a: str, b: str, alias_index: dict[str, str]) -> float:
    ca = alias_index.get(normalize(a), a)
    cb = alias_index.get(normalize(b), b)
    if normalize(ca) == normalize(cb):
        return 1.0
    return similarity(ca, cb)


def match_name(name: str, candidates: list[str], alias_index: dict[str, str] | None = None,
               threshold: float = THRESHOLD) -> str | None:
    """Return the candidate that refers to the same participant, or None (also None on a tie)."""
    alias_index = alias_index or {}
    scored = sorted(((_score(name, c, alias_index), c) for c in candidates), key=lambda x: -x[0])
    if not scored or scored[0][0] < threshold:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0] and scored[1][1] != scored[0][1]:
        return None  # ambiguous, e.g. "Los Angeles" vs Clippers/Lakers
    return scored[0][1]


def match_all(left: list[str], right: list[str], aliases: dict[str, list[str]] | None = None,
              threshold: float = THRESHOLD) -> dict[str, str]:
    """One-to-one mapping left name -> right name, best scores first; ambiguous ties left out."""
    idx = build_alias_index(aliases)
    pairs = sorted(((s, a, b) for a in dict.fromkeys(left) for b in dict.fromkeys(right)
                    if (s := _score(a, b, idx)) >= threshold), key=lambda x: -x[0])
    out: dict[str, str] = {}
    used: set[str] = set()
    for s, a, b in pairs:
        if a in out or b in used:
            continue
        rivals = [p for p in pairs if p[0] == s and (p[1] == a) != (p[2] == b)
                  and p[1] not in out and p[2] not in used]
        if rivals:
            continue
        out[a] = b
        used.add(b)
    return out


_FAR_FUTURE = datetime.max.replace(tzinfo=UTC)


def find_next_match(matches: list[list[MatchMarket]], participant: str,
                    aliases: dict[str, list[str]] | None = None) -> MatchMarket | None:
    """Earliest match of `participant` among grouped match markets; returns the side it is YES on."""
    sides = [m for pair in matches for m in pair]
    name = match_name(participant, list(dict.fromkeys(m.participant for m in sides)),
                      build_alias_index(aliases))
    if name is None:
        return None
    own = [m for m in sides if m.participant == name]
    return min(own, key=lambda m: m.starts_at or _FAR_FUTURE, default=None)
