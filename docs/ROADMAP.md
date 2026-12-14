# Roadmap

Кожен пункт — окрема гілка і PR. Критерій готовності вказаний після «✔».

## Фаза 0 — старт (готово в цьому архіві)
- [x] Ядро розрахунків `pricing.py` + тести з контрольними числами ✔ `pytest -q` зелений
- [x] Вердикт і правила відбору `strategy.py` ✔ тест `test_verdicts`
- [x] Парсери Gamma і Kalshi на синтетичних фікстурах
- [x] SQLite-схема, Telegram-форматер, CLI `calc / eval / scan`

## Фаза 1 — робочий сканер (1–2 тижні)
- [x] 1.1 Зібрати реальні фікстури (`scripts/capture_fixtures.py`) і підігнати парсери ✔ тести на реальних JSON
- [x] 1.2 Ретраї/бекоф/ліміт 5 rps у колекторах ✔ тест з mock 429
- [x] 1.3 Kalshi: знайти серії матчів для CFP, AO, NBA Cup; заповнити `kalshi_match_series` ✔ `/add-tournament` проходить
- [x] 1.4 Колектор Polymarket US (дартс) або позначити неможливим ✔ рішення в docs — неможливо, див. `docs/POLYMARKET_US.md`
- [x] 1.5 Глибина стакану: максимальний бюджет NO з прослизанням ≤ 1¢ (CLOB `/book`) ✔ колонка `max_budget` — хелпери `max_no_budget` / `yes_ask_depth`; колонку в scan підключає координатор
- [x] 1.6 Знімки цін у `price_snapshots` кожні 15 хв для турнірів у вікні ≤ 7 днів ✔ APScheduler job — `storage.save_snapshot` + upsert турнірів/учасників/ринків, `scheduler.build_scheduler` (щоденний скан + знімки кожні 15 хв), `scheduler.tournaments_in_window` (поля `starts_at`/`ends_at` у конфігу + відкриті позиції); підключення в CLI — окремо
- [x] 1.7 Синхронізація аркуша «Сканер» у Google Sheet (gspread, service account) ✔ рядки перезаписуються, інші аркуші не змінені — `sheets.sync_scanner` / `sheets.append_positions`, захист `ALLOWED_TABS`, тест на фейковому клієнті; env `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_SHEET_ID`
- [x] 1.8 Telegram: сповіщення лише при зміні вердикту ✔ немає дублів за 24 год — `notify.should_alert` / `record_alert`, таблиця `alerts`; у повідомленні опційно макс. бюджет, EV/день, URL
- [ ] 1.9 Розгортання: VPS (Linux, systemd/cron) або Windows Task Scheduler ✔ працює 3 дні без втручання — **підготовлено**: `deploy/systemd/hedge-scanner.service`, `deploy/windows/register_task.ps1`, `docs/DEPLOY.md`; 3 дні роботи ще не перевірено

## Фаза 2 — незалежна p
- [x] 2.1 Модель сітки: хто з ким і коли, n для кожного учасника автоматично ✔ `model/bracket.py`, тести CFP-12 з bye (n=3/4), 128 → 7, 8 → 3, n падає після вибувань
- [x] 2.2 p = добуток реальних цін матчів (де вже виставлені) × модель для решти ✔ `model/estimate.py::estimate_p` (наступний матч — devig Kalshi mid_a/(mid_a+mid_b), решта — BT), джерела `matches+model` / `bt_model`
- [x] 2.3 Bradley–Terry/Elo, підігнана під ціни Kalshi; Монте-Карло сітки (numpy) ✔ p збігається з devig-Kalshi ±2 п.п. на історії — перевірено лише на одному знімку (`real_kalshi_nbacup.json`, 8 команд, порядок сітки припущено за лістингом: похибка < 1e-6) і синтетиці; точна DP = MC в межах 3σ (numpy опційно). Перевірка на історії кількох турнірів — разом із 3.1
- [x] 2.4 vᵢ від реальної ціни і спреду матчу замість константи 0.026 ✔ `pricing.match_overhead_from_quote` = (ask+fee)/mid − 1, `pricing.path_overheads` (котирування де є, інакше `match_overhead(fair)`); підключення до `strategy.evaluate` — окремо
- [x] 2.5 Ранжування за EV на день блокування коштів ✔ `model/ranking.py`: `days_locked`, `ev_per_day` (підлога 1 день), `rank_key` (EV/день спадно, None в кінці)

