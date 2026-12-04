# Встановлення на Windows

## 1. Інструменти (PowerShell)
```powershell
winget install -e --id Git.Git
winget install -e --id Python.Python.3.12
winget install -e --id GitHub.cli
```
Перезапусти PowerShell. Перевір: `git --version`, `py -3.12 --version`, `gh --version`.

Claude Code: встанови за офіційною інструкцією https://docs.claude.com/en/docs/claude-code/setup (або відкрий папку проєкту в Claude Code у десктоп-застосунку).

Якщо PowerShell не дає активувати venv:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## 2. Проєкт
```powershell
mkdir $HOME\Projects -Force; cd $HOME\Projects
Expand-Archive $HOME\Downloads\hedge-scanner.zip -DestinationPath .
cd hedge-scanner
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -q            # 19 passed
copy .env.example .env   # заповни TELEGRAM_* пізніше
```

## 3. GitHub (приватний репозиторій)
```powershell
git config --global user.name "Nazar"
git config --global user.email "<твій email з GitHub>"
gh auth login                  # браузерний вхід, пароль вводиш сам
git init -b main
git add .
git commit -m "chore: bootstrap hedge-scanner"
gh repo create hedge-scanner --private --source . --push
```
Перед першим комітом перевір `git status`: `.env` і `secrets/` не мають з'явитися у списку.

## 4. Запуск Claude Code
```powershell
cd $HOME\Projects\hedge-scanner
claude
```
Далі — стартові промпти з `docs/KICKOFF.md`.

## 5. Де крутити сканер
- **Домашній ПК:** Task Scheduler → `.venv\Scripts\python.exe -m hedge_scanner scan --notify` щодня. Мінус: ПК має бути увімкнений; Polymarket може бути заблокований провайдером.
- **VPS у ЄС (~$4–6/міс):** cron/systemd, стабільно 24/7, без блокувань провайдера. Для фази 1.6 (знімки кожні 15 хв) — рекомендовано.
