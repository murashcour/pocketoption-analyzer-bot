# -*- coding: utf-8 -*-
"""
market_data.py: Получение свечей, актуальных цен и безопасная работа с балансом.
Market candle feeds, real-time price discovery, safe balance query, and candle boundary synchronization.

[Arena.ai Agent / Рефакторинг]:
  - RU: Выделение работы со свечами и балансом в единую библиотеку рыночных данных.
  - EN: Modular extraction of candle retrieval, live price fetching, and balance polling.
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
# [DeepSeek / Исходный код: PATCH_004]
# RU: Получение истории свечей через live stream с fallback на REST метод.
# EN: Retrieve historical candle stream with fallback to standard REST endpoint.
# =====================================================================
async def fetch_candles(client, asset: str, period: int, count: int) -> List:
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
# [DeepSeek / Исходный код]
# RU: Определение актуальной цены из формирующейся свечи (forming) или закрытой.
# EN: Current price discovery from live forming candle or latest closed bar.
# =====================================================================
async def get_current_price(client, pair: str) -> Optional[float]:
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
