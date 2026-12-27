#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
download_history.py: Фоновый сбор и инкрементальное обновление 1-минутных свечей (OTC и Real).
Поддерживает:
  1. Вызов изнутри analyzer_bot.py (фоновый таск _history_updater_loop каждые 10-15 мин с переиспользованием client).
  2. Запуск из CLI (python3 download_history.py [--test | --pairs-from-state | --all | --count N]).
  3. Вызов из внешних скриптов/cron (без необходимости пересоздания соединений).

Особенности:
  - Инкрементальная загрузка 30-50 свечей вместо тяжелых 400 свечей.
  - Таймаут 20 секунд и 2 попытки на пару с бережной паузой 1.5-2.0 сек между парами.
  - Защита от rate limit: при 3 ошибках подряд — пауза 10 мин без блокировки торговли.
  - Никогда не стирает существующие CSV перед загрузкой! Pruning выполняется строго после успешного merge.
  - Пересчет бэктеста pair_stats сразу после обновления свечей.
"""
import argparse
import asyncio
import csv
import json
import os
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
from config_manager import CFG, load_config, load_ssid, logger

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

try:
    from market_data import fetch_candles, _rate_limit_wait
except ImportError:
    fetch_candles = None
    _rate_limit_wait = None

HISTORY_DIR = BASE_DIR / "history"
HISTORY_REAL_DIR = BASE_DIR / "history_real"
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
HISTORY_REAL_DIR.mkdir(parents=True, exist_ok=True)


def prune_all_existing_history(window_hours: float = 48.0) -> int:
    """
    RU: Ручная очистка всех существующих файлов от свечей старше 48 часов.
        Вызывается только явно по флагу --prune-all, НЕ вызывается автоматически при старте!
    """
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
        дедуплицирует по времени и атомарно сохраняет компактный CSV.
    Returns: (added_count, total_kept, pruned_old_count)
    """
    if not new_candles:
        return 0, 0, 0

    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    max_candles = int(window_hours * 60)

    existing_rows: Dict[str, dict] = {}
    pruned_count = 0

    # 1. Читаем существующий CSV с хвоста файла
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
            logger.debug(f"[{filepath.name}] Ошибка чтения CSV: {e}")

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

    if not existing_rows:
        return 0, 0, 0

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


async def fetch_pair_candles_incremental(
    client,
    pair: str,
    period: int = 60,
    count: int = 50,
    timeout: float = 20.0,
) -> list:
    """
    RU: Инкрементальное получение свечей по паре:
        - 2 попытки с паузой 2 сек между ними.
        - Таймаут 20 секунд.
        - Попытка через client.candles_many([pair], period, count=count).
        - Fallback на market_data.fetch_candles / get_candles_live / get_candles.
        - Возвращает список свечей или [] (без исключений).
    """
    if _rate_limit_wait is not None:
        await _rate_limit_wait()

    for attempt in range(1, 3):
        # 1. client.candles_many (возвращает dict: {pair: [...]})
        if hasattr(client, "candles_many"):
            try:
                feed = await asyncio.wait_for(
                    client.candles_many([pair], period, count=count),
                    timeout=timeout
                )
                if isinstance(feed, dict):
                    candles = feed.get(pair, [])
                    if isinstance(candles, (list, tuple)) and len(candles) > 0:
                        return list(candles)
                elif isinstance(feed, (list, tuple)) and len(feed) > 0:
                    return list(feed)
            except asyncio.TimeoutError:
                logger.debug(f"[{pair}] candles_many timeout={timeout}s (попытка {attempt}/2)")
            except Exception as e:
                logger.debug(f"[{pair}] candles_many error: {e} (попытка {attempt}/2)")

        # 2. Fallback через market_data.fetch_candles (с кэшированием и троттлингом)
        if fetch_candles is not None:
            try:
                candles = await asyncio.wait_for(
                    fetch_candles(client, pair, period=period, count=count, force_refresh=True),
                    timeout=timeout
                )
                if candles and len(candles) > 0:
                    return list(candles)
            except asyncio.TimeoutError:
                logger.debug(f"[{pair}] fetch_candles timeout={timeout}s (попытка {attempt}/2)")
            except Exception as e:
                logger.debug(f"[{pair}] fetch_candles error: {e} (попытка {attempt}/2)")

        # 3. Fallback: get_candles_live
        if hasattr(client, "get_candles_live"):
            try:
                async def _live():
                    async for closed, forming in client.get_candles_live(pair, period, count):
                        if closed:
                            return closed
                    return []
                candles = await asyncio.wait_for(_live(), timeout=timeout)
                if candles and len(candles) > 0:
                    return list(candles)
            except Exception as e:
                logger.debug(f"[{pair}] get_candles_live error: {e}")

        # 4. Fallback: get_candles
        if hasattr(client, "get_candles"):
            try:
                candles = await asyncio.wait_for(
                    client.get_candles(pair, period, count),
                    timeout=timeout
                )
                if candles and len(candles) > 0:
                    return list(candles)
            except Exception as e:
                logger.debug(f"[{pair}] get_candles error: {e}")

        if attempt < 2:
            await asyncio.sleep(2.0)

    return []


