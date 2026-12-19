#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_betting_modes.py: Unit tests for the 3 money management betting modes:
1. Догон на компенсацию (compensation / adaptive ladder)
2. Мартингейл (martingale / classic geometric progression)
3. Фикса (flat / fixed stake)
across analyzer_manual.py, execution_engine.py, and web_panel.py.
"""
import unittest
from aiohttp.test_utils import AioHTTPTestCase
import analyzer_manual
import execution_engine
import web_panel


class TestBettingModesLogic(unittest.TestCase):
    def test_compensation_mode_analyzer(self):
        """Тест режима 'Догон на компенсацию' в analyzer_manual.py."""
        state = analyzer_manual.ManualTraderState(
            geometric_start_bet=1.0,
            adaptive_multiplier=1.3,
            adaptive_max_steps=10,
            adaptive_profit_threshold=5.0,  # чтобы серия не сбрасывалась при первом выигрыше
            bet_mode="compensation"
        )
        self.assertEqual(state.bet_mode, "compensation")
        self.assertIn("Догон на компенсацию", state.get_bet_mode_label())

        # Начальная ставка (шаг 1)
        self.assertEqual(state.cur_step, 1)
        self.assertEqual(state.get_bet(), 1.0)

        # 1-й минус -> переход на шаг 2
        state.on_loss()
        self.assertEqual(state.cur_step, 2)
        self.assertAlmostEqual(state.get_bet(), 1.3, places=2)

        # 2-й минус -> переход на шаг 3
        state.on_loss()
        self.assertEqual(state.cur_step, 3)
        self.assertAlmostEqual(state.get_bet(), 1.69, places=2)

        # Плюс в режиме компенсации при PnL < threshold -> откат на 1 шаг назад (шаг 2), а не сброс в 1!
        profit, series_reset = state.on_win(80.0)
        self.assertFalse(series_reset)
        self.assertEqual(state.cur_step, 2)

        # Если серия доходит до max_steps и ловит минус -> сброс серии в шаг 1
        state.cur_step = 10
        loss, failed = state.on_loss()
        self.assertTrue(failed)
        self.assertEqual(state.cur_step, 1)

    def test_martingale_mode_analyzer(self):
        """Тест классического режима 'Мартингейл' в analyzer_manual.py."""
        state = analyzer_manual.ManualTraderState(
            geometric_start_bet=1.0,
            martingale_multiplier=2.0,
            martingale_steps_count=5,
            bet_mode="martingale"
        )
        self.assertEqual(state.bet_mode, "martingale")
        self.assertIn("Мартингейл", state.get_bet_mode_label())

        # Проверка ставок по шагам: 1, 2, 4, 8, 16
        state.cur_step = 1
        self.assertEqual(state.get_bet(), 1.0)
        state.cur_step = 2
        self.assertEqual(state.get_bet(), 2.0)
        state.cur_step = 3
        self.assertEqual(state.get_bet(), 4.0)
        state.cur_step = 4
        self.assertEqual(state.get_bet(), 8.0)
        state.cur_step = 5
        self.assertEqual(state.get_bet(), 16.0)

        # Поведение on_win: в классическом мартингейле ЛЮБОЙ WIN сбрасывает в шаг 1
        state.cur_step = 4
        profit, series_reset = state.on_win(85.0)
        self.assertTrue(series_reset)
        self.assertEqual(state.cur_step, 1)

        # Поведение on_loss: шаг увеличивается на 1 до max_steps, затем сброс
        state.cur_step = 1
        state.on_loss()
        self.assertEqual(state.cur_step, 2)

        state.cur_step = 5
        loss, failed = state.on_loss()
        self.assertTrue(failed)
        self.assertEqual(state.cur_step, 1)

    def test_flat_mode_analyzer(self):
        """Тест режима 'Фикса' в analyzer_manual.py."""
        state = analyzer_manual.ManualTraderState(
            geometric_start_bet=5.0,
            bet_mode="flat"
        )
        self.assertEqual(state.bet_mode, "flat")
        self.assertIn("Фикса", state.get_bet_mode_label())

        # Ставка всегда фиксированная
        self.assertEqual(state.get_bet(), 5.0)

        # Минус не увеличивает шаг
        state.on_loss()
        self.assertEqual(state.cur_step, 1)
        self.assertEqual(state.get_bet(), 5.0)

        # Плюс также оставляет шаг 1
        profit, series_reset = state.on_win(80.0)
        self.assertTrue(series_reset)
        self.assertEqual(state.cur_step, 1)
        self.assertEqual(state.get_bet(), 5.0)

    def test_execution_engine_modes(self):
        """Тест функции get_martingale_steps в execution_engine.py для всех 3 режимов."""
        # 1. Flat
        flat_steps = execution_engine.get_martingale_steps(start_bet=2.5, bet_mode="flat")
        self.assertEqual(flat_steps, [2.5])

        # 2. Martingale
        mart_steps = execution_engine.get_martingale_steps(start_bet=1.0, multiplier=2.0, max_steps=4, bet_mode="martingale")
        self.assertEqual(mart_steps, [1.0, 2.0, 4.0, 8.0])

        # 3. Compensation (adaptive)
        comp_steps = execution_engine.get_martingale_steps(start_bet=1.0, multiplier=1.3, max_steps=4, bet_mode="compensation")
        self.assertEqual(len(comp_steps), 4)
        self.assertEqual(comp_steps[0], 1.0)
        self.assertAlmostEqual(comp_steps[1], 1.3, places=2)
        self.assertAlmostEqual(comp_steps[2], 1.69, places=2)


class TestWebPanelBettingModes(AioHTTPTestCase):
    async def get_application(self):
        return web_panel.make_app()

    async def test_ui_contains_bet_mode_elements(self):
        """Проверка наличия элементов выбора режима в HTML интерфейсе."""
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        html = await resp.text()
        # Проверяем элементы в Настройках (Tab 3)
        self.assertIn("cfg-bet-mode", html)
        self.assertIn("grp-cfg-mult", html)
        self.assertIn("grp-cfg-max-steps", html)
        self.assertIn("Догон на компенсацию", html)
        self.assertIn("Мартингейл", html)
        self.assertIn("Фикса", html)

        # Проверяем элементы в Ручном анализаторе (Tab 4)
        self.assertIn("manual-bet-mode-select", html)
        self.assertIn("m-val-bet-mode", html)
        self.assertIn("manual-start-bet-input", html)
        self.assertIn("manual-mult-input", html)
        self.assertIn("manual-steps-input", html)

    async def test_manual_status_returns_bet_mode(self):
        """Проверка, что /api/manual/status отдает bet_mode и bet_mode_label."""
        resp = await self.client.get("/api/manual/status")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("hud", data)
        self.assertIn("bet_mode_label", data["hud"])
        self.assertTrue(bool(data["hud"]["bet_mode_label"]))


if __name__ == "__main__":
    unittest.main()
