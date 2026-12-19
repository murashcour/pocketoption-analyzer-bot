#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_web_panel.py: Unit tests for web_panel.py routes, HUD, logs, and configuration.
"""
import unittest
from aiohttp.test_utils import AioHTTPTestCase
import web_panel


class TestWebPanel(AioHTTPTestCase):
    async def get_application(self):
        return web_panel.make_app()

    async def test_index_route(self):
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        text = await resp.text()
        self.assertIn("PocketOption Bot Web Panel", text)
        self.assertIn("Просадка и автостоп", text)
        self.assertIn("Защитные счетчики рисков", text)
        self.assertIn("lbl-reset-bet-info", text)
        self.assertIn("Ввод результата сделки", text)
        self.assertIn("WIN (+)", text)
        self.assertIn("LOSS (-)", text)

    async def test_hud_route(self):
        resp = await self.client.get("/hud")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("balance", data)
        self.assertIn("global_consecutive_losses", data)
        self.assertIn("pair_consecutive_losses", data)
        self.assertIn("hud_age_sec", data)
        self.assertIn("series_status", data)
        self.assertIn("series_num", data)
        self.assertIn("last_signal", data)
        # Задача 1 & 2: Поля просадки, автостопа и сброса ставки
        self.assertIn("autostop_threshold_str", data)
        self.assertIn("autostop_triggered_now", data)
        self.assertIn("drawdown_mode", data)
        self.assertIn("reset_bet_after_losses_limit", data)

    async def test_logs_route(self):
        resp = await self.client.get("/api/logs?lines=10")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("html", data)
        self.assertIn("hud_html", data)
        # Убеждаемся, что в hud_html нет двойных переносов <br>\n
        self.assertNotIn("<br>\n", data["hud_html"])

    async def test_config_route(self):
        resp = await self.client.get("/api/config")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("strategy_mode", data)

    async def test_bot_pause_resume(self):
        resp = await self.client.post("/api/bot/pause")
        self.assertEqual(resp.status, 200)
        self.assertTrue(web_panel.PAUSE_FLAG.exists())

        resp2 = await self.client.post("/api/bot/resume")
        self.assertEqual(resp2.status, 200)
        self.assertFalse(web_panel.PAUSE_FLAG.exists())

    async def test_manual_status(self):
        resp = await self.client.get("/api/manual/status")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("is_running", data)
        self.assertIn("hud", data)
        self.assertIn("strategy", data["hud"])
        self.assertTrue(bool(data["hud"]["strategy"]))

    async def test_manual_action(self):
        # Тест отправки '+' (WIN)
        resp = await self.client.post("/api/manual/action", json={"action": "+"})
        self.assertEqual(resp.status, 200)
        d = await resp.json()
        self.assertTrue(d["success"])
        self.assertEqual(d["action"], "+")
        self.assertTrue(web_panel.MANUAL_ACTION_FILE.exists())
        self.assertEqual(web_panel.MANUAL_ACTION_FILE.read_text().strip(), "+")

        # Тест отправки '-' (LOSS)
        resp = await self.client.post("/api/manual/action", json={"action": "-"})
        self.assertEqual(resp.status, 200)
        d = await resp.json()
        self.assertTrue(d["success"])
        self.assertEqual(d["action"], "-")
        self.assertEqual(web_panel.MANUAL_ACTION_FILE.read_text().strip(), "-")

        # Тест отправки '0' (Возврат/пропуск)
        resp = await self.client.post("/api/manual/action", json={"action": "0"})
        self.assertEqual(resp.status, 200)
        d = await resp.json()
        self.assertTrue(d["success"])
        self.assertEqual(d["action"], "0")

        # Тест отправки 'q' (Выход)
        resp = await self.client.post("/api/manual/action", json={"action": "q"})
        self.assertEqual(resp.status, 200)
        d = await resp.json()
        self.assertTrue(d["success"])
        self.assertEqual(d["action"], "q")

        # Тест невалидной команды
        resp = await self.client.post("/api/manual/action", json={"action": "invalid"})
        self.assertEqual(resp.status, 400)
        d = await resp.json()
        self.assertFalse(d["success"])

        # Очистка
        web_panel.MANUAL_ACTION_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
