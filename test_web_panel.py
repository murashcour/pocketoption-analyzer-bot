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

    async def test_hud_route(self):
        resp = await self.client.get("/hud")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("balance", data)
        self.assertIn("global_consecutive_losses", data)
        self.assertIn("pair_consecutive_losses", data)

    async def test_logs_route(self):
        resp = await self.client.get("/api/logs?lines=10")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertIn("html", data)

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


if __name__ == "__main__":
    unittest.main()
