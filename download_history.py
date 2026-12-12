#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
download_history.py: Фоновый сбор и обновление 1-минутных свечей (OTC и Real) для бэктестов.
Поддерживает вызов из cron (рекомендуется каждые 5 часов).

Особенности:
  - Скачивает историю 1m свечей для всех OTC и Real валютных пар.
  - Бережные паузы (1.0 сек) между парами для защиты IP Pocket Option.
  - Удаляет все свечи старше 48 часов, сохраняя компактный размер файлов (~2880 строк).
  - Предотвращает разрастание диска и памяти сервера.
  - После обновления свечей сразу пересчитывает статистику (бэктест) для активной стратегии (FlipCore).
"""
import asyncio
import csv
import os
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).parent.resolve()
sys.path.insert(0, str(BASE_DIR))

# RU: Автоматическое подключение venv при запуске через системный python3
for candidate in [
    BASE_DIR / "venv",
    BASE_DIR / ".venv",
    Path.home() / "venv",
    Path.home() / ".venv",
    Path("/home/ps4/Git/pocketoption-analyzer-bot/venv"),
]:
    if candidate.exists():
        for sp in candidate.glob("lib/python*/site-packages"):
            if sp.exists() and str(sp) not in sys.path:
                sys.path.insert(0, str(sp))

from candles import parse_candle_timestamp
from config_manager import CFG, load_config, load_ssid

try:
    from BinaryOptionsToolsV2 import PocketOptionAsync
except ImportError:
    PocketOptionAsync = None

try:
    from tvkit.api.chart.ohlcv import OHLCV
except ImportError:
    OHLCV = None

try:
    from pairs_manager import EXOTIC_BLACKLIST, update_pair_stats_if_needed
except ImportError:
    EXOTIC_BLACKLIST = set()
    update_pair_stats_if_needed = None

HISTORY_DIR = BASE_DIR / "history"
HISTORY_REAL_DIR = BASE_DIR / "history_real"
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_REAL_DIR.mkdir(parents=True, exist_ok=True)


def prune_all_existing_history(window_hours: float = 48.0) -> int:
    """RU: Быстрая однократная очистка всех существующих файлов от свечей старше 48 часов."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    max_candles = int(window_hours * 60)
    pruned_total = 0

    for hdir in [HISTORY_DIR, HISTORY_REAL_DIR]:
        if not hdir.exists():
            continue
        for csv_path in hdir.glob("*.csv"):
            try:
                with open(csv_path, "r", encoding="utf-8") as f:
                    header = f.readline()
                    if not header:
                        continue
                    fieldnames = [c.strip() for c in header.strip().split(",")]
                    tail = deque(f, maxlen=max_candles + 1000)

                rows_kept = []
                for line in tail:
                    parts = line.strip().split(",")
                    if len(parts) < 5:
                        continue
                    dt = parse_candle_timestamp(parts[0])
                    if dt and dt < cutoff:
                        continue
                    rows_kept.append(parts)

                if len(rows_kept) > max_candles:
                    rows_kept = rows_kept[-max_candles:]

                tmp = csv_path.with_suffix(".tmp")
                with open(tmp, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(fieldnames)
                    for r in rows_kept:
                        writer.writerow(r)
                tmp.replace(csv_path)
                pruned_total += 1
            except Exception:
                pass
    return pruned_total


def merge_and_prune_candles(
    filepath: Path,
    new_candles: list,
    window_hours: float = 48.0
) -> Tuple[int, int, int]:
    """
    RU: Объединяет новые свечи с существующими, удаляет всё старше 48 часов,
        дедуплицирует по времени и сохраняет компактный CSV.
    Returns: (added_count, total_kept, pruned_old_count)
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    max_candles = int(window_hours * 60)

    existing_rows: Dict[str, dict] = {}
    pruned_count = 0

    # 1. Читаем существующий CSV с хвоста файла (быстро для файлов любого размера)
    if filepath.exists():
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                header = f.readline()
                if header:
                    fieldnames = [c.strip() for c in header.strip().split(",")]
                    tail = deque(f, maxlen=max_candles + 1000)
                    for row in csv.DictReader(tail, fieldnames=fieldnames):
                        raw_ts = row.get("timestamp")
                        dt = parse_candle_timestamp(raw_ts)
                        if dt and dt < cutoff:
                            pruned_count += 1
                            continue
                        key = dt.isoformat() if dt else str(raw_ts)
                        try:
                            existing_rows[key] = {
                                "dt": dt or datetime.min.replace(tzinfo=timezone.utc),
                                "raw_ts": raw_ts,
                                "open": float(row["open"]),
                                "high": float(row["high"]),
                                "low": float(row["low"]),
                                "close": float(row["close"]),
                                "volume": float(row.get("volume", 0) or 0)
                            }
                        except (ValueError, KeyError):
                            continue
        except Exception as e:
            print(f"⚠ [{filepath.name}] Ошибка чтения CSV: {e}")

    added = 0

    # 2. Добавляем новые свечи
    for c in new_candles:
        if isinstance(c, dict):
            raw_ts = c.get("time", c.get("timestamp"))
            o, h, l, cl = c.get("open"), c.get("high"), c.get("low"), c.get("close")
            v = c.get("volume", 0)
        elif isinstance(c, (list, tuple)):
            raw_ts = c[0]
            o, h, l, cl = c[1], c[2], c[3], c[4]
            v = c[5] if len(c) > 5 else 0
        elif hasattr(c, "timestamp"):  # tvkit bar
            raw_ts = getattr(c, "timestamp")
            o, h, l, cl = getattr(c, "open"), getattr(c, "high"), getattr(c, "low"), getattr(c, "close")
            v = getattr(c, "volume", 0)
        else:
            continue

        dt = parse_candle_timestamp(raw_ts)
        if dt and dt < cutoff:
            pruned_count += 1
            continue

        key = dt.isoformat() if dt else str(raw_ts)
        if key not in existing_rows:
            added += 1

        try:
            existing_rows[key] = {
                "dt": dt or datetime.min.replace(tzinfo=timezone.utc),
                "raw_ts": raw_ts,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(cl),
                "volume": float(v or 0)
            }
        except (ValueError, TypeError):
            continue

    # 3. Сортируем по времени
    sorted_candles = sorted(existing_rows.values(), key=lambda x: x["dt"])

    # 4. Ограничиваем окно 48 часами (2880 свечей)
    if len(sorted_candles) > max_candles:
        excess = len(sorted_candles) - max_candles
        pruned_count += excess
        sorted_candles = sorted_candles[-max_candles:]

    # 5. Атомарная запись в CSV
    tmp_path = filepath.with_suffix(".tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for item in sorted_candles:
            writer.writerow([
                item["raw_ts"], item["open"], item["high"], item["low"], item["close"], item["volume"]
            ])
    tmp_path.replace(filepath)

    return added, len(sorted_candles), pruned_count


async def download_pair_from_pocketoption(client, pair: str, window_hours: float) -> Tuple[int, int, int]:
    """Скачивает 1m свечи с Pocket Option и сохраняет с обрезкой до 48ч."""
    try:
        # 400 свечей по 1м с запасом покрывают 5-часовой интервал между вызовами cron (300 мин)
        # ИСПОЛЬЗУЕМ НОВЫЙ МЕТОД candles() С ТАЙМАУТОМ 10 СЕК, ЧТОБЫ НЕ ВИСНУТЬ НА 30 СЕК
        candles = await asyncio.wait_for(client.candles(pair, 60, count=400), timeout=10.0)
        
        if not candles or len(candles) < 30:
            return 0, 0, 0

        target_dir = HISTORY_DIR if pair.endswith("_otc") else HISTORY_REAL_DIR
        csv_path = target_dir / f"{pair}.csv"
        added, total, pruned = merge_and_prune_candles(csv_path, candles, window_hours=window_hours)
        return added, total, pruned
    except asyncio.TimeoutError:
        print(f"⏳ {pair}: Таймаут 10 сек (API не ответило вовремя) - пропускаем")
        return 0, 0, 0
    except Exception as e:
        print(f"❌ {pair}: ошибка загрузки: {e}")
        return 0, 0, 0


async def download_real_pairs_tvkit(pairs: List[str], window_hours: float):
    """Скачивание Real-пар через TradingView (OANDA), если установлен tvkit."""
    if not OHLCV:
        return

    print("📊 [TVKIT] Скачивание Real-пар через TradingView (OANDA)...")
    for pair in pairs:
        symbol = f"OANDA:{pair}"
        try:
            async with OHLCV() as client:
                bars = await client.get_historical_ohlcv(
                    exchange_symbol=symbol,
                    interval="1",
                    bars_count=3000,
                )
                if not bars:
                    continue
                csv_path = HISTORY_REAL_DIR / f"{pair}.csv"
                added, total, pruned = merge_and_prune_candles(csv_path, bars, window_hours=window_hours)
                print(f"✅ [TVKIT] {pair}: +{added} новых, всего {total} баров (удалено {pruned} старых)")
        except Exception as e:
            print(f"⚠ [TVKIT] {pair}: {e}")
        await asyncio.sleep(1.5)


async def main_async():
    cfg = load_config()
    window_hours = float(cfg.get("history_window_hours", 48.0))
    print("=" * 65)
    print(f"  download_history.py — Сбор 1m истории ({window_hours:.0f}ч скользящее окно)")
    print(f"  Время запуска: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print("=" * 65)

    # 1. Быстрая предварительная очистка файлов от свечей >48ч
    pruned_init = prune_all_existing_history(window_hours)
    if pruned_init > 0:
        print(f"🧹 Очистка старых данных: проверено {pruned_init} файлов (оставлено ≤48ч)")

    ssid = load_ssid()
    if not ssid:
        print("❌ SSID не найден в ~/.po_ssid или config.json")
        return

    if not PocketOptionAsync:
        print("\n❌ [ОШИБКА] Библиотека 'BinaryOptionsToolsV2' не найдена.")
        print("   Скрипт запущен через системный python3 вместо виртуального окружения (venv).")
        print("   Пожалуйста, запустите скрипт через venv:")
        print("     ./venv/bin/python3 download_history.py")
        print("   или активируйте venv перед запуском:")
        print("     source venv/bin/activate && python3 download_history.py\n")
        return

    otc_pairs = []
    real_pairs = []

    try:
        async with PocketOptionAsync(ssid=ssid) as client:
            print("✅ Подключение к Pocket Option API установлено")
            assets = await client.active_assets()

            for a in assets:
                if isinstance(a, dict) and a.get("asset_type") == "currency":
                    sym = a.get("symbol", "")
                    if not sym or sym in EXOTIC_BLACKLIST:
                        continue
                    if sym.endswith("_otc"):
                        otc_pairs.append(sym)
                    else:
                        real_pairs.append(sym)

            all_pairs = otc_pairs + real_pairs
            print(f"📋 Найдено пар: {len(otc_pairs)} OTC, {len(real_pairs)} Real (всего: {len(all_pairs)})")

            total_added = 0
            total_candles = 0
            total_pruned = 0

            for i, pair in enumerate(all_pairs, 1):
                added, kept, pruned = await download_pair_from_pocketoption(client, pair, window_hours)
                total_added += added
                total_candles += kept
                total_pruned += pruned
                if added > 0 or i % 10 == 0 or i == len(all_pairs):
                    print(f"  [{i}/{len(all_pairs)}] {pair}: +{added} новых (в файле: {kept}, очищено >{window_hours:.0f}ч: {pruned})")
                await asyncio.sleep(1.0)  # Бережная пауза между парами для защиты IP

            print(f"\n✅ Загрузка завершена: +{total_added} новых свечей, {total_pruned} старых свечей удалено из файлов.")
    except Exception as e:
        print(f"⚠ Ошибка загрузки с Pocket Option: {e}")

    # Дополнительная загрузка Real через tvkit (если доступно и требуется)
    if OHLCV and len(real_pairs) > 0:
        await download_real_pairs_tvkit(real_pairs[:10], window_hours)

    # Автоматический пересчет бэктеста для активной стратегии
    print("\n📊 Запуск расчета бэктеста по обновленной 48ч истории...")
    if update_pair_stats_if_needed:
        strat = cfg.get("strategy_mode", "FlipCore")
        update_pair_stats_if_needed(strategy_mode=strat, force=True)
    else:
        # Резервный вызов build_classic_stats
        try:
            import build_classic_stats
            build_classic_stats.main()
        except Exception as e:
            print(f"⚠ Ошибка авто-бэктеста: {e}")

    print("\n🏁 Все задачи cron завершены успешно.")


def main():
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