async def _execute_history_update(
    client,
    pairs: Optional[List[str]] = None,
    count: int = 50,
    window_hours: float = 48.0,
    stopper = None,
    pause_between_pairs_sec: float = 1.5,
    max_runtime_sec: float = 300.0,
) -> Dict[str, Any]:
    """Внутренний исполнитель обновления истории свечей с защитой от rate limit."""
    cfg = load_config()

    # Определение списка пар
    pairs_to_update: List[str] = []
    if pairs:
        pairs_to_update = list(pairs)
    else:
        # Проверяем hud.json или --pairs-from-state
        pairs_from_hud = []
        hud_path = BASE_DIR / "hud.json"
        if hud_path.exists():
            try:
                with open(hud_path, "r", encoding="utf-8") as f:
                    hud_data = json.load(f)
                    if isinstance(hud_data.get("pairs"), list) and hud_data["pairs"]:
                        pairs_from_hud = hud_data["pairs"]
            except Exception:
                pass

        use_state_pairs = (
            "--pairs-from-state" in sys.argv
            or cfg.get("history_update_pairs_limit", "state") == "state"
        ) and "--all" not in sys.argv

        if pairs_from_hud and use_state_pairs:
            pairs_to_update = pairs_from_hud
            logger.info(f"📋 [History Updater] Загружено {len(pairs_to_update)} пар из hud.json")
        else:
            # Запрашиваем активные пары с Pocket Option
            # [payout_filtered_v1] фильтр по payout + cap + приоритет пула
            otc = []
            real = []
            payout_by_sym = {}
            try:
                assets = await client.active_assets()
                for a in assets:
                    if isinstance(a, dict) and a.get("asset_type") == "currency":
                        sym = a.get("symbol", "")
                        if not sym or sym in EXOTIC_BLACKLIST:
                            continue
                        po_raw = a.get("payout", a.get("profit", a.get("percent")))
                        po_val = None
                        if po_raw is not None:
                            try:
                                po_val = float(po_raw)
                                if po_val < 1.0:
                                    po_val *= 100.0
                            except Exception:
                                po_val = None
                        if po_val is not None:
                            payout_by_sym[sym] = po_val
                        if sym.endswith("_otc"):
                            otc.append(sym)
                        else:
                            real.append(sym)
            except Exception as e_assets:
                logger.warning(f"Ошибка active_assets: {e_assets}")

            candidates = otc + real
            mode = cfg.get("history_update_pairs_limit", "state")

            if mode == "payout_filtered" and candidates:
                max_pairs = int(cfg.get("history_update_max_pairs", 20))
                min_payout = float(cfg.get("history_update_min_payout", 80))
                try:
                    from pairs_manager import check_payout, _PAYOUT_CACHE
                except Exception:
                    check_payout = None
                    _PAYOUT_CACHE = {}

                scored = []
                for sym in candidates:
                    po = payout_by_sym.get(sym)
                    if po is None and sym in _PAYOUT_CACHE:
                        po = _PAYOUT_CACHE[sym][1]
                    if po is None and check_payout is not None and client is not None:
                        try:
                            po = await check_payout(client, sym)
                        except Exception:
                            po = None
                    if po is not None and po >= min_payout:
                        scored.append((po, sym))
                scored.sort(key=lambda x: x[0], reverse=True)

                pool = list(pairs_from_hud or [])
                selected = list(pool)
                for po, sym in scored:
                    if sym not in selected:
                        selected.append(sym)
                    if len(selected) >= max_pairs:
                        break

                pairs_to_update = selected[:max_pairs]
                if not pairs_to_update:
                    pairs_to_update = pool[:max_pairs]
                logger.info(
                    f"📋 [History Updater] payout_filtered: {len(pairs_to_update)} пар "
                    f"(пул {len(pool)}, min payout {min_payout:.0f}%, cap {max_pairs})"
                )
            else:
                pairs_to_update = candidates
                if not pairs_to_update:
                    pairs_to_update = list(pairs_from_hud or [])
                logger.info(
                    f"📋 [History Updater] Найдено {len(pairs_to_update)} валютных пар на брокере"
                )

    if "--test" in sys.argv:
        test_candidates = [p for p in pairs_to_update if p in ("EURUSD_otc", "GBPUSD_otc", "USDJPY_otc")]
        pairs_to_update = test_candidates[:2] if len(test_candidates) >= 2 else pairs_to_update[:2]
        logger.info(f"🧪 [TEST MODE] Выбраны 2 тестовые пары: {pairs_to_update}")

    total_added = 0
    total_candles = 0
    total_pruned = 0
    updated_pairs_count = 0
    consecutive_empty = 0

    start_time = time.time()
    deadline = start_time + max_runtime_sec

    for i, pair in enumerate(pairs_to_update, 1):
        if stopper and hasattr(stopper, "requested") and stopper.requested():
            logger.info("History update: stopper requested — прерывание обновления")
            break

        if time.time() > deadline:
            logger.warning(
                f"History update: превышен общий лимит {max_runtime_sec:.0f}с "
                f"({i-1}/{len(pairs_to_update)} пар) — завершение цикла"
            )
            break

        candles = await fetch_pair_candles_incremental(
            client, pair, period=60, count=count, timeout=20.0
        )

        if not candles or len(candles) == 0:
            consecutive_empty += 1
            logger.warning(f"   ⚠ [{pair}] Не удалось получить свечи (подряд ошибок: {consecutive_empty})")
            if consecutive_empty >= 3:
                logger.warning("History update: 3 empty/timed out — пауза 10 мин для восстановления лимитов брокера")
                # Снимаем pause.flag, чтобы не блокировать торговый процесс на 10 минут
                Path("pause.flag").unlink(missing_ok=True)
                for _ in range(60):
                    if stopper and hasattr(stopper, "requested") and stopper.requested():
                        break
                    await asyncio.sleep(10)
                Path("pause.flag").touch()
                consecutive_empty = 0
        else:
            consecutive_empty = 0
            target_dir = HISTORY_DIR if pair.endswith("_otc") else HISTORY_REAL_DIR
            csv_path = target_dir / f"{pair}.csv"
            added, total, pruned = merge_and_prune_candles(csv_path, candles, window_hours=window_hours)
            total_added += added
            total_candles += total
            total_pruned += pruned
            updated_pairs_count += 1
            logger.info(
                f"   [{i}/{len(pairs_to_update)}] {pair}: +{added} новых "
                f"(в файле: {total}, очищено >{window_hours:.0f}ч: {pruned})"
            )

        await asyncio.sleep(pause_between_pairs_sec)

    # Пересчет бэктеста для активной стратегии
    logger.info("📊 [History Updater] Запуск пересчета бэктеста по обновленным CSV...")
    try:
        strat = cfg.get("strategy_mode", "Classic")
        if update_pair_stats_if_needed:
            update_pair_stats_if_needed(strategy_mode=strat, force=True)
        else:
            import build_classic_stats
            build_classic_stats.main()
        logger.info(f"✅ [History Updater] pair_stats успешно обновлены для {strat}")
    except Exception as ex_st:
        logger.debug(f"History updater stats recalc: {ex_st}")

    return {
        "added": total_added,
        "candles": total_candles,
        "pruned": total_pruned,
        "updated_pairs": updated_pairs_count,
        "total_pairs": len(pairs_to_update),
        "elapsed_sec": round(time.time() - start_time, 2),
    }


