# Розгортання hedge-scanner

Сканер лише **читає** публічні API і пише в SQLite / Telegram / Google Sheet. Він нічого не купує і не ставить.

Команди CLI, які запускає розклад:

| Команда | Що робить |
|---|---|
| `python -m hedge_scanner scan --notify` | повний скан, сповіщення лише при зміні вердикту |
| `python -m hedge_scanner snapshot` | знімки цін для турнірів у вікні ≤ 7 днів і відкритих позицій |
| `python -m hedge_scanner run` | планувальник (APScheduler): щоденний скан + знімки кожні 15 хв, працює постійно |
| `python -m hedge_scanner position …` | ручний журнал позицій |
| `python -m hedge_scanner bot` | Telegram-бот журналу (long-poll) |

## Секрети (`.env`, не в git)
```
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
GOOGLE_SERVICE_ACCOUNT_JSON=/opt/hedge-scanner/secrets/service-account.json
GOOGLE_SHEET_ID=...
```
Права: `chmod 600 .env secrets/*`. Сервісному акаунту Google дати доступ «Редактор» до таблиці; код пише лише в аркуші «Сканер» і «Позиції» (жорсткий захист у `sheets.py`).

## Варіант A (рекомендовано): Linux VPS у ЄС
Чому VPS у ЄС: Polymarket блокується українськими провайдерами, а публічне API читається з європейського IP без проблем; VPS працює 24/7 і не залежить від сну ноутбука. Достатньо найменшого тарифу (1 vCPU, 1 ГБ RAM) — Hetzner (Німеччина/Фінляндія), Contabo, OVH, Scaleway. Ubuntu 24.04 або Debian 12 (Python ≥ 3.12).

```bash
sudo adduser --system --group --home /opt/hedge-scanner hedge
sudo apt install -y git python3 python3-venv
sudo -u hedge git clone <url-репозиторію> /opt/hedge-scanner
cd /opt/hedge-scanner
sudo -u hedge python3 -m venv .venv
sudo -u hedge .venv/bin/pip install -e ".[sched,sheets]"
sudo -u hedge mkdir -p data secrets
# скопіювати .env і secrets/service-account.json (scp), потім:
sudo chmod 600 .env secrets/*
sudo -u hedge .venv/bin/python -m hedge_scanner scan     # ручна перевірка

sudo cp deploy/systemd/hedge-scanner.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hedge-scanner
systemctl status hedge-scanner
journalctl -u hedge-scanner -f                         # логи
```
Telegram-бот журналу — окремий сервіс: скопіювати юніт під назвою `hedge-scanner-bot.service` і замінити `run` на `bot` в `ExecStart`.

Оновлення: `cd /opt/hedge-scanner && sudo -u hedge git pull && sudo -u hedge .venv/bin/pip install -e ".[sched,sheets]" && sudo systemctl restart hedge-scanner`.

Резервна копія: `data/scanner.db` (наприклад, щоденний `sqlite3 data/scanner.db ".backup data/backup.db"`).

## Варіант B: Windows (Task Scheduler)
Підходить, якщо ПК увімкнений постійно. Polymarket з України може не відкриватися без VPN — тоді обирайте варіант A.

```powershell
cd C:\path\hedge-scanner
.venv\Scripts\Activate.ps1
pip install -e ".[sched,sheets]"
python -m hedge_scanner scan                           # ручна перевірка
powershell -ExecutionPolicy Bypass -File deploy\windows\register_task.ps1 -ScanTime 08:00
Get-ScheduledTask hedge-scanner-* | Get-ScheduledTaskInfo
```
Скрипт створює два завдання: `hedge-scanner-scan` (щодня, `scan --notify`) і `hedge-scanner-snapshot` (кожні 15 хв, `snapshot`). Завдання виконуються, коли користувач увійшов у систему. Видалити: `Unregister-ScheduledTask -TaskName hedge-scanner-scan,hedge-scanner-snapshot -Confirm:$false`.

## Варіант C: GitHub Actions + GitHub Pages (без сервера)

Збір щогодини на серверах GitHub (США, Polymarket доступний без VPN) і публічна сторінка лише
для читання. Репозиторій публічний → код, база (гілка `data`) і сторінка відкриті всім.

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Actions** → якщо просить — «I understand my workflows, go ahead and enable them».
3. **Actions → collect → Run workflow** — перший запуск вручну (далі сам щогодини о :17 UTC;
   GitHub може запускати із затримкою 5–30 хв).
4. Сторінка: `https://<логін>.github.io/hedge-scanner/` (посилання — у підсумку запуску, крок deploy).
5. (Опційно) Telegram: **Settings → Secrets and variables → Actions** → `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID` — сповіщення про 🟢/🟡 і нагадування.
6. Які події стежити — список `WATCH` у `.github/workflows/collect.yml` (назви як у
   `config/tournaments.yaml`); нові турніри — у конфіг і `WATCH`.

Обмеження: сторінка — статичний знімок (оновлюється раз на годину), журнал позицій через неї не
ведеться (бот і `position` потребують машини, що працює постійно). Якщо в репозиторії 60 днів немає
активності, GitHub вимикає розклад і шле лист — увімкнути знову однією кнопкою в Actions.
Забрати базу собі: `git fetch origin data && git show FETCH_HEAD:scanner.db > data/scanner.db`.

## Критерій готовності (ROADMAP 1.9)
Працює 3 дні без втручання: щодня є новий скан у `signals`, у `price_snapshots` з'являються знімки кожні 15 хв для турнірів у вікні, немає дублікатів сповіщень. Перевірка:
```bash
sqlite3 data/scanner.db "SELECT date(ts), count(*) FROM signals GROUP BY 1 ORDER BY 1 DESC LIMIT 5;"
sqlite3 data/scanner.db "SELECT max(ts), count(*) FROM price_snapshots;"
```
