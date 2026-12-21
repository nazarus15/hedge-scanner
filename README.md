# hedge-scanner

Сканер і трекер стратегії: **NO на переможця турніру (Polymarket) + перекат прибутку по матчах фаворита (Kalshi)**.
Інструмент лише читає публічні дані, рахує і сповіщає. Ставки — вручну.

> ⚠️ Бектест на 12 турнірах 2025–2026 переваги не показав (`docs/BACKTEST.md`). Сканер — інструмент
> для перевірки гіпотези на нових даних, а не підтверджена стратегія.

```powershell
py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1; pip install -e ".[dev,sched,sheets]"
pytest -q
python -m hedge_scanner calc --budget 1000 --no 0.43 --prices 0.98 0.97 0.95 0.92 0.88 0.82 0.72
python -m hedge_scanner eval --yes 0.199 --p 0.155 --n 3
python -m hedge_scanner scan [--only CFP] [--notify] [--sheets]   # скан + сповіщення при зміні вердикту
python -m hedge_scanner snapshot [--notify]                       # знімки цін + нагадування про перекат
python -m hedge_scanner run [--sheets]                            # планувальник: скан щодня + знімки кожні 15 хв
python -m hedge_scanner position open "CFP 2026" "Georgia Bulldogs" --budget 1000
python -m hedge_scanner position no 1 --price 0.60                # NO куплено (вручну)
python -m hedge_scanner position bet 1 --round 1 --ticker KX... --price 0.75 --stake 400
python -m hedge_scanner position result 1 won|lost [--final]
python -m hedge_scanner position show 1 --no-bid 0.62             # P&L «закрити зараз»
python -m hedge_scanner bot                                       # Telegram-бот журналу
python -m hedge_scanner.backtest                                  # бектест + сітка чутливості
python -m hedge_scanner dashboard --open                          # локальний веб-дашборд (лише читання)
```

## Публічна сторінка (GitHub Pages, без власного комп'ютера)

`.github/workflows/collect.yml` щогодини (о :17 UTC) на серверах GitHub: скан, знімок цін, історія
подій зі списку `WATCH`, раз на добу — результати (`settle`). База зберігається в гілці `data`
(один коміт, перезаписується), сторінка — `dashboard --export` → GitHub Pages:
`https://<логін>.github.io/hedge-scanner/`. Налаштування — `docs/DEPLOY.md`, «Варіант C».

## Виконання, арбітраж, груповий формат

- `execution: maker` у `config/tournaments.yaml` (на верхньому рівні або в турнірі): ставки на матчі
  рахуються як лімітні ордери Kalshi за bid + maker fee 0.0175·P·(1−P) замість ask + 0.07·P·(1−P);
  v за замовчуванням 0.005 замість 0.026, поріг 🟢 — ROI_win > 10 % (замість 5 %). Заповнення до матчу **не гарантоване** — у сигналі є примітка.
  Калібровані v (виміряні taker-ціни) у режимі maker не застосовуються. Бектест: `--execution maker`.
- `💰 Арбітраж`: для кожного учасника турніру (без порогу p) скан порівнює переможця на PM і Kalshi:
  NO PM + YES Kalshi або YES PM + NO Kalshi дешевше $1 (з комісією Kalshi) на ≥ 1 %. Йде в Telegram.
  Перед входом звірити правила розрахунку обох майданчиків (walkover, зняття, 50/50).
- Груповий формат (`groups`, `round_robin`, `swiss`, …) — ⛔ з поясненням: фаворит може програти матч
  групи і все одно виграти титул, тоді перекат втрачено, а NO програє — мінус весь бюджет.

## Крипто: арбітраж предікт ↔ опціони (`python -m crypto_arb`)
Повна технічна документація: [`docs/CRYPTO_ARB.md`](docs/CRYPTO_ARB.md).
Окремий сканер стратегії «NO на "ціна торкнеться H" (Polymarket/Kalshi) + пут/кол на Deribit/OKX».
Сторінка: https://nazarus15.github.io/hedge-scanner/arb/ (оновлення кожні 10 хв, GitHub Actions).
```bash
python -m crypto_arb scan              # зібрати все, порахувати, записати data/arb.db (алерти — друк)
python -m crypto_arb scan --notify     # те саме + Telegram (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)
python -m crypto_arb export            # site/arb/index.html
python -m crypto_arb calc --n 10145 --no 0.87 --bet-fee 80 --type put --strike 65000 --level 55000 \
  --premium 900 --opt-fee 25 --sell-fee 0 --haircut 0      # A = B = $300.80
```
Пороги — `config/arb.yaml`. Paper-позиції — симуляція (нічого не купується).