async def run_history_update(
    pairs: Optional[List[str]] = None,
    count: int = 50,
    window_hours: float = 48.0,
    client = None,
    stopper = None,
    pause_between_pairs_sec: float = 1.5,
    max_runtime_sec: float = 300.0,
) -> Dict[str, Any]:
    """
    RU: Главная точка входа для обновления истории свечей:
        - Если передан существующий client (из бота) — переиспользует соединение без открытия нового!
        - Если client не передан — открывает PocketOptionAsync(ssid).
    """
    if client is not None:
        return await _execute_history_update(
            client=client,
            pairs=pairs,
            count=count,
            window_hours=window_hours,
            stopper=stopper,
            pause_between_pairs_sec=pause_between_pairs_sec,
            max_runtime_sec=max_runtime_sec,
        )

    ssid = load_ssid()
    if not ssid:
        logger.error("❌ SSID не найден в ~/.po_ssid или config.json")
        return {"error": "NO_SSID", "added": 0, "candles": 0, "pruned": 0}

    if not PocketOptionAsync:
        logger.error("❌ Библиотека 'BinaryOptionsToolsV2' не найдена. Запустите в venv.")
        return {"error": "NO_LIB", "added": 0, "candles": 0, "pruned": 0}

    async with PocketOptionAsync(ssid=ssid) as po_client:
        return await _execute_history_update(
            client=po_client,
            pairs=pairs,
            count=count,
            window_hours=window_hours,
            stopper=stopper,
            pause_between_pairs_sec=pause_between_pairs_sec,
            max_runtime_sec=max_runtime_sec,
        )


