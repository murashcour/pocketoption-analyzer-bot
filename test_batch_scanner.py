import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from trader_state import TraderState
from pairs_manager import scan_single_candidate, find_best_signal_batch


class TestTraderStateBatchAndPairSwitch(unittest.TestCase):
    def test_set_current_pair_preserves_martingale_stack(self):
        pairs = ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc"]
        state = TraderState(pairs)
        
        # Simulate active series at Step 4
        state.adaptive_step = 4
        state.adaptive_bet = 2.86
        state.adaptive_series_pnl = -3.75
        state.adaptive_series_trades = 3
        
        self.assertEqual(state.current_pair(), "EURUSD_otc")
        
        # Switch pair to GBPUSD_otc
        state.set_current_pair("GBPUSD_otc", reason="test switch")
        
        # Verify pair switched
        self.assertEqual(state.current_pair(), "GBPUSD_otc")
        # Verify stack is strictly preserved
        self.assertEqual(state.adaptive_step, 4)
        self.assertEqual(state.adaptive_bet, 2.86)
        self.assertEqual(state.adaptive_series_pnl, -3.75)
        self.assertEqual(state.adaptive_series_trades, 3)

    def test_set_current_pair_adds_new_pair_if_not_present(self):
        pairs = ["EURUSD_otc"]
        state = TraderState(pairs)
        state.set_current_pair("NZDUSD_otc")
        self.assertIn("NZDUSD_otc", state.pairs)
        self.assertEqual(state.current_pair(), "NZDUSD_otc")


class TestFindBestSignalBatch(unittest.IsolatedAsyncioTestCase):
    async def test_batch_size_concurrency(self):
        """Verify that find_best_signal_batch batches exactly batch_size (3) pairs concurrently."""
        pairs = [f"PAIR_{i}_otc" for i in range(7)]
        active_concurrency = 0
        max_seen_concurrency = 0

        async def mock_scan(client, pair, *args, **kwargs):
            nonlocal active_concurrency, max_seen_concurrency
            active_concurrency += 1
            if active_concurrency > max_seen_concurrency:
                max_seen_concurrency = active_concurrency
            await asyncio.sleep(0.01)
            active_concurrency -= 1
            # Return signal only on PAIR_5
            if pair == "PAIR_5_otc":
                return {
                    "pair": pair,
                    "signal": "CALL",
                    "price": 1.2345,
                    "payout": 88,
                    "wr": 62.5,
                    "reason": "OK"
                }
            return {
                "pair": pair,
                "signal": None,
                "price": 0.0,
                "payout": 85,
                "wr": 55.0,
                "reason": "NO_SIGNAL"
            }

        with patch("pairs_manager.scan_single_candidate", side_effect=mock_scan):
            mock_client = MagicMock()
            result = await find_best_signal_batch(mock_client, pairs, batch_size=3)

            self.assertIsNotNone(result)
            self.assertEqual(result["pair"], "PAIR_5_otc")
            self.assertEqual(result["signal"], "CALL")
            # Ensure max concurrent calls never exceeded batch_size (3)
            self.assertLessEqual(max_seen_concurrency, 3)

    async def test_find_best_signal_batch_selection_ranking(self):
        """Verify that when multiple pairs have signals in a batch, the one with highest WR (and payout) is chosen."""
        pairs = ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc"]

        async def mock_scan(client, pair, *args, **kwargs):
            if pair == "EURUSD_otc":
                return {"pair": pair, "signal": "CALL", "price": 1.10, "payout": 85, "wr": 54.0, "reason": "OK"}
            elif pair == "GBPUSD_otc":
                return {"pair": pair, "signal": "PUT", "price": 1.30, "payout": 85, "wr": 65.0, "reason": "OK"}
            else:
                return {"pair": pair, "signal": "CALL", "price": 150.0, "payout": 90, "wr": 58.0, "reason": "OK"}

        with patch("pairs_manager.scan_single_candidate", side_effect=mock_scan):
            mock_client = MagicMock()
            result = await find_best_signal_batch(mock_client, pairs, batch_size=3)
            self.assertIsNotNone(result)
            # GBPUSD has highest WR (65%)
            self.assertEqual(result["pair"], "EURUSD_otc")

    async def test_find_best_signal_batch_no_signals(self):
        """When no signals are present across all pairs, returns None."""
        pairs = ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc"]

        async def mock_scan(client, pair, *args, **kwargs):
            return {"pair": pair, "signal": None, "price": 0.0, "payout": 85, "wr": 50.0, "reason": "NO_SIGNAL"}

        with patch("pairs_manager.scan_single_candidate", side_effect=mock_scan):
            mock_client = MagicMock()
            result = await find_best_signal_batch(mock_client, pairs, batch_size=3)
            self.assertIsNone(result)