**Bybit і Binance** блокують сервери GitHub (США), тому їхні котирування збирає твій комп'ютер. Один раз у
PowerShell (без адміністратора):
```powershell
irm https://raw.githubusercontent.com/nazarus15/hedge-scanner/main/scripts/windows/setup_feed.ps1 | iex
```
Скрипт ставить Git/Python (якщо нема), реєструє приховане завдання «hedge-scanner-feed» (кожні 10 хв, поки ПК
увімкнений і ти в системі) і робить перший запуск (може один раз попросити увійти в GitHub). Лише публічні дані,
жодних ключів бірж. Коли ПК вимкнений, сторінка показує «фід з ПК застарів», решта майданчиків працює далі. Деталі стратегії, нюанси правил і ризики — `docs/PREDICT_OPTIONS_ARB_SPEC.md`.

Telegram-канал: кожні 5 хв — пост про нову зв'язку, раз на годину — зведення всіх угод, які можна відкривати.
Створіть канал, додайте бота (секрет `TELEGRAM_BOT_TOKEN`) адміністратором із правом публікації; id каналу
знаходиться сам (або секрет `TELEGRAM_CHANNEL_ID`, напр. `@my_channel`).

## Дашборд

Локальна сторінка для зручного перегляду бази `data/scanner.db`. Без нових залежностей і без інтернету
(stdlib `http.server`, ванільний JS, графіки — вбудований SVG), працює на Windows і на VPS.
Лише читає: SQLite відкривається в режимі `mode=ro`, жодних записів і жодних ордерів.

```powershell
python -m hedge_scanner dashboard --open              # http://127.0.0.1:8765/ і відкрити браузер
python -m hedge_scanner dashboard --port 9000         # інший порт; --host 0.0.0.0 — лише якщо розумієте ризик
python -m hedge_scanner dashboard --export report.html   # один статичний HTML-файл із даними — переслати/відкрити без сервера
python -m hedge_scanner --db data/demo.db dashboard   # інша база
```

На VPS сервер слухає лише `127.0.0.1`; дивитися через SSH-тунель: `ssh -L 8765:127.0.0.1:8765 user@vps`,
потім http://127.0.0.1:8765/ у себе. Демо без живих даних: `python scripts/demo_db.py data/demo.db`
(реальні фікстури з вигаданими часовими мітками, однією позицією і результатом — лише щоб подивитися UI).

| Вкладка | Що показує |
|---|---|
| Сканер | Останній вердикт по кожному учаснику: n, YES PM, p і джерело, m vs потрібна, ROI, EV, EV/день, примітки; сортування, фільтри |
| Історія | YES на PM (bid, смуга bid–ask) проти p Kalshi без маржі на кожен знімок; m = YES/p проти порогу ∏(1+v), точки — зміни вердикту |
| Матчі | Матчеві ринки Kalshi турніру: останнє котирування, міні-графік, результат |
| Позиції | Журнал: стан, банк, P&L, хронологія подій і графік банку |
| Аналіз | Звіти `analysis.py` (докладніше в `docs/HISTORY.md`); поки модуля немає — «Аналіз ще недоступний» |

![Сканер](docs/img/dashboard-scanner.png)
![Історія](docs/img/dashboard-history.png)
![Матчі](docs/img/dashboard-matches.png)
![Позиції](docs/img/dashboard-positions.png)

Скриншоти — демо-база; перевірка, що всі вкладки рендеряться без помилок у консолі:
`node scripts/dashboard_screenshots.js http://127.0.0.1:8765/ docs/img` (потрібен Playwright).

| Файл | Що всередині |
|---|---|
| `CLAUDE.md` | Правила для Claude Code: обмеження, формули, контрольні числа |
| `docs/ARCHITECTURE.md` · `docs/ROADMAP.md` | Архітектура, фази і статус задач |
| `docs/BACKTEST.md` | Дані, метод і результати бектесту |
| `docs/DEPLOY.md` · `docs/SETUP_WINDOWS.md` | VPS (systemd) / Windows Task Scheduler, встановлення |
| `docs/POLYMARKET_US.md` | Чому дартс (Polymarket US) не підключено |
| `src/hedge_scanner/pricing.py` | Уся математика стратегії |
| `src/hedge_scanner/strategy.py` · `scan.py` | Фільтри, вердикт, оцінка турніру |
| `src/hedge_scanner/model/` | Сітка, Bradley–Terry, незалежна p, ранжування EV/день |
| `src/hedge_scanner/collectors/` | Polymarket Gamma + CLOB, Kalshi v2 (лише читання, ≤5 rps, бекоф) |
| `src/hedge_scanner/jobs.py` · `scheduler.py` | Скан, знімки, нагадування, планувальник |
| `src/hedge_scanner/positions.py` · `telegram_bot.py` | Журнал позицій (ручний) і бот |
| `src/hedge_scanner/dashboard/` | Локальний веб-дашборд (лише читання) і експорт у статичний HTML |
| `src/hedge_scanner/sheets.py` | Запис лише в аркуші «Сканер» і «Позиції» |
| `src/hedge_scanner/backtest/` · `data/history/` | Бектест і історичні дані |
| `config/tournaments.yaml` | Турніри, серії Kalshi, дати, сітка, ручні p |

Таблиця з розрахунками — Google Sheet, ID якої задається в `.env` (`GOOGLE_SHEET_ID`).
