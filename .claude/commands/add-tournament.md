---
description: Add a tournament to config/tournaments.yaml after verifying both venues
---

Tournament: $ARGUMENTS

1. Find the Polymarket event: GET gamma-api `/public-search?q=<name>&events_status=active`; take the winner-market slug.
2. Find Kalshi series: GET `/series?category=Sports`, then `/markets?series_ticker=…&status=open` for the outright and the match series.
3. Check the rules: knockout format on the covered stretch, matches_left ≤ 7, settlement rules (withdrawal, postponement) on both venues — quote the relevant rule lines.
4. Append an entry to config/tournaments.yaml with aliases for the top-5 participants.
5. Run `python -m hedge_scanner scan` for just this tournament and show the result.
If anything is missing (no PM market, only Polymarket US, no match markets), add it with `enabled: false` and a comment why.
