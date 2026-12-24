#!/usr/bin/env bash
# Проверка подготовленной сессии. Торговый флаг здесь не предусмотрен.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${WINEPREFIX:?Задайте отдельный абсолютный путь WINEPREFIX}"
: "${DISPLAY:?Нужна постоянная графическая сессия с открытым MT5}"
: "${MT5_LOGIN:?Укажите номер проверяемого демосчёта}"
[[ "$WINEPREFIX" = /* && -d "$WINEPREFIX/drive_c" ]] || { echo "Проверьте WINEPREFIX" >&2; exit 2; }
[[ "$MT5_LOGIN" =~ ^[1-9][0-9]*$ ]] || exit 2
command -v wine >/dev/null || { echo "Wine не найден" >&2; exit 2; }
[[ -f "$WINEPREFIX/drive_c/Python312/python.exe" ]] || { echo "В префиксе нет C:\Python312\python.exe" >&2; exit 2; }
export MT5_ATTACH_ONLY=1 MT5_SERVER=MetaQuotes-Demo MT5_SYMBOL=XAUUSD
unset MT5_PASSWORD
exec wine 'C:\Python312\python.exe' -B -X utf8 demo_five.py --login "$MT5_LOGIN"
