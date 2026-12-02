#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_classic_stats.py: Пакетный бэктест стратегий по историческим CSV-файлам (48ч).
Поддерживает вызов из cron и автоматически рассчитывает статистику для активной стратегии
(FlipCore, SR_CCI или Classic), сохраняя результат в соответствующие базы pair_stats.
"""
import csv
import json
import logging
import os
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
CONFIG_FILE = BASE_DIR / "config.json"
HISTORY_DIRS = [BASE_DIR / "history", BASE_DIR / "history_real"]

from candles import get_close, parse_candle_timestamp
from config_manager import load_config

try:
    from strategy_flip_core import backtest_flip_core
except ImportError:
    backtest_flip_core = None

try:
    from strategy_sr_cci import backtest_sr_cci
except ImportError:
    backtest_sr_cci = None

try:
    from strategy_classic import backtest_classic
except ImportError:
    backtest_classic = None

logging.getLogger().disabled = True


def load_candles(csv_path: Path, cutoff: datetime, max_candles: int) -> list:
    """RU: Загрузка свечей из CSV с фильтрацией по 48ч окну (быстрое чтение с хвоста)."""
    candles = []
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            header = f.readline()
            if not header:
                return []
            fieldnames = [c.strip() for c in header.strip().split(",")]
            tail = deque(f, maxlen=max_candles + 600)
            for row in csv.DictReader(tail, fieldnames=fieldnames):
                raw_ts = row.get("timestamp")
                dt = parse_candle_timestamp(raw_ts)
                if dt and dt < cutoff:
                    continue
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
    if len(candles) > max_candles:
        candles = candles[-max_candles:]
    return candles


def main():
    print("=" * 60)
    print("  build_classic_stats.py / backtest runner (48h window)")
    print("=" * 60)

    cfg = load_bot_config() if "load_bot_config" in globals() else load_config()
    strat = cfg.get("strategy_mode", "FlipCore")
    window_hours = float(cfg.get("history_window_hours", 48.0))
    window_min = int(window_hours * 60)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

    print(f"   Стратегия: {strat}")
    print(f"   Окно истории: {window_hours:.0f} часов ({window_min} 1m свечей)")

    stats = {}
    total_signals = 0
    t_start = time.time()
    done = 0

    for hdir in HISTORY_DIRS:
        if not hdir.exists():
            continue
        csv_files = sorted(hdir.glob("*.csv"))
        print(f"\n📁 Директория {hdir.name}: {len(csv_files)} файлов")
        for csv_path in csv_files:
            pair = csv_path.stem
            t_pair = time.time()
            candles = load_candles(csv_path, cutoff=cutoff, max_candles=window_min)
            if len(candles) < 30:
                continue

            # Бэктест под выбранную стратегию
            if strat == "FlipCore" and backtest_flip_core:
                wins, losses = backtest_flip_core(candles, cfg)
            elif strat == "SR_CCI" and backtest_sr_cci:
                wins, losses = backtest_sr_cci(candles, cfg)
            elif strat == "Classic" and backtest_classic:
                wins, losses = backtest_classic(candles, cfg)
            else:
                wins, losses = backtest_sr_cci(candles, cfg)

            total = wins + losses
            done += 1
            dt = time.time() - t_pair
            if total == 0:
                continue

            wr = (wins / total) * 100.0
            stats[pair] = {
                "winrate": round(wr, 2),
                "wins": wins,
                "losses": losses,
                "total": total,
            }
            total_signals += total
            print(f"   {pair:14}: WR={wr:5.1f}% ({wins:2d}/{total:2d}) [{dt:.2f}s]")

    elapsed = time.time() - t_start
    if not stats:
        print("⚠ Нет данных для сохранения статистики")
        return

    # Сохраняем в pair_stats_classic.json (совместимость с cron)
    stats_file_classic = BASE_DIR / "pair_stats_classic.json"
    with open(stats_file_classic, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    # Сохраняем также в файл активной стратегии
    strat_file_map = {
        "FlipCore": BASE_DIR / "pair_stats_flip_core.json",
        "SR_CCI": BASE_DIR / "pair_stats_sr_cci.json",
        "Classic": BASE_DIR / "pair_stats_classic.json"
    }
    strat_file = strat_file_map.get(strat, BASE_DIR / "pair_stats_flip_core.json")
    with open(strat_file, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    # И в общий pair_stats.json
    gen_file = BASE_DIR / "pair_stats.json"
    with open(gen_file, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    print(f"\n✅ Успешно сохранено {len(stats)} пар в:")
    print(f"   - {strat_file.name} (активная стратегия {strat})")
    print(f"   - {stats_file_classic.name}")
    print(f"   - {gen_file.name}")
    print(f"   Всего сигналов: {total_signals} | Время: {elapsed:.1f}с")


if __name__ == "__main__":
    main()