async def main_async():
    cfg = load_config()
    window_hours = float(cfg.get("history_window_hours", 48.0))
    count = int(cfg.get("history_update_count", 50))

    if "--count" in sys.argv:
        try:
            idx = sys.argv.index("--count")
            count = int(sys.argv[idx + 1])
        except Exception:
            pass

    print("=" * 65)
    print(f"  download_history.py — Инкрементальный сбор истории ({window_hours:.0f}ч скользящее окно)")
    print(f"  Количество свечей на пару: {count} | Пауза между парами: 1.5с")
    print(f"  Время запуска: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print("=" * 65)

    if "--prune-all" in sys.argv:
        print("🧹 Выполняется ручная очистка устаревших свечей (--prune-all)...")
        pruned = prune_all_existing_history(window_hours)
        print(f"✅ Очищено файлов: {pruned}")
        if len(sys.argv) == 2:
            return

    res = await run_history_update(
        count=count,
        window_hours=window_hours,
        pause_between_pairs_sec=1.5,
        max_runtime_sec=300.0,
    )

    print("\n" + "=" * 65)
    print(
        f"  Завершено за {res.get('elapsed_sec', 0)}с: "
        f"+{res.get('added', 0)} новых свечей добавлено | "
        f"Обновлено пар: {res.get('updated_pairs', 0)}/{res.get('total_pairs', 0)}"
    )
    print("=" * 65)


def main():
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
