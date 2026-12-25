# crypto_arb — технічна документація

Сканер арбітражу «предікт-ринок one-touch ↔ опціони/ф'ючерси». Сайт: https://nazarus15.github.io/hedge-scanner/arb/
(`index.html` угоди · `trade.html` мої угоди · `sim.html` симуляція). **Лише читання: жодних ордерів, ключів бірж, логінів.**
Усі позиції — паперові (трекінг). Формули й правила майданчиків: `docs/PREDICT_OPTIONS_ARB_SPEC.md`.

## 1. Інфраструктура (без власного сервера)

| Що | Де |
|---|---|
| Скан | GitHub Actions `.github/workflows/collect.yml`, ланцюжок: кожен запуск ставить наступний через `workflow_dispatch` (~5 хв); cron `*/5` — лише резерв |
| База | SQLite `data/arb.db`, зберігається в гілці `data` (1 коміт, force-push після кожного скану) |
| Сайт | статичний HTML → GitHub Pages (деплой після кожного скану: `DEPLOY_EVERY_S = 0`, крок `gate`) |
| Дії власника з сайту | `actions.json` у гілці `owner` (сторінка пише через GitHub API токеном, що живе лише в браузері) |
| Bybit/Binance | блокують US-IP раннерів → **ретранслятор у ЄС** (`relay/`, Vercel fra1, безкоштовно; секрети `RELAY_URL`, `RELAY_TOKEN`; лише GET публічних market-data двох хостів). Запасний шлях — ПК (`feed --push` → гілка `feed`, старше 25 хв або датований майбутнім — годинник ПК поспішає — ігнорується) |
| Telegram | секрети `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_CHANNEL_ID` (GitHub Secrets) |
| HTTP | ≤ 5 запитів/с на хост (`http.Http`, `min_interval = 0.2`), бекоф на 429/5xx; Kalshi `/markets` — усі сторінки за `cursor` |

**Кроки `collect.yml`:** restore (+ кількість позицій до скану) (`data` → `data/`; мережева помилка = `exit 1`, а не нова порожня БД — урок втрати 18.12;
разове злиття старої історії `dbmerge`, мітка `meta.merged_from`) → fetch `owner:actions.json` → `crypto_arb scan` →
hourly-колектор турнірів (`hedge_scanner`) → save (лише якщо restore успішний і позицій не поменшало; раз на добу копія в гілку `backup-<день тижня>`) → build pages → job `deploy` →
job `post` (шле `outbox.json` у канал *після* деплою, щоб посилання вже працювали) → job `next` (ставить наступний запуск;
вимикач — змінна `CHAIN_OFF=true`).

## 2. Один скан (`cli.cmd_scan`, порядок важливий)

1. `Feed.load` — котирування Bybit/Binance з ПК (якщо свіжі).
2. `manage.apply` — нові дії з `actions.json` (увійти/змінити суму/ціни/закрити частину/все/нотатка; ідемпотентно за id → таблиця `applied`).
3. `engine.scan(cfg, LiveVenues)` → `ScanResult`: contracts, options, spots, opportunities (reverse hedge), cross, ladder, digital (R2), mirror, futures, rejected (near-miss), health.
4. `storage.save_run`; `contracts.json` для ПК-фіду.
5. `alerts.dispatch` — приватні алерти (APR ≥ 15 %, прибуток ≥ $10, повтор не частіше 12 год); `paper.auto_open` → позиції `source=auto`.
6. `channel.openable` → `storage.cache_deals` (план угоди живе 48 год, щоб «Я зайшов» працювало після зникнення угоди); `save_rules` (текст правил ринку).
7. `sim.open_all` (угоди з вікном ≤ 7 дн), mirror, `open_risky` (futures) → `source=sim`.
8. `bot.poll` — команди власника в приваті.
9. `void_invalid` → `PaperExecutor.monitor` (див. §5) → `verify.run` (див. §6) → `bot.notify` (події позицій + звіт 09:00/21:00 Київ) → `channel.run` (нові угоди + дайджест раз на годину) → `storage.prune`.

Кожен крок після 3 загорнутий у try: збій бота/каналу/перевірки не губить скан.

