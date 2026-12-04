# Історія коефіцієнтів і аналіз пост-фактум — контракт даних

Мета: для **вибраних подій** (watchlist) зберігати повну історію цін на обох майданчиках і результати,
після завершення події рахувати, наскільки точними були p і vᵢ, і з цього оновлювати параметри
(`calibration`), які сканер може використовувати для майбутніх подій.

## Таблиці SQLite (`storage.SCHEMA`)
| таблиця | що | хто пише |
|---|---|---|
| `watchlist(tournament, added_at, active, note)` | вибрані події (назва як у config) | CLI `watch add/remove` |
| `markets` (+ `tournament_id, event_id, side, opponent, title, starts_at, closes_at`) | кожен ринок: аутрайт PM/Kalshi, матч Kalshi | history job |
| `price_snapshots(market_pk, ts, bid, ask, last, liquidity)` | котирування YES, ймовірності 0–1, ts — UTC ISO | snapshot / history job |
| `market_results(market_pk, result yes/no/void, settled_at, source)` | розрахунок ринку | settlement job |
| `signals` | вердикт кожного скану | scan |
| `calibration(key, value, n, updated_at, details)` | вивчені параметри | `analyze --update` |

Правила: ціни — ймовірність YES у (0,1); час — UTC ISO-8601; `markets.side` — сторона YES
(назва як на майданчику), `participant_id` — канонічний учасник (PM↔Kalshi зіставлені `match_all`).

## Ключі `calibration`
- `v:<lo>-<hi>` — фактичні витрати на матч v = (ask + fee(ask)) / p_fair − 1 у кошику ціни фаворита
  (p_fair — devig двох сторін матчу за ≥1 год до старту), лише з власних знімків (у бектесті є
  тільки одна сторона матчу, devig неможливий). Замінює `match_overhead` лише для матчу з відомою
  модельною ціною ≥ 0.5; для андердога (витрати значно вищі) і невідомої ціни лишається модель/DEFAULT_V.
- `pbias:<source>:<lo>-<hi>` — зсув (результат − p): спершу середнє по днях кожного учасника, потім
  по учасниках. Похибка рахується кластерно по турнірах (у турнірі рівно один переможець, учасники
  залежні). `value` ≠ 0 лише якщо n ≥ 30 учасників, ≥ 10 турнірів і |зсув| ≥ 2 похибки; інакше 0
  (не застосовується). `details` містить raw_bias, se, tournaments. `--update` спершу видаляє старі ключі.
- `brier:<source>` — Brier score джерела p (інформаційно).

## Звіти `analysis.py` (JSON-сумісні dict; їх рендерить дашборд)
`tournament_report(con, tournament) -> dict`:
```json
{"tournament": "CFP 2026", "status": "finished|running", "winner": "Indiana",
 "participants": [{"name": "...", "won": true,
   "series": {"ts": ["..."], "pm_yes": [0.4], "kalshi_p": [0.41], "m": [0.98]},
   "signals": [{"ts": "...", "verdict": "🟢 Кандидат", "roi_pred": 0.08}],
   "realized_roi_if_entered": [{"ts": "...", "roi": -0.05}]}],
 "matches": [{"event_id": "...", "side": "...", "opponent": "...", "starts_at": "...",
   "ask_pre": 0.66, "p_fair_pre": 0.63, "v": 0.034, "won": true}],
 "summary": {"signals": 3, "hit": 1, "mean_v": 0.031, "pm_minus_kalshi_mean": 0.012}}
```
`calibration_report(con) -> dict`: `{"buckets": [{"source", "lo", "hi", "n", "mean_p", "freq"}],
"v_buckets": [{"lo", "hi", "n", "mean_v"}], "brier": {"kalshi_outright": 0.11}, "params": {key: value}}`.

`export_backtest(con, tournament) -> dict` — той самий формат, що `data/history/*.json`
(див. `backtest/history.py`), щоб `python -m hedge_scanner.backtest` працював і на власних даних.

## Як користуватись
1. **Вибрати подію**: `python -m hedge_scanner watch add "CFP 2026"` (назва як у `config/tournaments.yaml`;
   `watch list`, `watch remove …` — зупинити збір, історія лишається).
2. **Збір**: `python -m hedge_scanner run` (або `snapshot` з планувальника) кожні 15 хв зберігає для
   вибраних подій аутрайти PM і Kalshi та **всі** матчі учасників на Kalshi — незалежно від 7-денного вікна.
   Разовий збір зараз: `python -m hedge_scanner history collect [--only CFP]`.
3. **Після події**: `python -m hedge_scanner settle` — підтягує результати ринків (Kalshi, зокрема
   архів `/historical`, і Polymarket). Можна запускати повторно: розраховані ринки не перепитуються.
4. **Розбір**: `python -m hedge_scanner analyze "CFP 2026"` (або `--json` для дашборду): p і m у
   часі, сигнали, реальні vᵢ матчів (котирування ≥1 год до старту), ROI, якби увійшли в кожен момент.
5. **Калібрування**: `python -m hedge_scanner analyze --calibration` — показати; `--update` — записати
   `v:`/`pbias:`/`brier:` у таблицю `calibration`. Додатково враховуються датасети бектесту
   `data/history/*.json` (`--no-backtest` — лише власна історія; датасет із тим самим pm_slug, що й
   турнір у базі, не рахується двічі). Для p `n` = кількість різних учасників; поправка p — лише
   статистично значуща (див. «Ключі `calibration`»). Сигнали, де p вже скалібровано, у нове
   калібрування не потрапляють (інакше поправка «гойдалася б»).
6. **Використати**: у конфігу `use_calibration: true` (на верхньому рівні або в окремому турнірі).
   Тоді матчі без реального котирування Kalshi з відомою модельною ціною ≥ 0.5 беруть v з кошика
   (n ≥ 10, змінити: `calibration_min_n_v`), у примітках сигналу — «калібровано: v з N матчів». Без опції сканер не змінюється.
7. **Бектест на власних даних**: `python -m hedge_scanner history export "CFP 2026"` →
   `data/history/own-cfp-2026.json`; `python -m hedge_scanner.backtest`. Такі файли позначені
   `"source": "own_snapshots"` і не враховуються в калібруванні вдруге.

Обмеження:
- Фінал, який Kalshi дає лише через аутрайт-ринок, не потрапляє в `matches`. Якщо титул розраховано
  більш ніж через 36 год після останнього збереженого матчу переможця, реальний ROI переможця не
  рахується зовсім (а не рахується без фіналу).
- Матч зараховується до турніру, лише якщо обидві сторони з поля турніру і старт у вікні
  `starts_at … ends_at+2д`. Учасник з `aliases` зіставляється лише через них (Miami (OH) ≠ Miami (FL)).
  Для NBA Cup ігри регулярного сезону між двома командами поля у вікні все ще можуть потрапити —
  задайте вузьке `starts_at`/`ends_at`.
- `starts_at` матчу Kalshi — це `occurrence_datetime` (або очікуваний час завершення, якщо його
  немає); перевірте на реальному матчі, чи це справді старт, інакше «≥1 год до старту» може взяти
  котирування під час гри.
- Власні дані з'являються лише з моменту `watch add`.
