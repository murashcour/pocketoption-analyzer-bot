import unittest
from strategy_classic import (
    calc_adx_series,
    calc_adx,
    calc_cci_series,
    calc_cci,
    check_divergence,
    analyze_1m,
    full_analysis_classic,
    backtest_classic,
)


def make_candle(o, h, l, c):
    return {"open": float(o), "high": float(h), "low": float(l), "close": float(c)}


class TestStrategyClassicFilters(unittest.TestCase):
    def setUp(self):
        self.candles = []
        base = 1.1000
        for i in range(60):
            delta = 0.0005 if i % 2 == 0 else -0.0003
            c = base + delta
            self.candles.append(make_candle(base, base + 0.0008, base - 0.0008, c))
            base = c

    def test_adx_calculation(self):
        adx_val = calc_adx(self.candles, 14)
        self.assertIsNotNone(adx_val)
        self.assertIsInstance(adx_val, float)
        self.assertGreaterEqual(adx_val, 0.0)
        self.assertLessEqual(adx_val, 100.0)

    def test_cci_calculation(self):
        cci_val = calc_cci(self.candles, 14)
        self.assertIsNotNone(cci_val)
        self.assertIsInstance(cci_val, float)

    def test_adx_trend_filter_cancels_signal(self):
        from unittest.mock import patch
        cfg = {
            "min_confirmations": 2,
            "rsi_bull_min": 50,
            "rsi_bear_max": 50,
            "sr_lookback": 0,
            "atr_min_percent": 0.001,
            "classic_adx_filter_enabled": True,
            "classic_adx_max": 10.0,
            "classic_divergence_filter_enabled": False,
        }
        with patch("strategy_classic.analyze_1m", return_value="CALL"):
            sig, p, reason = full_analysis_classic(self.candles, cfg=cfg)
            self.assertEqual(reason, "ADX_TREND")
            self.assertIsNone(sig)

    def test_divergence_filter_blocks_without_confirmation(self):
        from unittest.mock import patch
        cfg = {
            "min_confirmations": 2,
            "rsi_bull_min": 50,
            "rsi_bear_max": 50,
            "sr_lookback": 0,
            "atr_min_percent": 0.001,
            "classic_adx_filter_enabled": False,
            "classic_divergence_filter_enabled": True,
            "classic_divergence_lookback": 15,
        }
        with patch("strategy_classic.analyze_1m", return_value="CALL"), \
             patch("strategy_classic.check_divergence", return_value=(False, "нет бычьей дивергенции")):
            sig, p, reason = full_analysis_classic(self.candles, cfg=cfg)
            self.assertEqual(reason, "NO_DIVERGENCE")
            self.assertIsNone(sig)

    def test_backtest_classic_with_new_filters(self):
        wins, losses = backtest_classic(self.candles)
        self.assertIsInstance(wins, int)
        self.assertIsInstance(losses, int)


if __name__ == "__main__":
    unittest.main()
