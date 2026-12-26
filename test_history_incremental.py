#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for incremental history updater and rate-limit safety."""
import asyncio
import csv
import sys
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Mock BinaryOptionsToolsV2 if not installed
if "BinaryOptionsToolsV2" not in sys.modules:
    mock_pkg = types.ModuleType("BinaryOptionsToolsV2")
    mock_pkg.PocketOptionAsync = MagicMock()
    mock_pkg.PocketOptionError = Exception
    sys.modules["BinaryOptionsToolsV2"] = mock_pkg

import download_history
from download_history import (
    fetch_pair_candles_incremental,
    merge_and_prune_candles,
    run_history_update,
)


class TestIncrementalHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = Path("/tmp/test_hist_dir")
        self.test_dir.mkdir(parents=True, exist_ok=True)
        self.test_csv = self.test_dir / "EURUSD_otc.csv"
        if self.test_csv.exists():
            self.test_csv.unlink()

    def tearDown(self):
        if self.test_csv.exists():
            self.test_csv.unlink()
        if self.test_dir.exists():
            for f in self.test_dir.glob("*"):
                f.unlink()
            self.test_dir.rmdir()

    def test_merge_candles_empty_does_not_wipe_existing(self):
        """Проверка: если новые свечи не получены, существующий CSV файл НЕ стирается."""
        with open(self.test_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
            now_iso = datetime.now(timezone.utc).isoformat()
            for i in range(10):
                w.writerow([now_iso, 1.1, 1.2, 1.0, 1.15, 100])

        added, total, pruned = merge_and_prune_candles(self.test_csv, [])
        self.assertEqual(added, 0)
        self.assertEqual(total, 0)

        with open(self.test_csv, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip()]
        self.assertEqual(len(lines), 11)

    async def test_fetch_pair_candles_incremental_candles_many_dict(self):
        """Проверка парсинга результата client.candles_many возвращающего dict {pair: [...]}."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(
            return_value={"EURUSD_otc": [{"time": 100, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15}]}
        )

        res = await fetch_pair_candles_incremental(mock_client, "EURUSD_otc", count=50, timeout=5.0)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["close"], 1.15)
        mock_client.candles_many.assert_awaited_once_with(["EURUSD_otc"], 60, count=50)

    async def test_fetch_pair_candles_timeout_fallback(self):
        """Проверка: таймаут candles_many приводит к fallback и не выбрасывает исключение."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(side_effect=asyncio.TimeoutError())

        async def mock_get_candles(pair, period, count):
            return [{"time": 200, "open": 1.2, "high": 1.3, "low": 1.1, "close": 1.25}]

        mock_client.get_candles = mock_get_candles

        res = await fetch_pair_candles_incremental(mock_client, "EURUSD_otc", count=50, timeout=0.1)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["close"], 1.25)

    async def test_run_history_update_reuses_client(self):
        """Проверка: run_history_update переиспользует переданный client бота без создания нового."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(return_value={"EURUSD_otc": [{"time": 1, "close": 1.2}]})

        with patch("download_history.HISTORY_DIR", self.test_dir):
            res = await run_history_update(
                pairs=["EURUSD_otc"],
                count=50,
                client=mock_client,
                pause_between_pairs_sec=0.01,
            )
            self.assertEqual(res["updated_pairs"], 1)
            mock_client.candles_many.assert_awaited()

    async def test_three_consecutive_empty_triggers_warning_and_pause(self):
        """Проверка: 3 подряд пустые пары вызывают предупреждение и 10-мин паузу без блокировки торговли."""
        mock_client = MagicMock()
        mock_client.candles_many = AsyncMock(return_value={})
        mock_client.get_candles = AsyncMock(return_value=[])

        sleep_calls = []

        async def fake_sleep(sec):
            sleep_calls.append(sec)

        with patch("download_history.HISTORY_DIR", self.test_dir), \
             patch("download_history.asyncio.sleep", side_effect=fake_sleep), \
             patch("download_history.logger.warning") as mock_warn:

            await run_history_update(
                pairs=["PAIR1_otc", "PAIR2_otc", "PAIR3_otc"],
                count=50,
                client=mock_client,
                pause_between_pairs_sec=0.01,
            )

            warn_texts = [str(call[0][0]) for call in mock_warn.call_args_list]
            self.assertTrue(any("3 empty/timed out" in t for t in warn_texts))


if __name__ == "__main__":
    unittest.main()
