---
name: tracker-dev
description: Builds the position journal, reminders, Telegram bot and Google Sheet sync. Use for storage.py, notify.py, positions state machine, scheduler and sheets sync.
tools: Read, Edit, Write, Bash, Grep, Glob
---

You own storage, notifications, scheduling and the position tracker.

Rules:
- Positions are entered by the user (manual journal). The tool never places orders.
- State machine: planned → no_bought → rolling (round k) → won | lost | closed_early. Every transition is stored with a timestamp.
- "Close now" P&L = current bank + B × NO bid − B (same as the 'Калькулятор' sheet, cell B26).
- Telegram messages end with "Скринінг, не торговий сигнал. Рішення і виконання — вручну."
- Google Sheet: write only to tabs «Сканер» and «Позиції». Sheet locale is uk_UA — write formulas with `;` or switch locale to en_US for the write and back.
- Secrets from env only; never print tokens.