## 3. Стратегії

Позначення: N — виплата ставки ($1/контракт), Q — кількість опціону (монет), H — бар'єр, K — страйк, cover = |K−H|.

| strategy | Ноги | Гілки P&L | Статус |
|---|---|---|---|
| `reverse_hedge` (R1, `engine`+`pricing`) | NO на «торкнеться H» + пут (H<S, K>H) / кол (H>S, K<H) | A не торкнулось = N − NO − fee − опціон − fee; B торкнулось = Q·cover·(1−haircut) − sell fee − витрати. Q = N/cover | арбітраж, гарантований мінімум = min(A,B) |
| `cross_venue` (R4, `cross.py`) | YES Polymarket + NO Kalshi того ж рівня/дати | ≥ $1 у кожному випадку; лише безпечний напрям (свічка Binance vs CF RTI) і YES закривається не раніше за NO (`models.safe_cross`) | арбітраж |
| `ladder` (`ladder.py`) | YES легшого рівня + NO важчого на одному майданчику | ≥ $1 (обидва платять $2, якщо торкнувся лише легший) | арбітраж |
| `digital_spread` (R2, `r2.py`) | Kalshi «вище X в момент T» + вертикальний спред з тією ж експірацією | статичний, без шляху ціни | арбітраж |
| `mirror_hedge` (`mirror.py`) | YES + **проданий** опціон за бар'єром | модельний (викуп за BS при S=H, IV×1.25) | ризик, лише sim |
| `futures_hedge` (`futhedge.py`) | YES + перп OKX у бік бар'єра | Q=(N−YES−fee)/\|S−H\|; без руху ціни — втрата ставки; закриття при RR 1.0 або торканні; funding щоскану | НЕ арбітраж, лише sim; відкривається при bet-vol ≤ 0.85·IV |

«Хто перший» (Polymarket «hit X or Y first») = синтетичний NO: 2 шейри протилежного боку (`Contract.mult=2`, `market_id=cid#side`).

