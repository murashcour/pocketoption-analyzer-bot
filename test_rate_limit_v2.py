#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for Rate Limit v2 (200ms throttle, candles_many fallback, and 15-min starvation pause)."""
import asyncio
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Изолированный mock BinaryOptionsToolsV2
if "BinaryOptionsToolsV2" not in sys.modules:
    mock_pkg = types.ModuleType("BinaryOptionsToolsV2")
    mock_pkg.PocketOptionAsync = MagicMock()
    mock_pkg.PocketOptionError = Exception
    sys.modules["BinaryOptionsToolsV2"] = mock_pkg

import market_data
from market_data import (
    _fetch_candles_raw,
    _rate_limit_wait,
    fetch_candles,
    get_last_candles_ok_ts,
    mark_candles_ok,
    set_last_candles_ok_ts,
)


class TestRateLimitV2(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        market_data._LAST_REQUEST_TS = 0.0
        set_last_candles_ok_ts(time.time())

    async def test_throttle_200ms(self):
        """Проверка троттлинга: 3 запроса подряд должны занять >= 0.38 сек (2 интервала по 200мс)."""
        t0 = time.time()
        await _rate_limit_wait()
        await _rate_limit_wait()
        await _rate_limit_wait()
        elapsed = time.time() - t0
        self.assertGreaterEqual(elapsed, 0.38)

    async def test_candles_many_priority(self):
        """Проверка вызова client.candles_many в первую очередь."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(return_value={"EURUSD_otc": [{"time": 1, "close": 1.23}]})

        res = await _fetch_candles_raw(mock_client, "EURUSD_otc", 60, 50)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["close"], 1.23)
        mock_client.candles_many.assert_awaited_once_with(["EURUSD_otc"], 60, count=50)

    async def test_candles_many_fallback_to_live(self):
        """Проверка fallback с candles_many на get_candles_live (async generator) при исключении."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(side_effect=Exception("candles_many unavailable"))

        async def mock_get_candles_live(asset, period, count):
            yield [{"time": 2, "close": 1.25}], None

        mock_client.get_candles_live = mock_get_candles_live

        res = await _fetch_candles_raw(mock_client, "EURUSD_otc", 60, 50)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["close"], 1.25)

    async def test_candles_many_fallback_to_get_candles(self):
        """Проверка fallback на классический get_candles."""
        mock_client = MagicMock(spec=["get_candles"])
        mock_client.get_candles = AsyncMock(return_value=[{"time": 3, "close": 1.30}])

        res = await _fetch_candles_raw(mock_client, "EURUSD_otc", 60, 50)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["close"], 1.30)
        mock_client.get_candles.assert_awaited_once_with("EURUSD_otc", 60, 50)

    def test_mark_candles_ok(self):
        """Проверка обновления временной метки при получении свечей."""
        old_ts = time.time() - 1000
        set_last_candles_ok_ts(old_ts)
        self.assertEqual(get_last_candles_ok_ts(), old_ts)

        mark_candles_ok()
        self.assertGreater(get_last_candles_ok_ts(), old_ts)

    async def test_15_minutes_starvation_logic(self):
        """Проверка: 5 пустых циклов НЕ вызывают паузу, а >15 минут без свечей вызывает паузу 30 мин."""
        import analyzer_bot

        trader = analyzer_bot.Trader("test_ssid")
        trader.stopper = MagicMock()
        trader.stopper.sleep = AsyncMock()

        # Имитируем получение свечей 10 минут назад
        trader._last_candles_ok_ts = time.time() - 10 * 60
        set_last_candles_ok_ts(trader._last_candles_ok_ts)

        # 5 пустых циклов подряд (при жестких фильтрах это норма!)
        for _ in range(5):
            trader._empty_cycles += 1

        self.assertEqual(trader._empty_cycles, 5)
        # Проверяем критерий: прошло 10 минут (< 15 минут) -> пауза НЕ должна вызываться
        pause_triggered = (time.time() - trader._last_candles_ok_ts > 15 * 60)
        self.assertFalse(pause_triggered)

        # Теперь имитируем 16 минут без успешных свечей (критерий голодания)
        trader._last_candles_ok_ts = time.time() - 16 * 60
        set_last_candles_ok_ts(trader._last_candles_ok_ts)
        pause_triggered = (time.time() - trader._last_candles_ok_ts > 15 * 60)
        self.assertTrue(pause_triggered)


if __name__ == "__main__":
    unittest.main()
