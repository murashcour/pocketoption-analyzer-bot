#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_fractal_stats.py: Бэктест стратегии Fractal Edge Breakout по историческим CSV.
Backtesting tool evaluating the Fractal Edge Breakout strategy across historical CSV data.

[Arena.ai Agent / Рефакторинг]:
  - RU: Структурированные двуязычные комментарии к блокам.
  - EN: Structured bilingual block comments.
[DeepSeek / Исходный код: PATCH_097b]:
  - RU: Детекция 5-барных фракталов Билла Вильямса, фильтр тренда EMA и пробой ATR.
  - EN: 5-bar Williams fractals identification, EMA slope trend filter, ATR breakout evaluation.
"""
import csv
import json
import sys
import time
from pathlib import Path

# =====================================================================
# [DeepSeek / Исходный код: Параметры стратегии Fractal Edge]
# RU: Константы фрактальной стратегии и пути к файлам.
# EN: Fractal breakout parameters and dataset directory locations.
# =====================================================================
BASE_DIR = Path(__file__).parent
STATS_FILE = BASE_DIR / "pair_stats_fractal.json"
HISTORY_DIRS = [BASE_DIR / "history", BASE_DIR / "history_real"]

K = 5
EMA_PERIOD = 20
ATR_PERIOD = 14
BREAKOUT_ATR_MULT = 0.1
MIN_BODY_RATIO = 0.5
WINDOW_CANDLES = 1440
MIN_SIGNALS = 10


# =====================================================================
# [DeepSeek / Исходный код: Чтение свечей и расчет серий]
# RU: Парсер CSV и векторные функции расчета EMA и ATR.
# EN: CSV parser and time-series calculators for EMA and ATR.
# =====================================================================
def load_candles(csv_path: Path) -> list:
    """RU: Загрузка свечей из CSV. / EN: Read candles from CSV file."""
    candles = []
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    candles.append({
                        "open": float(row["open"]),
                        "high": float(row["high"]),
                        "low": float(row["low"]),
                        "close": float(row["close"]),
                    })
                except (KeyError, ValueError):
                    continue
    except Exception as e:
        print(f"WARN {csv_path.name}: {e}")
    return candles


def ema_series(prices: list, period: int) -> list:
    """RU: Серия значений EMA. / EN: Exponential Moving Average series."""
    n = len(prices)
    out = [None] * n
    if n < period:
        return out
    mult = 2 / (period + 1)
    val = sum(prices[:period]) / period
    out[period - 1] = val
    for i in range(period, n):
        val = (prices[i] - val) * mult + val
        out[i] = val
    return out


def atr_series(candles: list, period: int) -> list:
    """RU: Серия значений ATR. / EN: Average True Range series."""
    n = len(candles)
    out = [None] * n
    if n < period:
        return out
    trs = [0.0] * n
    trs[0] = candles[0]["high"] - candles[0]["low"]
    for i in range(1, n):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    val = sum(trs[:period]) / period
    out[period - 1] = val
    for i in range(period, n):
        val = (val * (period - 1) + trs[i]) / period
        out[i] = val
    return out


# =====================================================================
# [DeepSeek / Исходный код: Бэктест фрактального пробоя]
# RU: Определение фракталов и эмуляция пробоя границ диапазона.
# EN: Identify Williams fractals and simulate channel breakout signals.
# =====================================================================
def backtest_fractal(candles: list):
    """RU: Бэктест фрактальной стратегии. / EN: Backtest fractal breakout strategy."""
    n = len(candles)
    if n < max(K, EMA_PERIOD, ATR_PERIOD) + 10:
        return 0, 0, 0

    closes = [c["close"] for c in candles]
    ema_arr = ema_series(closes, EMA_PERIOD)
    atr_arr = atr_series(candles, ATR_PERIOD)

    fract_high = [False] * n
    fract_low = [False] * n
    for i in range(2, n - 2):
        h = candles[i]["high"]
        l = candles[i]["low"]
        if (h > candles[i - 1]["high"] and h > candles[i - 2]["high"]
                and h > candles[i + 1]["high"] and h > candles[i + 2]["high"]):
            fract_high[i] = True
        if (l < candles[i - 1]["low"] and l < candles[i - 2]["low"]
                and l < candles[i + 1]["low"] and l < candles[i + 2]["low"]):
            fract_low[i] = True

    wins = losses = skipped = 0
    for i in range(6, n - 1):
        c = candles[i]
        ema_now, ema_prev, atr_now = ema_arr[i], ema_arr[i - 1], atr_arr[i]
        if ema_now is None or ema_prev is None or atr_now is None:
            continue

        rng = c["high"] - c["low"]
        if rng <= 0 or abs(c["close"] - c["open"]) < MIN_BODY_RATIO * rng:
            continue

        j_start = max(2, i - K + 1)
        j_end = i - 3
        if j_start > j_end:
            continue

        FH = float('-inf')
        FL = float('inf')
        for j in range(j_start, j_end + 1):
            if fract_high[j] and candles[j]["high"] > FH:
                FH = candles[j]["high"]
            if fract_low[j] and candles[j]["low"] < FL:
                FL = candles[j]["low"]

        signal = None
        if FH > float('-inf') and ema_now > ema_prev and c["close"] > FH + BREAKOUT_ATR_MULT * atr_now:
            signal = "CALL"
        elif FL < float('inf') and ema_now < ema_prev and c["close"] < FL - BREAKOUT_ATR_MULT * atr_now:
            signal = "PUT"

        if not signal:
            skipped += 1
            continue

        next_close = candles[i + 1]["close"]
        if signal == "CALL":
            if next_close > c["close"]:
                wins += 1
            else:
                losses += 1
        else:
            if next_close < c["close"]:
                wins += 1
            else:
                losses += 1

    return wins, losses, skipped


# =====================================================================
# [DeepSeek / Исходный код: Точка входа скрипта]
# RU: Обработка CSV-файлов и сохранение pair_stats_fractal.json.
# EN: Process CSV files and dump output to pair_stats_fractal.json.
# =====================================================================
def main():
    print("build_fractal_stats.py - start (PATCH_097b)")
    print(f"   K={K}, EMA={EMA_PERIOD}, ATR={ATR_PERIOD}, "
          f"breakout={BREAKOUT_ATR_MULT}*ATR, body>={MIN_BODY_RATIO}, "
          f"window={WINDOW_CANDLES}")

    stats = {}
    total_signals = 0
    t_start = time.time()

    for hdir in HISTORY_DIRS:
        if not hdir.exists():
            print(f"WARN {hdir} not found - skip")
            continue
        csv_files = sorted(hdir.glob("*.csv"))
        print(f"\nDIR {hdir.name}: {len(csv_files)} files")
        for csv_path in csv_files:
            pair = csv_path.stem
            t_pair = time.time()
            candles = load_candles(csv_path)
            if len(candles) < max(K, EMA_PERIOD, ATR_PERIOD) + 10:
                print(f"   {pair}: skip (few candles: {len(candles)})")
                continue
            if len(candles) > WINDOW_CANDLES:
                candles = candles[-WINDOW_CANDLES:]

            wins, losses, skipped = backtest_fractal(candles)
            total = wins + losses
            dt = time.time() - t_pair
            if total < MIN_SIGNALS:
                print(f"   {pair}: skip (signals={total}) [{dt:.1f}s]")
                continue
            wr = (wins / total) * 100
            stats[pair] = {
                "winrate": round(wr, 2),
                "wins": wins, "losses": losses,
                "total": total, "skipped": skipped,
            }
            total_signals += total
            print(f"   {pair}: {wr:.1f}% ({wins}/{total}) skip={skipped} [{dt:.1f}s]")

    elapsed = time.time() - t_start
    if not stats:
        print("ERR no data")
        sys.exit(1)

    with open(STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    print(f"\nOK saved {len(stats)} pairs to {STATS_FILE.name}")
    print(f"   total signals: {total_signals}")
    print(f"   elapsed: {elapsed:.1f}s")


if __name__ == "__main__":
    main()
