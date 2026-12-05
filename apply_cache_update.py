#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
apply_cache_update.py: Автоматическое применение патча кэширования свечей и последовательного сканера.
"""
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 1. Запись обновленного market_data.py
MARKET_DATA_CODE = '''# -*- coding: utf-8 -*-
"""
market_data.py: Получение свечей, актуальных цен и безопасная работа с балансом.
Market candle feeds, real-time price discovery, safe balance query, and candle boundary synchronization.

[Arena.ai Agent / Патч: Жесткое 30с кэширование свечей]:
  - RU: 1. Глобальный кэш _CANDLES_CACHE = {pair: (timestamp, candles)}.
        2. При запросе свечей реже чем раз в 30 сек — возврат из памяти без API вызова.
        3. При истечении 30 сек — быстрый инкрементальный запрос только 5 последних свечей.
        4. Первичный круг наполняет кэш (100 свечей), последующие круги мгновенны.
  - EN: 1. Global in-memory candle cache _CANDLES_CACHE = {pair: (timestamp, candles)}.
        2. Sub-30s requests are served instantly from memory without broker API hits.
        3. Stale cache (>30s) triggers fast incremental fetch of latest 5 candles only.
        4. First circle seeds full history; subsequent circles are instantaneous.
[DeepSeek / Исходный код]:
  - RU: Метод get_candles_live с fallback на get_candles, защита от бага баланса $-1.00.
  - EN: get_candles_live method with legacy fallback, $-1.00 API balance glitch protection.
