#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for EV-filter (Expected Value) and 6-pair pool filling in pairs_manager.py."""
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
        self.assertLess(ev_gbpaud, 0.01)
        self.assertLess(ev_gbpaud, 0.0)

        # USDCHF (payout 61%, WR 54%)
        ev_usdchf = calc_ev(54.0, 61.0)
        self.assertLess(ev_usdchf, 0.01)

    def test_filter_pairs_by_stats_with_ev_and_min_total(self):
        """Проверка: если одобренных пар >= 6 (target_pool_size), в пул попадают только лучшие одобренные пары."""
        # 6 одобренных пар с высоким EV (EV >= +0.01) и total >= 5
        pairs = [
            "GOOD_EV_1", "GOOD_EV_2", "GOOD_EV_3", "GOOD_EV_4", "GOOD_EV_5", "GOOD_EV_6",
            "LOW_PAYOUT_BAD", "LOW_TRADES",
        ]
        payouts = {
            "GOOD_EV_1": 85.0,  # WR 60%, pay 85% -> EV = 0.60*0.85 - 0.40 = +0.11 >= 0.01
            "GOOD_EV_2": 80.0,  # WR 65%, pay 80% -> EV = 0.65*0.80 - 0.35 = +0.17 >= 0.01
            "GOOD_EV_3": 85.0,  # WR 58%, pay 85% -> EV = 0.58*0.85 - 0.42 = +0.073 >= 0.01
            "GOOD_EV_4": 88.0,  # WR 56%, pay 88% -> EV = 0.56*0.88 - 0.44 = +0.0528 >= 0.01
            "GOOD_EV_5": 92.0,  # WR 55%, pay 92% -> EV = 0.55*0.92 - 0.45 = +0.056 >= 0.01
            "GOOD_EV_6": 85.0,  # WR 55%, pay 85% -> EV = 0.55*0.85 - 0.45 = +0.0175 >= 0.01
            "LOW_PAYOUT_BAD": 20.0,  # WR 52%, pay 20% -> EV = -0.376 < 0.01
            "LOW_TRADES": 90.0,      # WR 80%, pay 90%, но total = 3 (< 5)
        }

        mock_details = {
            "GOOD_EV_1": {"winrate": 60.0, "total": 20},
            "GOOD_EV_2": {"winrate": 65.0, "total": 15},
            "GOOD_EV_3": {"winrate": 58.0, "total": 18},
            "GOOD_EV_4": {"winrate": 56.0, "total": 12},
            "GOOD_EV_5": {"winrate": 55.0, "total": 10},
            "GOOD_EV_6": {"winrate": 55.0, "total": 14},
            "LOW_PAYOUT_BAD": {"winrate": 52.0, "total": 15},
            "LOW_TRADES": {"winrate": 80.0, "total": 3},
        }

        with patch("pairs_manager.get_pair_stat_details", side_effect=lambda p: mock_details.get(p, {})),              patch("pairs_manager._get_all_cached_stats", return_value={p: d["winrate"] for p, d in mock_details.items()}):

            filtered = _filter_pairs_by_stats(pairs, min_winrate=50.0, payouts=payouts)
            self.assertEqual(len(filtered), 6)
            for i in range(1, 7):
                self.assertIn(f"GOOD_EV_{i}", filtered)
            self.assertNotIn("LOW_PAYOUT_BAD", filtered)
            self.assertNotIn("LOW_TRADES", filtered)

    def test_filter_pairs_always_fills_to_target_pool_size_when_fewer_than_6_accepted(self):
        """
        Проверка правила 'всегда 6 пар': если порог EV прошло только 2 пары,
        пул всегда добирается до 6 пар лучшими оставшимися по рангу EV.
        """
        pairs = ["EURJPY", "USDVND", "PAIR_RANK_3", "PAIR_RANK_4", "PAIR_RANK_5", "PAIR_RANK_6", "PAIR_RANK_7", "PAIR_BAD_WR"]
        payouts = {
            "EURJPY": 92.0,      # WR 62.5% -> EV = +0.200 >= 0.01 (accepted #1)
            "USDVND": 85.0,      # WR 56.0% -> EV = +0.036 >= 0.01 (accepted #2)
            "PAIR_RANK_3": 88.0, # WR 53.0% -> EV = 0.53*0.88 - 0.47 = -0.0036 (fallback #1)
            "PAIR_RANK_4": 85.0, # WR 53.0% -> EV = 0.53*0.85 - 0.47 = -0.0195 (fallback #2)
            "PAIR_RANK_5": 85.0, # WR 52.0% -> EV = 0.52*0.85 - 0.48 = -0.0380 (fallback #3)
            "PAIR_RANK_6": 90.0, # WR 50.0% -> EV = 0.50*0.90 - 0.50 = -0.0500 (fallback #4)
            "PAIR_RANK_7": 80.0, # WR 50.0% -> EV = 0.50*0.80 - 0.50 = -0.1000 (не вошла в топ-6)
            "PAIR_BAD_WR": 90.0, # WR 45.0% (< 50%)
        }

        mock_details = {
            "EURJPY": {"winrate": 62.5, "total": 20},
            "USDVND": {"winrate": 56.0, "total": 15},
            "PAIR_RANK_3": {"winrate": 53.0, "total": 15},
            "PAIR_RANK_4": {"winrate": 53.0, "total": 15},
            "PAIR_RANK_5": {"winrate": 52.0, "total": 15},
            "PAIR_RANK_6": {"winrate": 50.0, "total": 15},
            "PAIR_RANK_7": {"winrate": 50.0, "total": 15},
            "PAIR_BAD_WR": {"winrate": 45.0, "total": 15},
        }

        with patch("pairs_manager.get_pair_stat_details", side_effect=lambda p: mock_details.get(p, {})),              patch("pairs_manager._get_all_cached_stats", return_value={p: d["winrate"] for p, d in mock_details.items()}):

            filtered = _filter_pairs_by_stats(pairs, min_winrate=50.0, payouts=payouts)
            self.assertEqual(len(filtered), 6)
            # Первые две — строго принятые
            self.assertEqual(filtered[0], "EURJPY")
            self.assertEqual(filtered[1], "USDVND")
            # Остальные 4 дозаполнены по убыванию EV ранга
            self.assertEqual(filtered[2], "PAIR_RANK_3")
            self.assertEqual(filtered[3], "PAIR_RANK_4")
            self.assertEqual(filtered[4], "PAIR_RANK_5")
            self.assertEqual(filtered[5], "PAIR_RANK_6")
            self.assertNotIn("PAIR_RANK_7", filtered)
            self.assertNotIn("PAIR_BAD_WR", filtered)

    def test_filter_pairs_all_below_threshold_returns_top_6_by_rank(self):
        """Проверка: если 0 пар прошли строгий порог EV >= 0.01, в пул отбираются 6 лучших пар по рангу EV."""
        pairs = [f"P_{i}" for i in range(10)]
        payouts = {f"P_{i}": 80.0 for i in range(10)}
        # Все с WR от 50% до 54% (EV < 0.01 при payout 80%)
        mock_details = {
            f"P_{i}": {"winrate": 50.0 + (i * 0.4), "total": 10} for i in range(10)
        }

        with patch("pairs_manager.get_pair_stat_details", side_effect=lambda p: mock_details.get(p, {})),              patch("pairs_manager._get_all_cached_stats", return_value={p: d["winrate"] for p, d in mock_details.items()}):

            filtered = _filter_pairs_by_stats(pairs, min_winrate=50.0, payouts=payouts)
            self.assertEqual(len(filtered), 6)
            # Должны быть выбраны 6 пар с наивысшим WR/EV: P_9, P_8, P_7, P_6, P_5, P_4
            expected_top = ["P_9", "P_8", "P_7", "P_6", "P_5", "P_4"]
            self.assertEqual(filtered, expected_top)

    async def test_scan_single_candidate_allows_fallback_pair(self):
        """Проверка: scan_single_candidate позволяет паре из fallback (с EV = -0.04) анализироваться стратегией."""
        mock_client = MagicMock()

        with patch("pairs_manager.check_payout", AsyncMock(return_value=92.0)),              patch("pairs_manager.get_payout_range", return_value=(80.0, 95.0)),              patch("pairs_manager.get_pair_stat_details", return_value={"winrate": 50.0, "total": 25}),              patch("pairs_manager.get_pair_winrate", return_value=50.0),              patch("strategy_orchestrator.full_analysis", AsyncMock(return_value=("CALL", 1.2345, "OK"))):

            # EURCHF: WR 50%, payout 92% -> EV = -0.04. Так как -0.04 >= -0.10, она не блокируется
            res = await scan_single_candidate(mock_client, "EURCHF_otc")
            self.assertEqual(res["signal"], "CALL")
            self.assertEqual(res["reason"], "OK")

    async def test_scan_single_candidate_catastrophic_ev_guard(self):
        """Проверка: scan_single_candidate блокирует пару, если payout упал и EV стал катастрофически отрицательным (< -0.10)."""
        mock_client = MagicMock()

        with patch("pairs_manager.check_payout", AsyncMock(return_value=20.0)),              patch("pairs_manager.get_payout_range", return_value=(10.0, 95.0)),              patch("pairs_manager.get_pair_stat_details", return_value={"winrate": 50.0, "total": 25}),              patch("pairs_manager.get_pair_winrate", return_value=50.0):

            # EV = 0.50 * 0.20 - 0.50 = -0.40 < -0.10
            res = await scan_single_candidate(mock_client, "EURUSD_otc")
            self.assertEqual(res["reason"], "LOW_EV")
            self.assertIsNone(res["signal"])


if __name__ == "__main__":
    unittest.main()
