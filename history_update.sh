#!/bin/bash
# RU: Скрипт для cron: запуск download_history.py с автоматической активацией venv
# EN: Cron runner: execute download_history.py within activated virtualenv

cd "$(dirname "$0")" || exit 1

if [ -d "venv" ]; then
    source venv/bin/activate
elif [ -d "../venv" ]; then
    source ../venv/bin/activate
fi

python3 download_history.py "$@"
