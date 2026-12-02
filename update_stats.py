#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
update_stats.py: Автономный расчет статистики пар по историческим свечам (48ч) для cron.
Поддерживает стратегии FlipCore, SR_CCI и Classic.
"""
import csv
import json
import os
import sys
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from candles import parse_candle_timestamp

BASE_DIR = Path(__file__).parent.resolve()
HISTORY_DIR = BASE_DIR / "history"
HISTORY_REAL_DIR = BASE_DIR / "history_real"
CONFIG_FILE = BASE_DIR / "config.json"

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


def load_bot_config() -> dict:
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception as e:
            print(f"⚠ Ошибка чтения config.json: {e}")
    return cfg


def analyze_csv_candles(filepath: Path, cfg: dict, window_hours: float = 48.0) -> tuple:
    strat = cfg.get("strategy_mode", "FlipCore")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    max_candles = int(window_hours * 60)

    candles = []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            header = f.readline()
            if not header:
                return 0, 0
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
                        "close": float(row["close"])
                    })
                except (ValueError, KeyError):
                    continue
    except Exception as e:
        print(f"ERR {filepath.name}: {e}")
        return 0, 0

    if len(candles) < 30:
        return 0, 0

    if len(candles) > max_candles:
        candles = candles[-max_candles:]

    # Запуск бэктеста по стратегии
    if strat == "FlipCore" and backtest_flip_core:
        return backtest_flip_core(candles, cfg)
    elif strat == "SR_CCI" and backtest_sr_cci:
        return backtest_sr_cci(candles, cfg)
    elif strat == "Classic" and backtest_classic:
        return backtest_classic(candles, cfg)

    # Резервный расчет по тренду свечей
    wins = losses = 0
    for i in range(len(candles) - 1):
        c, n = candles[i]["close"], candles[i + 1]["close"]
        if n > c:
            wins += 1
        elif n < c:
            losses += 1
    return wins, losses


def main():
    cfg = load_bot_config()
    strat = cfg.get("strategy_mode", "FlipCore")
    window_hours = float(cfg.get("history_window_hours", 48.0))
    print(f"📊 update_stats: стратегия={strat}, окно={window_hours:.0f}ч")

    stats = {}
    total_scanned = 0

    for hdir, kind in [(HISTORY_DIR, "OTC"), (HISTORY_REAL_DIR, "REAL")]:
        if not hdir.exists():
            continue
        for csv_file in sorted(hdir.glob("*.csv")):
            pair = csv_file.stem
            wins, losses = analyze_csv_candles(csv_file, cfg, window_hours=window_hours)
            total = wins + losses
            if total == 0:
                continue
            winrate = (wins / total) * 100.0
            stats[pair] = {
                "winrate": round(winrate, 2),
                "wins": wins,
                "losses": losses,
                "total": total,
            }
            total_scanned += 1
            print(f"  {pair} ({kind}): {winrate:.1f}% ({wins}/{total})")

    if not stats:
        print("⚠ update_stats: Нет данных в history/ и history_real/")
        return

    # Сохраняем в pair_stats.json
    stats_file = BASE_DIR / "pair_stats.json"
    with open(stats_file, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    # Сохраняем также в файл текущей стратегии
    strat_file_map = {
        "FlipCore": BASE_DIR / "pair_stats_flip_core.json",
        "SR_CCI": BASE_DIR / "pair_stats_sr_cci.json",
        "Classic": BASE_DIR / "pair_stats_classic.json"
    }
    strat_file = strat_file_map.get(strat, BASE_DIR / "pair_stats_flip_core.json")
    with open(strat_file, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False)

    print(f"✅ Успешно сохранено {len(stats)} пар в {stats_file.name} и {strat_file.name}")


if __name__ == "__main__":
    main()
