import unittest
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient
from strava_mcp.web import Console, ORIGIN


class Web(unittest.IsolatedAsyncioTestCase):
    async def test_login(self):
        ui = Console(False)
        ui.launch = AsyncMock()
        async with AsyncClient(transport=ASGITransport(app=ui.app()), base_url=ORIGIN) as client:
            page = await client.get("/")
            self.assertIn("Connexion Strava", page.text)
            self.assertNotIn(ui.token, page.text)
            self.assertEqual((await client.post("/login")).status_code, 403)
            client.headers["authorization"] = "Bearer " + ui.token
            client.headers["origin"] = "https://example.org"
            self.assertEqual((await client.post("/login")).status_code, 403)
            client.headers["origin"] = ORIGIN
            with patch("strava_mcp.web.verify", return_value=True):
                self.assertEqual((await client.post("/login")).status_code, 200)
                self.assertEqual((await client.post("/verify")).status_code, 409)
                await ui.task
                self.assertEqual((await client.post("/status")).json()["state"], "connected")
                ui.launch.assert_awaited_once()
            with patch("strava_mcp.web.verify", return_value=False):
                await client.post("/verify")
                await ui.task
                self.assertEqual(ui.state, "unknown")

    async def test_browser(self):
        import asyncio
        import os
        import uvicorn
        from playwright.async_api import async_playwright
        ui = Console(False)
        ui.launch = AsyncMock()
        server = uvicorn.Server(uvicorn.Config(ui.app(), host="127.0.0.1", port=8765,
                                               access_log=False, log_level="error"))
        task = asyncio.create_task(server.serve())
        try:
            while not server.started:
                await asyncio.sleep(.05)
            with patch("strava_mcp.web.verify", return_value=True):
                pw = await async_playwright().start()
                self.addAsyncCleanup(pw.stop)
                browser = await pw.chromium.launch(executable_path=os.getenv("STRAVA_CHROMIUM"),
                                                   chromium_sandbox=True)
                page = await browser.new_page()
                await page.goto(ORIGIN + "/#" + ui.token)
                await page.click("#login", timeout=5000)
                await page.get_by_text("Session vérifiée", exact=False).wait_for(timeout=5000)
                ui.launch.assert_awaited_once()
                self.assertNotIn(ui.token, page.url)
                await browser.close()
        finally:
            server.should_exit = True
            await task