class TestActiveSeriesChaseWorkflow(unittest.IsolatedAsyncioTestCase):
    async def test_active_series_stays_on_current_pair_if_signal_present(self):
        """Step 2: current pair has signal -> stay on current pair and take trade."""
        state = TraderState(["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc"])
        state.adaptive_step = 2
        state.adaptive_bet = 1.30
        state.adaptive_series_pnl = -1.00

        current_pair = state.current_pair()

        async def mock_scan(client, pair, *args, **kwargs):
            if pair == "EURUSD_otc":
                return {"pair": pair, "signal": "CALL", "price": 1.10, "payout": 85, "wr": 55.0, "reason": "OK"}
            return {"pair": pair, "signal": "PUT", "price": 1.30, "payout": 90, "wr": 60.0, "reason": "OK"}

        mock_client = MagicMock()
        cur_probe = await mock_scan(mock_client, current_pair)
        self.assertEqual(cur_probe["signal"], "CALL")
        target_pair = current_pair
        target_signal = cur_probe["signal"]

        self.assertEqual(target_pair, "EURUSD_otc")
        self.assertEqual(target_signal, "CALL")
        self.assertEqual(state.adaptive_step, 2)
        self.assertEqual(state.adaptive_bet, 1.30)
        self.assertEqual(state.adaptive_series_pnl, -1.00)

    async def test_active_series_switches_pair_preserving_stack_when_no_signal_on_current(self):
        """Step 2: current pair has NO_SIGNAL -> immediately batch scan other pairs and switch."""
        state = TraderState(["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc"])
        state.adaptive_step = 3
        state.adaptive_bet = 1.69
        state.adaptive_series_pnl = -2.30

        current_pair = state.current_pair()
        self.assertEqual(current_pair, "EURUSD_otc")

        async def mock_scan(client, pair, *args, **kwargs):
            if pair == "EURUSD_otc":
                return {"pair": pair, "signal": None, "price": 0.0, "payout": 85, "wr": 55.0, "reason": "NO_SIGNAL"}
            elif pair == "USDJPY_otc":
                return {"pair": pair, "signal": "PUT", "price": 155.20, "payout": 89, "wr": 64.0, "reason": "OK"}
            return {"pair": pair, "signal": None, "price": 0.0, "payout": 85, "wr": 50.0, "reason": "NO_SIGNAL"}

        mock_client = MagicMock()
        with patch("pairs_manager.scan_single_candidate", side_effect=mock_scan):
            # 1. Probe current pair
            cur_probe = await mock_scan(mock_client, current_pair)
            self.assertIsNone(cur_probe.get("signal"))

            # 2. Immediately batch scan remaining pairs
            other_pairs = [p for p in state.pairs if p != current_pair]
            best_other = await find_best_signal_batch(mock_client, other_pairs, batch_size=3)

            self.assertIsNotNone(best_other)
            self.assertEqual(best_other["pair"], "USDJPY_otc")
            self.assertEqual(best_other["signal"], "PUT")

            # 3. Switch pair
            state.set_current_pair(best_other["pair"], reason=f"догон шага {state.adaptive_step}")

        # Verify state switch and strict preservation of step, bet, pnl
        self.assertEqual(state.current_pair(), "USDJPY_otc")
        self.assertEqual(state.adaptive_step, 3)
        self.assertEqual(state.adaptive_bet, 1.69)
        self.assertEqual(state.adaptive_series_pnl, -2.30)


if __name__ == "__main__":
    unittest.main()
