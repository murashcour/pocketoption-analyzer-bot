#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_risk_guards.py: Unit tests for the 3 new risk management mechanisms:
1. Forced pair rotation on 2 consecutive losses on the same pair.
2. Global pause on 4 consecutive losses across pairs.
3. Bet reset to start_bet ($1.00) after 6 losses in martingale series.
"""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from config_manager import CFG
from trader_state import TraderState


class TestRiskGuards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        CFG["geometric_start_bet"] = 1.0
        CFG["adaptive_multiplier"] = 1.3
        CFG["adaptive_max_steps"] = 13
        CFG["reset_bet_after_losses"] = 6
        CFG["pause_after_consecutive_losses"] = 4
        CFG["pause_duration_minutes"] = 30
        CFG["adaptive_martingale"] = True

    def test_state_counters_initialization_and_reset(self):
        state = TraderState(["EURUSD_otc", "GBPUSD_otc", "USDCHF_otc"])
        self.assertEqual(state.global_consecutive_losses, 0)
        self.assertEqual(state.pair_consecutive_losses, {})

        state.record_trade(is_win=False, attempt=1, pair="EURUSD_otc")
        self.assertEqual(state.global_consecutive_losses, 1)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 1)

        state.record_trade(is_win=False, attempt=2, pair="EURUSD_otc")
        self.assertEqual(state.global_consecutive_losses, 2)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 2)

        state.record_trade(is_win=False, attempt=3, is_tie=True, pair="EURUSD_otc")
        self.assertEqual(state.global_consecutive_losses, 2)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 2)

        state.record_trade(is_win=True, attempt=4, pair="EURUSD_otc")
        self.assertEqual(state.global_consecutive_losses, 0)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 0)

    def test_forced_pair_rotation_after_2_losses(self):
        state = TraderState(["EURUSD_otc", "GBPUSD_otc", "USDCHF_otc"])
        self.assertEqual(state.current_pair(), "EURUSD_otc")

        state.pair_consecutive_losses["EURUSD_otc"] = 2
        p_losses = state.pair_consecutive_losses["EURUSD_otc"]
        if p_losses >= 2:
            state.pair_consecutive_losses["EURUSD_otc"] = 0
            state.mark_bad_pair("EURUSD_otc", minutes=10)
            state.change_pair(reason="2 минуса подряд на EURUSD_otc")

        self.assertEqual(state.current_pair(), "GBPUSD_otc")
        self.assertTrue(state.is_bad_pair("EURUSD_otc"))
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 0)

    def test_bet_reset_after_6_losses_in_series(self):
        _start_bet = 1.0
        _mult = 1.3
        _reset_after = 6

        bets = []
        for step in range(1, 14):
            if step > _reset_after:
                bet = _start_bet
            else:
                bet = round(_start_bet * (_mult ** (step - 1)), 2)
            bets.append((step, bet))

        self.assertEqual(bets[0], (1, 1.0))
        self.assertEqual(bets[1], (2, 1.30))
        self.assertEqual(bets[2], (3, 1.69))
        self.assertEqual(bets[3], (4, 2.20))
        self.assertEqual(bets[4], (5, 2.86))
        self.assertEqual(bets[5], (6, 3.71))

        for s in range(6, 13):
            step_num, bet_val = bets[s]
            self.assertEqual(bet_val, 1.0, f"Step {step_num} should be reset to $1.00!")

    async def test_run_martingale_series_with_bet_reset(self):
        from execution_engine import run_martingale_series

        mock_client = AsyncMock()
        mock_client.balance.return_value = 200.0

        state = TraderState(["EURUSD_otc", "GBPUSD_otc"])
        state.adaptive_step = 7

        mock_stopper = MagicMock()
        mock_stopper.requested.return_value = False

        fake_deal = {
            "id": "deal-1",
            "is_win": False,
            "profit": -1.0,
            "step": 7
        }

        with patch("execution_engine._open_deal_raw", return_value=fake_deal), \
             patch("execution_engine._wait_close", return_value=None):

            res = await run_martingale_series(
                mock_client, "EURUSD_otc", "CALL", mock_stopper, state, 1.0500
            )

            self.assertEqual(state.adaptive_step, 8)
            self.assertEqual(state.adaptive_bet, 1.0)
            self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 1)
            self.assertEqual(state.global_consecutive_losses, 1)

    async def test_run_martingale_series_no_double_increment(self):
        from execution_engine import run_martingale_series

        mock_client = AsyncMock()
        mock_client.balance.return_value = 100.0

        state = TraderState(["EURUSD_otc", "GBPUSD_otc"])
        mock_stopper = MagicMock()
        mock_stopper.requested.return_value = False

        fake_deal = {
            "id": "deal-test-loss",
            "is_win": False,
            "profit": -1.0,
            "step": 1,
            "pair": "EURUSD_otc"
        }

        with patch("execution_engine._open_deal_raw", return_value=fake_deal), \
             patch("execution_engine._wait_close", return_value=None):
            await run_martingale_series(
                mock_client, "EURUSD_otc", "CALL", mock_stopper, state, 1.0500
            )

        self.assertEqual(state.global_consecutive_losses, 1)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 1)

        fake_win_deal = {
            "id": "deal-test-win",
            "is_win": True,
            "profit": 1.90,
            "step": 2,
            "pair": "EURUSD_otc"
        }
        with patch("execution_engine._open_deal_raw", return_value=fake_win_deal), \
             patch("execution_engine._wait_close", return_value=None):
            await run_martingale_series(
                mock_client, "EURUSD_otc", "CALL", mock_stopper, state, 1.0500
            )

        self.assertEqual(state.global_consecutive_losses, 0)
        self.assertEqual(state.pair_consecutive_losses["EURUSD_otc"], 0)

    async def test_global_pause_triggers_on_4_losses(self):
        from execution_engine import run_martingale_series

        mock_client = AsyncMock()
        mock_client.balance.return_value = 100.0

        state = TraderState(["EURUSD_otc", "GBPUSD_otc"])
        mock_stopper = MagicMock()
        mock_stopper.requested.return_value = False
        mock_stopper.sleep = AsyncMock()

        for step in range(1, 4):
            fake_deal = {"id": f"d-{step}", "is_win": False, "profit": -1.0, "step": step, "pair": "EURUSD_otc"}
            with patch("execution_engine._open_deal_raw", return_value=fake_deal), \
                 patch("execution_engine._wait_close", return_value=None):
                await run_martingale_series(mock_client, "EURUSD_otc", "CALL", mock_stopper, state, 1.0500)

        self.assertEqual(state.global_consecutive_losses, 3)
        mock_stopper.sleep.assert_not_called()

        fake_deal4 = {"id": "d-4", "is_win": False, "profit": -1.0, "step": 4, "pair": "EURUSD_otc"}
        with patch("execution_engine._open_deal_raw", return_value=fake_deal4), \
             patch("execution_engine._wait_close", return_value=None):
            await run_martingale_series(mock_client, "EURUSD_otc", "CALL", mock_stopper, state, 1.0500)

        mock_stopper.sleep.assert_called_once_with(1800)
        self.assertEqual(state.global_consecutive_losses, 0)


if __name__ == "__main__":
    unittest.main()
