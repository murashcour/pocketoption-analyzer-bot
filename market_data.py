# -*- coding: utf-8 -*-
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
# [Arena.ai Agent / Rate Limiter (200ms) & Fresh Candles Tracker]
# RU: Ограничение частоты запросов к PocketOption: не чаще 1 запроса в 200 мс (5/сек).
#     Отслеживание времени последнего успешного получения свечей (>= 50 шт).
# =====================================================================
_RATE_LIMIT_LOCK = asyncio.Lock()
_LAST_REQUEST_TS = 0.0
_MIN_REQUEST_INTERVAL = 0.200  # 200 мс = максимум 5 запросов/сек
_LAST_CANDLES_OK_TS = time.time()


def get_last_candles_ok_ts() -> float:
    """RU: Метка времени последнего успешного получения свечей (>= 50 шт)."""
    return _LAST_CANDLES_OK_TS


def set_last_candles_ok_ts(ts: float):
    global _LAST_CANDLES_OK_TS
    _LAST_CANDLES_OK_TS = ts


def mark_candles_ok():
    """RU: Фиксация успешного получения свечей (не менее 50)."""
    global _LAST_CANDLES_OK_TS
    _LAST_CANDLES_OK_TS = time.time()


async def _rate_limit_wait():
    """RU: Троттлинг запросов к API PocketOption: пауза при интервале < 200 мс."""
    global _LAST_REQUEST_TS
    async with _RATE_LIMIT_LOCK:
        now = time.time()
        elapsed = now - _LAST_REQUEST_TS
        if elapsed < _MIN_REQUEST_INTERVAL:
            await asyncio.sleep(_MIN_REQUEST_INTERVAL - elapsed)
        _LAST_REQUEST_TS = time.time()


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
    await _rate_limit_wait()

    # 1. Попытка через client.candles_many (BinaryOptionsToolsV2 >= 0.2.18, без stream ceiling)
    if hasattr(client, "candles_many"):
        try:
            feed = await asyncio.wait_for(client.candles_many([asset], period, count=count), timeout=20.0)
            if isinstance(feed, dict) and asset in feed:
                res = feed[asset]
                if isinstance(res, (list, tuple)) and len(res) > 0:
                    return list(res)
            elif isinstance(feed, (list, tuple)) and len(feed) > 0:
                return list(feed)
        except Exception as e:
            logger.debug(f"candles_many([{asset}], {period}): {e}")

    # 2. Fallback: get_candles_live
    try:
        if hasattr(client, "get_candles_live"):
            result = []
            async for closed, forming in client.get_candles_live(asset, period, count):
                if closed:
                    result = closed
                    break
            if result:
                return list(result)
    except Exception as e:
        logger.debug(f"get_candles_live({asset}, {period}): {e}")

    # 3. Fallback: классический get_candles
    try:
        if hasattr(client, "get_candles"):
            result = await asyncio.wait_for(client.get_candles(asset, period, count), timeout=20.0)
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
async def fetch_candles(client, asset: str, period: int = 60, count: int = 100, force_refresh: bool = False) -> List:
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

    effective_ttl = 30.0

    # 1. Проверяем наличие в кэше
    cached_entry = _CANDLES_CACHE.get(cache_key) or _CANDLES_CACHE.get(asset)

    if cached_entry and not force_refresh:
        last_ts, cached_candles = cached_entry
        elapsed = now - last_ts

        # 2. Если прошло меньше 30 секунд — возвращаем из кэша БЕЗ запроса к API
        if elapsed < effective_ttl and cached_candles and len(cached_candles) >= 30:
            ret = cached_candles[-count:] if len(cached_candles) > count else cached_candles
            if len(ret) >= 50:
                mark_candles_ok()
            return ret

        # 3. Если прошло >= 30 секунд — запрашиваем ТОЛЬКО 5 свечей для быстрого обновления
        if cached_candles and len(cached_candles) >= 30:
            new_5 = await _fetch_candles_raw(client, asset, period, 5)
            if new_5:
                merged = _merge_candles(cached_candles, new_5)
                _CANDLES_CACHE[cache_key] = (now, merged)
                _CANDLES_CACHE[asset] = (now, merged)
                ret = merged[-count:] if len(merged) > count else merged
                if len(ret) >= 50:
                    mark_candles_ok()
                return ret
            else:
                # В случае сетевой задержки возвращаем имеющийся кэш
                ret = cached_candles[-count:] if len(cached_candles) > count else cached_candles
                if len(ret) >= 50:
                    mark_candles_ok()
                return ret

    # 4. Первичный запрос (первый круг, кэша еще нет) — запрашиваем полную историю (count)
    req_count = max(count, 100)
    raw = await _fetch_candles_raw(client, asset, period, req_count)
    if raw:
        _CANDLES_CACHE[cache_key] = (now, raw)
        _CANDLES_CACHE[asset] = (now, raw)
        ret = raw[-count:] if len(raw) > count else raw
        if len(ret) >= 50:
            mark_candles_ok()
        return ret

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

def clear_candles_cache(asset: str = None):
    """RU: Очистка кэша (всего или конкретной пары). / EN: Clear cache (all or specific asset)."""
    global _CANDLES_CACHE
    if asset is None:
        _CANDLES_CACHE.clear()
    else:
        keys_to_delete = [k for k in _CANDLES_CACHE.keys() if k == asset or k.startswith(f"{asset}|")]
        for k in keys_to_delete:
            del _CANDLES_CACHE[k]

