---
description: Evaluate one candidate by hand, e.g. /check-candidate yes=0.199 p=0.155 n=3
---

Parse $ARGUMENTS into yes, p, n (optional v, default 0.026).
Run `python -m hedge_scanner eval --yes <yes> --p <p> --n <n> --v <v>`.
If match prices are given (prices=...), also run `python -m hedge_scanner calc --budget 1000 --no <1-yes> --prices ...`.
Report: вердикт, ROI_win, EV, переоцінка vs поріг, беззбитковий добуток кефів, і що станеться при n±1.
Point out if p looks circular (taken from the same Polymarket market).