"""
import asyncio
import time
from typing import List, Optional

from candles import get_close
from config_manager import logger

# =====================================================================
# [Arena.ai Agent / Глобальный кэш свечей]
# RU: Глобальный кэш свечей: {pair: (timestamp, candles), (pair, period): (timestamp, candles)}.
# EN: Global candle cache eliminating WebSocket serialization bottlenecks.
# =====================================================================
_CANDLES_CACHE = {}


def clear_candles_cache(pair: Optional[str] = None):
    """RU: Очистка кэша свечей (всего или по конкретной паре). / EN: Clear candle cache."""
    global _CANDLES_CACHE
    if pair is None:
        _CANDLES_CACHE.clear()
    else:
        keys_to_del = [k for k in _CANDLES_CACHE if k == pair or (isinstance(k, tuple) and k[0] == pair)]
        for k in keys_to_del:
            _CANDLES_CACHE.pop(k, None)


def _merge_candles(old_candles: list, new_candles: list, max_candles: int = 150) -> list:
    """
    RU: Слияние старых кэшированных свечей с обновленными (последние 5 свечей)
        с дедупликацией по timestamp/time или замене хвоста.
    EN: Merge cached historical candles with recent updates (latest 5 candles).
    """
    if not old_candles:
        return list(new_candles)
    if not new_candles:
        return list(old_candles)

    # Попытка дедупликации по метке времени (timestamp / time)
    try:
        def _get_ts(c):
            if isinstance(c, dict):
                return c.get("time") or c.get("timestamp")
            if hasattr(c, "time"):
                return getattr(c, "time")
            if hasattr(c, "timestamp"):
                return getattr(c, "timestamp")
            if isinstance(c, (tuple, list)) and len(c) > 0:
                return c[0]
            return None

        if _get_ts(old_candles[-1]) is not None and _get_ts(new_candles[0]) is not None:
            candles_dict = {}
            for c in old_candles:
                ts = _get_ts(c)
                if ts is not None:
                    candles_dict[ts] = c
            for c in new_candles:
                ts = _get_ts(c)
                if ts is not None:
                    candles_dict[ts] = c
            sorted_keys = sorted(candles_dict.keys())
            merged = [candles_dict[k] for k in sorted_keys]
            return merged[-max_candles:]
    except Exception as e:
        logger.debug(f"_merge_candles error: {e}")

    # Fallback слияние: замена хвоста свечей
    n = len(new_candles)
    if len(old_candles) >= n:
        merged = old_candles[:-n] + new_candles
    else:
        merged = new_candles
    return merged[-max_candles:]


# =====================================================================
# [DeepSeek / Исходный код: PATCH_004]
# RU: Прямое получение истории свечей через live stream с fallback на get_candles.
# EN: Raw historical candle retrieval without caching layer.
# =====================================================================
async def _fetch_candles_raw(client, asset: str, period: int, count: int) -> List:
    try:
        if hasattr(client, "get_candles_live"):
            result = []
            async for closed, forming in client.get_candles_live(asset, period, count):
                if isinstance(closed, list):
                    result.extend(closed)
                if isinstance(forming, dict):
                    result.append(forming)
                if len(result) >= count:
                    break
            if result:
                return result[:count]
    except Exception as e:
        logger.debug(f"get_candles_live({asset}, {period}): {e}")

    try:
        result = await client.get_candles(asset, period, count)
        if isinstance(result, (list, tuple)) and len(result) > 0:
            return list(result)
    except Exception as e:
        logger.debug(f"get_candles({asset}, {period}): {e}")
    return []


# =====================================================================
# [Arena.ai Agent / Патч: fetch_candles с жестким кэшированием (30с)]
# RU: Получение свечей с кэшем на 30 сек и инкрементальным добором 5 свечей.
# EN: Candle retrieval with 30-second TTL cache and 5-candle delta refresh.
# =====================================================================
async def fetch_candles(client, asset: str, period: int = 60, count: int = 100) -> List:
    """
    RU: Получение свечей с жестким 30-секундным кэшированием:
        - Если прошло < 30 сек: возвращаются свечи из кэша без запроса к API.
        - Если прошло >= 30 сек: запрашиваются только последние 5 свечей для быстрого обновления.
        - Если в кэше данных еще нет: запрашивается полная история (count свечей).
    EN: Retrieve candles with aggressive 30s caching:
        - Sub-30s: returns cached candles without broker API hit.
        - Over 30s: fetches only latest 5 candles to refresh data quickly.
        - Empty cache: seeds with full historical count (e.g. 100 candles).
    """
    global _CANDLES_CACHE
    now = time.time()
    cache_key = (asset, period)

    # 1. Проверяем наличие в кэше
    cached_entry = _CANDLES_CACHE.get(cache_key) or _CANDLES_CACHE.get(asset)

    if cached_entry:
        last_ts, cached_candles = cached_entry
        elapsed = now - last_ts

        # 2. Если прошло меньше 30 секунд — возвращаем из кэша БЕЗ запроса к API
        if elapsed < 30.0 and cached_candles and len(cached_candles) >= 30:
            return cached_candles[-count:] if len(cached_candles) > count else cached_candles

        # 3. Если прошло >= 30 секунд — запрашиваем ТОЛЬКО 5 свечей для быстрого обновления
        if cached_candles and len(cached_candles) >= 30:
            new_5 = await _fetch_candles_raw(client, asset, period, 5)
            if new_5:
                merged = _merge_candles(cached_candles, new_5)
                _CANDLES_CACHE[cache_key] = (now, merged)
                _CANDLES_CACHE[asset] = (now, merged)
                return merged[-count:] if len(merged) > count else merged
            else:
                # В случае сетевой задержки возвращаем имеющийся кэш
                return cached_candles[-count:] if len(cached_candles) > count else cached_candles

    # 4. Первичный запрос (первый круг, кэша еще нет) — запрашиваем полную историю (count)
    req_count = max(count, 100)
    raw = await _fetch_candles_raw(client, asset, period, req_count)
    if raw:
        _CANDLES_CACHE[cache_key] = (now, raw)
        _CANDLES_CACHE[asset] = (now, raw)
        return raw[-count:] if len(raw) > count else raw

    return []


# =====================================================================
# [DeepSeek / Исходный код: SAFE_BALANCE]
# RU: Безопасное чтение баланса с защитой от возврата отрицательных значений (баг API).
# EN: Safe balance fetch with retries against negative $-1.00 broker API glitch.
# =====================================================================
async def _safe_get_balance(client, max_retries=3, delay=5) -> float:
    for attempt in range(max_retries):
        try:
            bal = await client.balance()
            if bal is not None and float(bal) > 0:
                return float(bal)
            logger.warning(f"   ⚠ Баланс вернул {bal} (попытка {attempt+1}/{max_retries}) — ждём {delay} сек")
        except Exception as e:
            logger.warning(f"   ⚠ Ошибка баланса: {e} (попытка {attempt+1}/{max_retries})")
        await asyncio.sleep(delay)
    raise ConnectionError(f"Не удалось получить баланс после {max_retries} попыток")


# =====================================================================
# [DeepSeek / Исходный код] + [Arena.ai Agent / Кэш цен]
# RU: Определение актуальной цены (сначала проверка свежего кэша, затем fallback).
# EN: Current price discovery checking fresh candle cache before API call.
# =====================================================================
async def get_current_price(client, pair: str) -> Optional[float]:
    # 1. Быстрая проверка свежего кэша (< 30 сек)
    cached_entry = _CANDLES_CACHE.get((pair, 60)) or _CANDLES_CACHE.get(pair)
    if cached_entry:
        last_ts, cached_candles = cached_entry
        if (time.time() - last_ts) < 30.0 and cached_candles:
            try:
                return get_close(cached_candles[-1])
            except Exception:
                pass

    try:
        async for closed, forming in client.get_candles_live(pair, 60, 100):
            if isinstance(forming, dict) and "close" in forming:
                return float(forming["close"])
            break
    except Exception as e:
        logger.debug(f"get_candles_live ошибка: {e}")

    try:
        candles = await client.get_candles(pair, 60, 2)
        if candles and len(candles) >= 1:
            return get_close(candles[-1])
    except Exception as e:
        logger.debug(f"get_candles fallback ошибка: {e}")
    return None


async def get_current_price_from_forming_candle(client, pair: str) -> Optional[float]:
    try:
        async for closed, forming in client.get_candles_live(pair, 60, 1):
            if forming and "close" in forming:
                return float(forming["close"])
            break
    except Exception as e:
        logger.debug(f"Ошибка get_candles_live для {pair}: {e}")
    return None


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Синхронизация времени входа с началом 1-минутной свечи (00..08 сек).
# EN: Wait for the beginning of the 1-minute candle window (< max_sec from HH:MM:00).
# =====================================================================
async def _wait_candle_start(stopper, max_sec: int = 8) -> bool:
    start_wait = time.time()
    while True:
        if stopper.requested():
            return False
        now = time.time()
        seconds_into = now % 60
        if seconds_into < max_sec:
            logger.info(f"   ⏱ Начало 1м свечи ({seconds_into:.1f} сек от 00) — OK")
            return True
        await asyncio.sleep(1)
        if time.time() - start_wait > 70:
            logger.warning("   ⚠️ Не дождались начала свечи за 70 сек — продолжаю")
            return True


# =====================================================================
# [DeepSeek / Исходный код]
# RU: Проверка моментума (временно возвращает True согласно патчам).
# EN: Momentum filter check (stubbed to return True per historical patch T3).
# =====================================================================
async def _check_momentum(client, pair: str, signal: str, entry_price: float) -> bool:
    return True
'''

with open(os.path.join(BASE_DIR, "market_data.py"), "w", encoding="utf-8") as f:
    f.write(MARKET_DATA_CODE)
print("✅ market_data.py успешно обновлён (30с кэш + 5 свечей refresh)")

# 2. Обновление pairs_manager.py
PAIRS_MANAGER_APPEND = '''

# =====================================================================
# [Arena.ai Agent / Последовательный сканер с кэшированием]
# RU: Последовательный опрос пар без asyncio.gather с использованием _CANDLES_CACHE.
# EN: Sequential candidate pair scanning (no asyncio.gather) leveraging _CANDLES_CACHE.
# =====================================================================
async def scan_single_candidate(client, pair: str) -> dict:
    """RU: Быстрый опрос пары: проверка payout + расчет сигнала стратегии."""
    try:
        from strategy_orchestrator import full_analysis
        pay = await check_payout(client, pair)
        pmin, pmax = get_payout_range(pair)
        if pay is None or pay < pmin or pay > pmax:
            return {"pair": pair, "signal": None, "price": None, "payout": pay, "reason": "BAD_PAYOUT", "wr": 0.0}

        signal, price, reason = await full_analysis(client, pair)
        wr = get_pair_winrate(pair) or 0.0
        return {
            "pair": pair,
            "signal": signal,
            "price": price,
            "payout": pay,
            "reason": reason,
            "wr": wr
        }
    except Exception as e:
        logger.debug(f"scan_single_candidate({pair}) error: {e}")
        return {"pair": pair, "signal": None, "price": None, "payout": None, "reason": "ERROR", "wr": 0.0}


async def find_best_signal_sequential(
    client,
    candidate_pairs: list,
    stopper = None,
    **kwargs
) -> Optional[dict]:
    """
    RU: Последовательный перебор пар (без asyncio.gather) с использованием _CANDLES_CACHE.
        Первый круг медленный (6с/пара, наполнение кэша), последующие круги мгновенны (< 30с) или быстры (5 свечей).
    EN: Sequential pair scanning (no asyncio.gather) leveraging _CANDLES_CACHE.
        Initial cycle seeds cache; subsequent cycles are instant or fetch 5 candles only.
    """
    if not candidate_pairs:
        return None

    for pair in candidate_pairs:
        if stopper and hasattr(stopper, "requested") and stopper.requested():
            return None

        probe = await scan_single_candidate(client, pair)
        if probe.get("signal") in ("CALL", "PUT"):
            logger.info(
                f"⚡ [СКАНЕР] Найден сигнал на {pair} -> {probe['signal']} @ {probe['price']} "
                f"(WR 48ч: {probe.get('wr', 0.0):.1f}%, Payout: {probe.get('payout')}%)"
            )
            return probe

    return None


find_best_signal_batch = find_best_signal_sequential
'''

pm_path = os.path.join(BASE_DIR, "pairs_manager.py")
with open(pm_path, "r", encoding="utf-8") as f:
    pm_content = f.read()

# Отрезаем старый блок сканера, если он есть
idx = pm_content.find("# =====================================================================\n# [Arena.ai Agent / ")
if idx != -1:
    pm_content = pm_content[:idx].rstrip()

pm_content += PAIRS_MANAGER_APPEND
with open(pm_path, "w", encoding="utf-8") as f:
    f.write(pm_content)
print("✅ pairs_manager.py успешно обновлён (последовательный сканер без gather)")

# 3. Обновление analyzer_bot.py (переход на find_best_signal_sequential)
ab_path = os.path.join(BASE_DIR, "analyzer_bot.py")
if os.path.exists(ab_path):
    with open(ab_path, "r", encoding="utf-8") as f:
        ab_content = f.read()
    ab_content = ab_content.replace("find_best_signal_batch(client, other_pairs, batch_size=3, stopper=self.stopper)", "find_best_signal_sequential(client, other_pairs, stopper=self.stopper)")
    ab_content = ab_content.replace("find_best_signal_batch(client, self.state.pairs, batch_size=3, stopper=self.stopper)", "find_best_signal_sequential(client, self.state.pairs, stopper=self.stopper)")
    ab_content = ab_content.replace("find_best_signal_batch(client, other_pairs, batch_size=3, stopper=stopper)", "find_best_signal_sequential(client, other_pairs, stopper=stopper)")
    with open(ab_path, "w", encoding="utf-8") as f:
        f.write(ab_content)
    print("✅ analyzer_bot.py успешно обновлён")

# 4. Создание test_candles_cache.py
TEST_CACHE_CODE = '''import asyncio
import time
import unittest
from unittest.mock import MagicMock, patch

from market_data import (
    _CANDLES_CACHE,
    _merge_candles,
    clear_candles_cache,
    fetch_candles,
    get_current_price,
)


def make_candle(t, o, h, l, c):
    return {"time": t, "open": float(o), "high": float(h), "low": float(l), "close": float(c)}


class TestCandlesCache(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_candles_cache()

    def test_merge_candles_dedup(self):
        old = [make_candle(i, 1.0, 1.1, 0.9, 1.05) for i in range(100, 150)]
        new = [make_candle(i, 1.0, 1.2, 0.8, 1.15) for i in range(148, 153)]

        merged = _merge_candles(old, new)
        self.assertEqual(len(merged), 53)
        c149 = [c for c in merged if c["time"] == 149][0]
        self.assertEqual(c149["close"], 1.15)
        self.assertEqual(merged[-1]["time"], 152)

    async def test_fetch_candles_caching_and_incremental_refresh(self):
        mock_client = MagicMock()
        raw_call_counts = []

        initial_100 = [make_candle(i, 1.0, 1.1, 0.9, 1.0 + i * 0.001) for i in range(100)]
        update_5 = [make_candle(i, 1.0, 1.1, 0.9, 2.0) for i in range(98, 103)]

        async def mock_fetch_raw(client, asset, period, count):
            raw_call_counts.append(count)
            if count >= 100:
                return list(initial_100)
            return list(update_5)

        with patch("market_data._fetch_candles_raw", side_effect=mock_fetch_raw):
            c1 = await fetch_candles(mock_client, "EURUSD_otc", period=60, count=100)
            self.assertEqual(len(c1), 100)
            self.assertEqual(raw_call_counts, [100])
            self.assertIn("EURUSD_otc", _CANDLES_CACHE)

            c2 = await fetch_candles(mock_client, "EURUSD_otc", period=60, count=100)
            self.assertEqual(len(c2), 100)
            self.assertEqual(raw_call_counts, [100])

            last_ts, cached = _CANDLES_CACHE["EURUSD_otc"]
            _CANDLES_CACHE["EURUSD_otc"] = (last_ts - 35, cached)
            _CANDLES_CACHE[("EURUSD_otc", 60)] = (last_ts - 35, cached)

            c3 = await fetch_candles(mock_client, "EURUSD_otc", period=60, count=100)
            self.assertEqual(raw_call_counts, [100, 5])
            self.assertEqual(len(c3), 100)
            self.assertEqual(c3[-1]["close"], 2.0)

    async def test_get_current_price_uses_cache(self):
        candles = [make_candle(1, 1.0, 1.1, 0.9, 1.23456)]
        _CANDLES_CACHE["GBPUSD_otc"] = (time.time(), candles)
        _CANDLES_CACHE[("GBPUSD_otc", 60)] = (time.time(), candles)

        mock_client = MagicMock()
        price = await get_current_price(mock_client, "GBPUSD_otc")
        self.assertEqual(price, 1.23456)


if __name__ == "__main__":
    unittest.main()
'''

with open(os.path.join(BASE_DIR, "test_candles_cache.py"), "w", encoding="utf-8") as f:
    f.write(TEST_CACHE_CODE)
print("✅ test_candles_cache.py создан")
print("🎉 Готово! Запустите: python3 smoke_test.py && python3 test_candles_cache.py")