**Виконання (`execution: maker`, `hedge_first: true`):** опціон купується маркетом одразу, ставка — лімітка на тік вище
bid (`engine.limit_price`), де книга двостороння і вузька (≤ 3¢), розмір ≤ 50 % 24-год обсягу; інакше маркет (`pick_execution`).
Поки виконаний лише опціон, ризику немає (торкання оплачує опціон; `_sell_option`). Ставка не виконалась за 24 год → маркет,
якщо план ще в плюсі, інакше опціон продається назад (статус `unfilled`). Те саме для двох прогнозних ніг (cross/ladder):
друга нога за маркетом, лише якщо план лишається в плюсі; інакше виконана нога продається за bid, якщо це менший мінус
(`_sell_back`; #8, #12, #157, #173, #183 до 21.12: план +$10..+$18 → −$11..−$43). Paper-fill лімітки: ринок пропонує за її ціною.
(До 21.12 обидві ноги були лімітками: 18 з 30 «торкнулось» мали голу ставку, −$4,717.)

**Фільтри (`config/arb.yaml → filters`):** прибуток ≥ $5, APR ≥ 10 %, капітал $50–100k, опціон живе ≥ 6 год і **покриває все вікно ставки** (`full_cover_only: true` з 25.12: експірація не раніше дедлайну; #188/#189 −$499 — дотик після експірації коротшого опціону; з `false` — розрив до 7 % часу, що лишився, покриття ≥ 93 %; до 21.12 дозволялось 3 дні → #38–#50, −$2,328), спред опціону ≤ 35 %, спот ≥ 0.5 % від бар'єра,
до закриття ≥ 6 год. `engine.option_sane` відкидає перехрещені книги й ask нижче внутрішньої вартості; `export.suspicious`
позначає > 25 % за < 30 дн; `audit.invalid` анулює позиції на неможливих котируваннях.

## 4. Джерела даних (`collectors/`, вся мережа лише тут; `http.py`: ретраї, бекоф 429/5xx, ліміт на хост)

| Модуль | Що | Розрахунок ставки |
|---|---|---|
| `polymarket.py` | Gamma search/events, CLOB book, `status` (з `closed=true` fallback — без нього закриті ринки «не знаходились» до 4e19cf7) | Binance 1m свічка High≥H / Low≤H у вікні (ET) |
| `kalshi.py` | серії KX…MINMON/MAXMON/MINY/MAXY/W/D/PRICE/HITBY, orderbook, status, R2-digitals | CF Benchmarks RTI, trimmed mean 1 хв |
| `deribit.py` | інверсні BTC/ETH, лінійні *_USDC; delivery price | 08:00 UTC |
| `okx.py` | опціони, спот USDT (проксі Binance), перп + funding | 08:00 UTC |
| `bybit.py`, `binance.py` | лише через ПК-фід (UNVERIFIED поля) | 08:00 UTC |
| `settle.py` | свічки OKX (шлях ціни), ціна поставки Deribit/OKX — для `verify` | — |

`venues.LiveVenues` — єдиний адаптер: хто що віддає, кеш книг на скан, `health` (майданчик лежить ≥ 30 хв → пост у канал).
Комісії — `fees.py` (Kalshi `ceil(0.07·C·P·(1−P))`, Polymarket 1 % на крипто-ринках, maker Kalshi 0.0175; UNVERIFIED-константи
перевірити на першій реальній угоді).

## 5. Трекінг позицій (`execution.PaperExecutor.monitor`, кожен скан)

`paper_positions.source`: `auto` (алерт), `sim` (симуляція), `manual` (власник натиснув «Зайти» на сайті).
Статуси: `pending` → `open` → `touched` | `not_touched` | `closed` | `early` | `closed_manual` | `cancelled` | `invalid` |
`unfilled` (угода не склалась: виконану ногу продано назад).

Власні позиції сканера (`auto`, `sim`) відкриваються лише ≥ 2 % від бар'єра і не більше 2 на одну монету/напрям/рівень/дату.

Для кожної відкритої позиції:
- ринок є в поточному скані → ціни беруться звідти (0 додаткових запитів): MTM, мітка в `marks` (manual/sim), події
  `near` (спот < 2 % від H), `uncovered` (опціон сплив, поки вікно ставки ще триває);
- опціон сплив раніше розрахунку ставки → `opt_settled` = внутрішня вартість за спотом першого скану після експірації
  (`_settle_option`, і коли ринку вже немає в скані); такий опціон «розраховується» без комісії продажу;
- ринку немає в скані → `venues.status` за розкладом (`_status_due`): до дедлайну й першу годину після — щоскану,
  до 6 год — раз на 15 хв, далі щогодини; не розраховано через 24 год → одне повідомлення власнику «⏰ дедлайн минув»;
- `touched`: `yes_won=True` або YES bid ≥ 0.98 → опціон «продано» за bid (без bid — внутрішня вартість при споті / бар'єрі);
- `not_touched`: ринок закритий і `yes_won=False` → NO = $1, живий опціон продається за bid мінус комісія;
- sim `early`: продаж обох ніг зараз (мінус комісії і 1 % прослизання) > гарантованого плану, два скани поспіль.

Сторінка симуляції і звіт показують результати окремо «до / після виправлень 21.12» (`sim.RULES_SINCE`).

## 6. Перевірка розрахунку (`verify.py`)

Для закритих позицій (≤ 10 за скан, повтор не частіше 30 хв, до `final`, не старше 30 дн): офіційний результат
майданчика + шлях ціни OKX (чи торкнулось, коли, наскільки) + ціна поставки опціону. Paper-позиції отримують
перевірений P&L. Перевірка завжди рахує від P&L самого скринера (`pnl_engine` першої перевірки), тож повтор дає
той самий результат; `VERSION` (зараз 2) — перевірки старішої версії повторюються один раз. Дотик, зафіксований
після експірації опціону, рахує виплату опціону на експірації (#188, #189). `audit.py` будує статистику, перевірки входу/виходу та «історію» угоди для сторінки позиції.

## 7. База `data/arb.db` (`storage.py`)

| Таблиця | Зміст |
|---|---|
| `runs` | скан: ts, stats, health, spots |
| `opportunities` | (run_id, key): strategy, coin, apr, min_profit, capital, passed, data(JSON) |
| `paper_positions` | id, key, source, status, plan(JSON: ноги, ліміти, гілки), opened/closed, pnl, mtm, events(JSON), verify, cid, chat_id |
| `marks` | pid, ts, mtm, spot, bet, opt — графіки й аудит |
| `deals` | кеш планів угод 48 год (anchor → plan) |
| `alerts`, `channel_seen` | дедуплікація приватних алертів і постів каналу |
| `applied` | застосовані дії сайту |
| `rules` | текст правил ринку (раз, не в кожному run) |
| `meta` | channel_id, owner_chat, tg_offset, last_digest, report_slot, down:*, merged_from… |

`prune` тримає БД малою (скан кожні 5 хв = 288 runs/добу). Міграції колонок — `storage.MIGRATIONS`.

## 8. Сайт (`export.py`, `trade.py`, `sim.py`, `nav.py`; без фреймворків)

- `index.html` — угоди зараз (по стратегіях), умови (`rules.check`), сценарії (`scenarios.of`), стакани, near-miss, тренд.
- `trade.html` + `trade.json` + `checks.json` — вікно входу (будь-яка частка сигналу) і управління позиціями; сторінка
  перечитує `trade.json`, дії пише в гілку `owner`. Позиція: статистика (`tracking.stats`), графік з `marks`, аудит.
- `sim.html` — симуляція: KPI, крива капіталу (`equity`, 15 % банку на угоду), по стратегіях і монетах.
- Посилання з даних майданчиків проходять `models.safe_url` (лише http/https; `javascript:` не потрапить у href —
  на `trade.html` у localStorage лежить GitHub-токен).
- `nav.py` — спільна навігація; мобільна версія: клас `mob`/`desk` (localStorage `view` або ширина ≤ 760), таблиці → картки.

## 9. Telegram

- Канал (`channel.py`): пост на кожну нову угоду (не бачена 2 год), дайджест раз на годину, «зникли», збої джерел.
  Пости йдуть через `outbox.json` → job `post`. APR > 50 % — з «❗».
- Приват (`bot.py`): події власних позицій з кнопкою на сайт, звіт 09:00 і 21:00 Київ (`report_slot`):
  мої / симуляція / автотрекінг — відкриті (зараз vs план), закриті (результат, виграші), закриття за 12 год. Команда `/my`.
- Усі повідомлення діляться на частини ≤ 4,000 символів (`channel.split_message`; Telegram відхиляє > 4,096 цілком);
  звіт позначається відправленим лише після відправки (до 3 спроб).
- Мережева помилка Telegram не зупиняє скан; у лог іде лише тип помилки (текст httpx може містити URL з токеном бота).

## 10. Конфіг і запуск

`config/arb.yaml`: `coins` (тікери PM/Kalshi/опціонів по монетах), `execution`, `venues`, `feed`, `filters`, `cross_venue`,
`channel`, `alerts`, `paper`, `sim`, `mirror`, `futures_hedge`. Дефолти — `config.py` (частковий конфіг працює).

```bash
pip install -e ".[dev]"
python -m crypto_arb scan [--notify] [--channel] [--outbox f] [--actions f] [--db f]
python -m crypto_arb export --db data/arb.db --out site/arb/index.html
python -m crypto_arb calc --n 10145 --no 0.87 --type put --strike 65000 --level 60000 --premium 900  # контроль формули A/B
python -m crypto_arb feed --push            # ПК власника (Bybit/Binance)
python -m crypto_arb.dbmerge OLD_DIR DATA_DIR   # повернути історію зі старої БД
pytest -q && ruff check src tests           # обов'язково перед комітом (рядок ≤ 110)
```

Свіжа БД: `git fetch origin data && git show FETCH_HEAD:arb.db > arb.db`. Фікстури колекторів: `scripts/capture_arb_fixtures.py`.

## 11. Відомі обмеження

- Bybit/Binance: через ретранслятор (налаштування — `relay/README.md`); без нього — лише поки працює ПК.
- Розрахунок Polymarket (Binance) перевіряється через OKX-свічки — близький, але не той самий ринок.
- Paper-fill лімітки оптимістичний (не враховує чергу в стакані).
