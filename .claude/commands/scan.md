---
description: Run the scanner on config/tournaments.yaml and summarize candidates
---

1. Run `python -m hedge_scanner scan --config config/tournaments.yaml`.
2. If a collector fails, show the endpoint and error, don't patch code silently.
3. Summarize in Ukrainian: висновок → таблиця (турнір, учасник, n, YES, p і джерело, ROI_win, EV, вердикт) → 1–3 дії.
4. Flag any 🟢 where p came from `kalshi_outright` only: needs a match-price check before acting.
5. End with: «Скринінг, не торговий сигнал».

Extra args: $ARGUMENTS