## Фаза 3 — бектест (без нього стратегія — гіпотеза)
- [x] 3.1 Історія цін PM (`/prices-history`) і Kalshi (candlesticks) для 10+ турнірів 2024–2026 ✔ 12 турнірів 2025–26 (CFP, NBA Cup, NCAA M/W, 8 слемів) у `data/history/*.json` (232 KB), `scripts/build_history.py`, `backtest/history.py`; Kalshi-архів до 2026-10-04 — через `/historical/*`; чого бракує — поле `missing`
- [x] 3.2 Симуляція входу за правилами, без look-ahead ✔ звіт: кількість сигналів, hit rate, середній ROI, просадка — `backtest/simulate.py` (рішення лише по зрізу даних ≤ t, тест на синтетиці), реальні ask матчів переможця, fallback з прапорцем; devig лише по двосторонніх котируваннях Kalshi, блекаут ±матч
- [x] 3.3 Чутливість до порогу 5%, v, n ✔ `python -m hedge_scanner.backtest` (сітка 5×3×4), висновки в `docs/BACKTEST.md`: переваги не виявлено, жодна комбінація не дає додатного P&L

## Фаза 4 — журнал позицій і напівавтомат (лише за окремим рішенням)
- [x] 4.1 Ручне внесення позиції через Telegram-бот, стан і нагадування про перекат — `positions.py` (стан-машина, `position_events`), `telegram_bot.py` (`handle_command`, long-poll лише для TELEGRAM_CHAT_ID), `positions.reminder_text`; підключення CLI `position`/`bot` і розсилки нагадувань — окремо
- [x] 4.2 P&L «закрити зараз» у реальному часі — `positions.pnl_close_now` = банк + B × NO bid − B, `/status ID NO_bid`; автопідстановка живого NO bid — разом із CLI
- [ ] 4.3 (опційно) кнопка «поставити наступний матч» з підтвердженням — потребує торгового ключа Kalshi і перевірки доступу з України

## Фаза 5 — візуалізація та історія коефіцієнтів
- [x] 5.1 Локальний веб-дашборд (лише читання): вкладки Сканер / Історія / Матчі / Позиції / Аналіз, експорт у статичний HTML — `dashboard/`, `python -m hedge_scanner dashboard --open`
- [x] 5.2 Історія коефіцієнтів для вибраних подій: `watch add`, збір у `run`/`snapshot`/`history collect`, результати `settle` — `history.py`, `docs/HISTORY.md`
- [x] 5.3 Аналіз пост-фактум і калібрування (фактичні v по кошиках ціни, зсув p, Brier) — `analysis.py`, `calibration.py`; застосування в скані лише за `use_calibration: true`
- [x] 5.5 Режим виконання `execution: maker|taker` у скані й бектесті (`--execution`) — `pricing.bet_cost`, `quote_overhead`
- [x] 5.6 Арбітраж переможця PM ↔ Kalshi (`💰 Арбітраж`, Telegram) — `arbitrage.py`
- [x] 5.7 Груповий формат: ⛔ з поясненням ризику втрати всього бюджету — `strategy.GROUP_FORMATS`
- [ ] 5.4 Увімкнути калібрування після ≥ 30 закритих матчів у кожному кошику на живих даних

