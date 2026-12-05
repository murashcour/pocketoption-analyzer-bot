import asyncio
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
