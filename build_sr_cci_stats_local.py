#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_sr_cci_stats_local.py: Автономный бэктест стратегии SR_CCI без зависимости от API брокера.
Self-contained local SR_CCI strategy backtester running without BinaryOptionsToolsV2 dependencies.

[Arena.ai Agent / Рефакторинг]:
  - RU: Поддержка импорта из модульного strategy_sr_cci; двуязычные комментарии к блокам.
  - EN: Supported imports from decoupled strategy_sr_cci module; bilingual block comments.
[DeepSeek / Исходный код: PATCH_097c]:
  - RU: Вызов backtest_sr_cci по историческим свечам CSV, сохранение pair_stats_sr_cci_local.json.
  - EN: Run backtest_sr_cci on CSV candle records and save results to pair_stats_sr_cci_local.json.
"""
import csv
import json
import sys
import time
from pathlib import Path

# =====================================================================
# [DeepSeek / Исходный код: Конфигурация и пути]
# RU: Константы по умолчанию и пути к файлам истории.
# EN: Default parameter dictionary and historical CSV paths.
# =====================================================================
BASE_DIR = Path(__file__).parent
STATS_FILE = BASE_DIR / "pair_stats_sr_cci_local.json"
CONFIG_FILE = BASE_DIR / "config.json"
HISTORY_DIRS = [BASE_DIR / "history", BASE_DIR / "history_real"]

DEFAULT_CFG = {
    "sr_cci_left": 4,
    "sr_cci_right": 2,
    "sr_cci_trend_filter_enabled": True,
    "sr_cci_trend_tf": 300,
    "cci_oversold": -100,
    "cci_overbought": 100,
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
# [DeepSeek / Исходный код: Загрузка свечей из CSV]
# RU: Чтение котировок OHLC из файла CSV.
# EN: Load OHLC candle data from specified CSV file.
# =====================================================================
def load_candles(csv_path: Path) -> list:
    """RU: Парсер свечей из CSV. / EN: Parse candles from CSV file."""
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


# =====================================================================
# [DeepSeek / Исходный код: Точка входа скрипта]
# RU: Запуск бэктеста по всем CSV и экспорт pair_stats_sr_cci_local.json.
# EN: Execute SR_CCI backtest across all CSVs and export JSON results.
# =====================================================================
def main():
    try:
        from strategy_sr_cci import backtest_sr_cci
    except Exception as e:
        print(f"ERR import backtest_sr_cci: {e}")
        print("     Убедитесь, что strategy_sr_cci.py в этой папке.")
        sys.exit(1)

    cfg = load_cfg()
    print("build_sr_cci_stats_local.py - start (PATCH_097c)")
    print(f"   left={cfg['sr_cci_left']}, right={cfg['sr_cci_right']}, "
          f"trend={cfg['sr_cci_trend_filter_enabled']}, window={cfg['history_window_minutes']}")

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
            try:
                wins, losses = backtest_sr_cci(candles, cfg)
            except Exception as e:
                print(f"   {pair}: ERR {type(e).__name__}: {e}")
                continue
            total = wins + losses
            dt = time.time() - t_pair
            if total < 10:
                print(f"   {pair}: skip (signals={total}) [{dt:.1f}s]")
                continue
            wr = (wins / total) * 100
            stats[pair] = {
                "winrate": round(wr, 2),
                "wins": wins,
                "losses": losses,
                "total": total,
                "skipped": 0,
            }
            total_signals += total
            print(f"   {pair}: {wr:.1f}% ({wins}/{total}) [{dt:.1f}s]")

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