## Фаза 6 — арбітраж предікт ↔ опціони (крипто, `src/crypto_arb`, спец: `docs/PREDICT_OPTIONS_ARB_SPEC.md`)
- [x] 6.1 Колектори: Polymarket (one-touch day/week/month/year), Kalshi (MIN/MAX MON/Y/W/D), Deribit (інверсні + USDC), OKX (інверсні BTC/ETH, лінійні SOL/HYPE `_UM`) — фікстури `tests/fixtures/arb/`, `scripts/capture_arb_fixtures.py`
- [x] 6.2 R1 зворотний хедж: NO на торкання + пут K>H / кол K<H, спільний прохід по двох стаканах (Q = N/cover), округлення до лотів, гілки A/B, H*, вікно без покриття (P торкання × втрата), σ ставки vs IV — `engine.py`, `pricing.py`
- [x] 6.3 R4 крос-майданчик PM ↔ Kalshi (той самий рівень і дедлайн), безпечний напрям YES PM + NO Kalshi; ризиковий — лише на сторінці — `cross.py`
- [x] 6.4 SQLite `data/arb.db`, Telegram з дедуплікацією 12 год, сторінка `/arb/`, запуск кожні 10 хв у `collect.yml`
- [x] 6.5 Paper-виконавець (`execution.py`): план угоди (Leg/ExitRule), відкриття на кожен алерт, моніторинг торкання/розрахунку/експірації/близькості до бар'єра. Інтерфейс `Executor` — шов для майбутнього бота
- [x] 6.6 Bybit і Binance через ПК власника: обидві біржі блокують США (GitHub Actions, усі регіональні домени — 403/451), тому `python -m crypto_arb feed --push` на ПК в Україні кожні 10 хв (Планувальник завдань, `scripts/windows/setup_feed.ps1`) бере публічні котирування і стакани кандидатів і пушить `feed.json` у гілку `feed`; хмарний скан використовує фід, поки він свіжіший за 25 хв (`feed.max_age_min`). Хмара пише `contracts.json` у гілку `data`, щоб ПК знав, які стакани брати
- [x] 6.6.2 Лімітне виконання (`execution: maker`): ліміт bid+тік без перетину ask, maker-комісії, розмір = обсяг на найкращому ask; фільтри спреду (ставка ≤ 3¢, опціон ≤ 15%, є bid); paper: нога виконується, коли ask ≤ нашого ліміту, через 24 год друга нога — маркетом. На сторінці стакани з обсягом у $ і рядком «наш ліміт»
- [x] 6.6.3 Telegram-канал (`channel.py`, `scan --channel`): зведення всіх угод, які можна відкривати, раз на годину + пост на кожну нову зв'язку (не бачену 2 год) при скані кожні 5 хв. Бот — `TELEGRAM_BOT_TOKEN`, адмін каналу; канал — `TELEGRAM_CHANNEL_ID` або знаходиться сам. Сторінки деплояться не частіше ніж раз на ~10 хв
- [x] 6.6.4 Довгі ставки: Polymarket «When will <coin> hit <level>» (квартали до грудня 2027) і Kalshi KXBTCPRICE / KXBTCHITBY; опціон може спливати раніше дедлайну на max(3 дн, 7 % строку) — ризик вікна врахований у мін. прибутку
- [x] 6.6.5 Виконання по ногах: ліміт там, де спред вузький, маркет — де широкий; з двох варіантів (ліміт/мікс vs маркет) береться той, що дає більше гарантованих $. Опціон нижче мін. лоту — перехедж мін. лотом. Крос-пари — так само. Стакан Bybit/Binance, якого немає у фіді, — з найкращого ask котирування
- [ ] 6.6.1 Після першого фіду з ПК звірити поля Bybit/Binance з документацією (колектори писались без живих відповідей) і зберегти фікстури
- [ ] 6.7 Перевірити комісії на реальному філі: Polymarket crypto fee (зараз верхня оцінка), OKX/Bybit/Binance опціони (UNVERIFIED у `fees.py`)
- [ ] 6.8 R2 (YES + продаж опціону) і R3 (календарні/драбина рівнів) — після валідації R1 на paper-історії
- [ ] 6.9 Живий виконавець (ордери через API) — лише за окремим рішенням Назара (CLAUDE.md: Фаза 4); потрібні торгові ключі, ліміти ризику, kill-switch
