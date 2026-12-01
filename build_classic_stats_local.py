#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_classic_stats_local.py: Автономный бэктест Classic-стратегии без зависимости от API брокера.
Self-contained local Classic strategy backtester running without BinaryOptionsToolsV2 dependencies.

[Arena.ai Agent / Рефакторинг]:
  - RU: Добавлены структурированные двуязычные комментарии к блокам.
  - EN: Added structured bilingual block comments.
[DeepSeek / Исходный код: PATCH_097c]:
  - RU: Локальная реализация индикаторов (SMA, EMA, RSI, ATR) и бэктестера Classic по CSV.
  - EN: Local implementations of indicators (SMA, EMA, RSI, ATR) and Classic backtest loop.
"""
import csv
import json
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

# =====================================================================
# [DeepSeek / Исходный код: Конфигурация и пути]
# RU: Константы по умолчанию и пути к файлам истории котировок.
# EN: Default parameters and filesystem paths for historical CSV data.
# =====================================================================
BASE_DIR = Path(__file__).parent
STATS_FILE = BASE_DIR / "pair_stats_classic_local.json"
CONFIG_FILE = BASE_DIR / "config.json"
HISTORY_DIRS = [BASE_DIR / "history", BASE_DIR / "history_real"]

DEFAULT_CFG = {
    "rsi_oversold": 25, "rsi_overbought": 75,
    "rsi_bull_min": 53, "rsi_bear_max": 47,
    "min_confirmations": 3,
    "atr_period": 14, "atr_min_percent": 0.015,
    "sr_lookback": 50, "sr_proximity_percent": 0.5,
    "history_window_minutes": 1440,
}


def load_cfg():
    """RU: Загрузка конфигурации с дефолтами. / EN: Load configuration with fallback defaults."""
    cfg = dict(DEFAULT_CFG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


# =====================================================================
# [DeepSeek / Исходный код: Вспомогательные функции свечей и индикаторов]
# RU: Извлечение цен и расчет индикаторов (SMA, EMA, RSI, ATR).
# EN: Candle field accessors and mathematical indicators (SMA, EMA, RSI, ATR).
# =====================================================================
def get_close(c): return c["close"]
def get_open(c): return c["open"]
def get_high(c): return c["high"]
def get_low(c): return c["low"]


def sma(prices, period=14):
    if len(prices) < period:
        return None
    return sum(prices[-period:]) / period


def ema(prices, period):
    if len(prices) < period:
        return None
    mult = 2 / (period + 1)
    val = prices[0]
    for p in prices[1:]:
        val = (p - val) * mult + val
    return val


def rsi(prices, period=14):
    if len(prices) < period + 1:
        return None
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [d if d > 0 else 0 for d in deltas]
    losses = [-d if d < 0 else 0 for d in deltas]
    ag = sum(gains[-period:]) / period
    al = sum(losses[-period:]) / period
    if al == 0:
        return 100.0
    return 100 - (100 / (1 + ag / al))


def atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h = get_high(candles[i])
        l = get_low(candles[i])
        pc = get_close(candles[i - 1])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period


# =====================================================================
# [DeepSeek / Исходный код: Логика стратегии Classic]
# RU: Генерация сигналов 1m, фильтрация волатильности и уровней S/R.
# EN: 1-minute signal generation, volatility threshold check, and S/R levels.
# =====================================================================
def analyze_1m(candles, cfg):
    if len(candles) < 50:
        return None
    closes = [get_close(c) for c in candles]
    price = closes[-1]
    s14 = sma(closes, 14)
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    r14 = rsi(closes, 14)
    if any(x is None for x in [s14, e20, e50, r14]):
        return None
    if r14 < cfg["rsi_oversold"] or r14 > cfg["rsi_overbought"]:
        return None
    if cfg["rsi_bear_max"] <= r14 <= cfg["rsi_bull_min"]:
        return None
    bull = bear = 0
    if r14 > cfg["rsi_bull_min"]:
        bull += 1
    elif r14 < cfg["rsi_bear_max"]:
        bear += 1
    for level in [e20, e50, s14]:
        if price > level:
            bull += 1
        else:
            bear += 1
    if e20 > e50:
        bull += 1
    else:
        bear += 1
    total = bull + bear
    mc = cfg["min_confirmations"]
    if bull >= mc and bull > bear and bull < total:
        return "CALL"
    if bear >= mc and bear > bull and bear < total:
        return "PUT"
    if bull == total and bull >= mc:
        if r14 > cfg["rsi_overbought"] or r14 < cfg["rsi_oversold"]:
            return None
        return "CALL"
    if bear == total and bear >= mc:
        if r14 > cfg["rsi_overbought"] or r14 < cfg["rsi_oversold"]:
            return None
        return "PUT"
    return None


def check_volatility(candles, price, cfg):
    atr_val = atr(candles, cfg["atr_period"])
    if atr_val is None:
        return True
    if price <= 0:
        return True
    return (atr_val / price * 100) >= cfg["atr_min_percent"]


def find_sr(candles, cfg):
    lookback = cfg["sr_lookback"]
    if lookback == 0:
        return 0.0, 0.0
    if len(candles) < lookback:
        lookback = len(candles)
    recent = candles[-lookback:]
    return min(get_low(c) for c in recent), max(get_high(c) for c in recent)


def check_sr(price, support, resistance, signal, cfg):
    if support == 0.0 and resistance == 0.0:
        return True
    if price <= 0:
        return True
    threshold = price * cfg["sr_proximity_percent"] / 100
    if signal == "CALL":
        if abs(price - resistance) <= threshold:
            return False
        if price > resistance:
            return False
    else:
        if abs(price - support) <= threshold:
            return False
        if price < support:
            return False
    return True


# =====================================================================
# [DeepSeek / Исходный код: Бэктест и чтение файлов]
# RU: Локальный цикл бэктеста и парсер CSV-файлов.
# EN: Local backtest loop and CSV candle reader.
# =====================================================================
def backtest(candles, cfg, window_size=100):
    if len(candles) < 51:
        return 0, 0, 0
    wins = losses = skipped = 0
    for i in range(50, len(candles) - 1):
        start = max(0, i - window_size + 1)
        window = candles[start:i + 1]
        if len(window) < 50:
            continue
        sig = analyze_1m(window, cfg)
        if sig is None:
            skipped += 1
            continue
        price = get_close(window[-1])
        if not check_volatility(window, price, cfg):
            skipped += 1
            continue
        sup, res = find_sr(window, cfg)
        if not check_sr(price, sup, res, sig, cfg):
            skipped += 1
            continue
        nxt = get_close(candles[i + 1])
        if (sig == "CALL" and nxt > price) or (sig == "PUT" and nxt < price):
            wins += 1
        else:
            losses += 1
    return wins, losses, skipped


def load_candles(csv_path):
    candles = []
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    candles.append({
                        "open": float(row["open"]), "high": float(row["high"]),
                        "low": float(row["low"]), "close": float(row["close"]),
                    })
                except (KeyError, ValueError):
                    continue
    except Exception as e:
        print(f"WARN {csv_path.name}: {e}")
    return candles


# =====================================================================
# [DeepSeek / Исходный код: Точка входа скрипта]
# RU: Главная функция: сбор статистики и сохранение pair_stats_classic_local.json.
# EN: Main execution: aggregate stats and save to pair_stats_classic_local.json.
# =====================================================================
def main():
    cfg = load_cfg()
    print("build_classic_stats_local.py - start (PATCH_097c)")
    print(f"   min_confirmations={cfg['min_confirmations']}, window={cfg['history_window_minutes']}")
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
            if len(candles) > cfg["history_window_minutes"]:
                candles = candles[-cfg["history_window_minutes"]:]
            if len(candles) < 100:
                print(f"   {pair}: skip (few candles: {len(candles)})")
                continue
            wins, losses, skipped = backtest(candles, cfg)
            total = wins + losses
            dt = time.time() - t_pair
            if total < 10:
                print(f"   {pair}: skip (signals={total}) [{dt:.1f}s]")
                continue
            wr = (wins / total) * 100
            stats[pair] = {"winrate": round(wr, 2), "wins": wins, "losses": losses,
                           "total": total, "skipped": skipped}
            total_signals += total
            print(f"   {pair}: {wr:.1f}% ({wins}/{total}) skip={skipped} [{dt:.1f}s]")

    elapsed = time.time() - t_start
    if not stats:
        print("ERR no data")
        sys.exit(1)
    STATS_FILE.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nOK saved {len(stats)} pairs to {STATS_FILE.name}")
    print(f"   total signals: {total_signals}")
    print(f"   elapsed: {elapsed:.1f}s")


if __name__ == "__main__":
    main()
