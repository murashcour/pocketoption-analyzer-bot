#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for EV-filter (Expected Value) in pairs_manager.py."""
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pairs_manager import (
    calc_ev,
    _filter_pairs_by_stats,
    get_pair_stat_details,
    scan_single_candidate,
)


class TestEVFilter(unittest.IsolatedAsyncioTestCase):
    def test_calc_ev_formula(self):
        """Проверка формулы EV: EV = (WR/100)*(payout/100) - (1 - WR/100)."""
        # AUDJPY (82, EV +0.56)
        ev_audjpy = calc_ev(85.7, 82.0)
        self.assertAlmostEqual(ev_audjpy, 0.56, delta=0.01)

        # USDJPY (55, EV +0.16)
        ev_usdjpy = calc_ev(74.8, 55.0)
        self.assertAlmostEqual(ev_usdjpy, 0.16, delta=0.01)

        # EURJPY (44, EV +0.15)
        ev_eurjpy = calc_ev(79.9, 44.0)
        self.assertAlmostEqual(ev_eurjpy, 0.15, delta=0.01)

        # AUDUSD (70, EV +0.21)
        ev_audusd = calc_ev(71.2, 70.0)
        self.assertAlmostEqual(ev_audusd, 0.21, delta=0.01)

        # Невыгодные пары с низким payout / низким WR:
        # GBPAUD (payout 20%, WR 52%)
        ev_gbpaud = calc_ev(52.0, 20.0)
        self.assertLess(ev_gbpaud, 0.05)
        self.assertLess(ev_gbpaud, 0.0)

        # USDCHF (payout 61%, WR 54%)
        ev_usdchf = calc_ev(54.0, 61.0)
        self.assertLess(ev_usdchf, 0.05)

    def test_filter_pairs_by_stats_with_ev_and_min_total(self):
        """Проверка фильтрации пула пар по EV >= 0.05 и total >= 5."""
        pairs = ["GOOD_HIGH_EV_1", "GOOD_HIGH_EV_2", "LOW_PAYOUT_BAD", "LOW_TRADES"]
        payouts = {
            "GOOD_HIGH_EV_1": 85.0,   # WR 60%, pay 85% -> EV = 0.60*0.85 - 0.40 = +0.11 >= 0.05
            "GOOD_HIGH_EV_2": 80.0,   # WR 65%, pay 80% -> EV = 0.65*0.80 - 0.35 = +0.17 >= 0.05
            "LOW_PAYOUT_BAD": 20.0,   # WR 52%, pay 20% -> EV = 0.52*0.20 - 0.48 = -0.376 < 0.05
            "LOW_TRADES": 90.0,       # WR 80%, pay 90%, но total = 3 (< 5)
        }

        mock_details = {
            "GOOD_HIGH_EV_1": {"winrate": 60.0, "total": 20},
            "GOOD_HIGH_EV_2": {"winrate": 65.0, "total": 15},
            "LOW_PAYOUT_BAD": {"winrate": 52.0, "total": 15},
            "LOW_TRADES": {"winrate": 80.0, "total": 3},  # < 5 сделок
        }

        with patch("pairs_manager.get_pair_stat_details", side_effect=lambda p: mock_details.get(p, {})),              patch("pairs_manager._get_all_cached_stats", return_value={"GOOD_HIGH_EV_1": 60.0, "GOOD_HIGH_EV_2": 65.0, "LOW_PAYOUT_BAD": 52.0, "LOW_TRADES": 80.0}):

            filtered = _filter_pairs_by_stats(pairs, min_winrate=50.0, payouts=payouts)
            self.assertIn("GOOD_HIGH_EV_1", filtered)
            self.assertIn("GOOD_HIGH_EV_2", filtered)
            self.assertNotIn("LOW_PAYOUT_BAD", filtered)
            self.assertNotIn("LOW_TRADES", filtered)

    def test_filter_pairs_fallback_when_zero_pass(self):
        """Проверка fallback: если 0 пар прошли EV-порог, fallback гарантирует возврат лучших пар."""
        pairs = ["PAIR_A", "PAIR_B"]
        payouts = {"PAIR_A": 20.0, "PAIR_B": 25.0}

        mock_details = {
            "PAIR_A": {"winrate": 52.0, "total": 10},
            "PAIR_B": {"winrate": 51.0, "total": 10},
        }

        with patch("pairs_manager.get_pair_stat_details", side_effect=lambda p: mock_details.get(p, {})),              patch("pairs_manager._get_all_cached_stats", return_value={"PAIR_A": 52.0, "PAIR_B": 51.0}):

            filtered = _filter_pairs_by_stats(pairs, min_winrate=50.0, payouts=payouts)
            self.assertGreaterEqual(len(filtered), 1)

    async def test_scan_single_candidate_ev_guard_on_the_fly(self):
        """Проверка: scan_single_candidate на лету отклоняет пару с reason='LOW_EV' при низком payout."""
        mock_client = MagicMock()

        with patch("pairs_manager.check_payout", AsyncMock(return_value=20.0)),              patch("pairs_manager.get_payout_range", return_value=(20.0, 95.0)),              patch("pairs_manager.get_pair_stat_details", return_value={"winrate": 52.0, "total": 25}),              patch("pairs_manager.get_pair_winrate", return_value=52.0):

            res = await scan_single_candidate(mock_client, "EURUSD_otc")
            self.assertEqual(res["reason"], "LOW_EV")
            self.assertIsNone(res["signal"])

    async def test_scan_single_candidate_accepts_good_ev(self):
        """Проверка: scan_single_candidate пропускает пару с хорошим EV >= 0.05."""
        mock_client = MagicMock()

        with patch("pairs_manager.check_payout", AsyncMock(return_value=85.0)),              patch("pairs_manager.get_payout_range", return_value=(20.0, 95.0)),              patch("pairs_manager.get_pair_stat_details", return_value={"winrate": 60.0, "total": 25}),              patch("pairs_manager.get_pair_winrate", return_value=60.0),              patch("strategy_orchestrator.full_analysis", AsyncMock(return_value=("CALL", 1.2345, "OK"))):

            res = await scan_single_candidate(mock_client, "EURUSD_otc")
            self.assertEqual(res["signal"], "CALL")
            self.assertEqual(res["reason"], "OK")


if __name__ == "__main__":
    unittest.main()
