"""Loopback-only, single-user Strava sign-in console."""
import argparse
import asyncio
import os
import secrets
import shlex
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import uvicorn
from playwright.async_api import async_playwright
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import BASE, Session, profile

HOST = "127.0.0.1:8765"
ORIGIN = "http://" + HOST
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; "
           "connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"}


async def verify(*, sandbox=True):
    browser = Session(sandbox=sandbox)
    try:
        async with browser.page() as page:
            response = await page.goto(BASE + "/settings/profile", wait_until="domcontentloaded")
            url = urlsplit(page.url)
            return bool(response and response.ok and url.scheme == "https"
                        and url.netloc == "www.strava.com"
                        and url.path.rstrip("/") == "/settings/profile"
                        and not await page.locator('input[type=password]').count())
    finally:
        await browser.close()


class Console:
    def __init__(self, remote):
        self.remote = remote
        self.token = secrets.token_urlsafe(32)
        self.state = "idle"
        self.password = None
        self.task = None

    async def launch(self):
        async with async_playwright() as pw:
            binary = os.getenv("STRAVA_CHROMIUM") or pw.chromium.executable_path
        args = [binary, f"--user-data-dir={profile()}", "--no-first-run",
                "--disable-background-mode", BASE + "/login"]
        with TemporaryDirectory() as tmp:
            if self.remote:
                self.password = secrets.token_hex(12)
                password_file = Path(tmp) / "password"
                password_file.write_text(self.password)
                args = ["xpra", "start", "--daemon=no", "--html=on",
                        f"--bind-tcp=127.0.0.1:8766,auth=file:filename={password_file}",
                        "--clipboard=no", "--file-transfer=no", "--printing=no",
                        "--exit-with-children=yes", "--start-child=" + shlex.join(args)]
            proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL)
            try:
                self.state = "login"
                code = await asyncio.wait_for(proc.wait(), 600)
                if code:
                    raise RuntimeError("Browser exited")
            finally:
                self.password = None
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 8)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()

    async def run(self, interactive):
        try:
            if interactive:
                await self.launch()
            self.state = "checking"
            self.state = "connected" if await verify() else "unknown"
        except asyncio.TimeoutError:
            self.state = "expired"
        except Exception:
            self.state = "error"
        finally:
            self.password = None

    async def handle(self, request):
        if request.headers.get("host") != HOST:
            return Response(status_code=403)
        if request.url.path == "/":
            return HTMLResponse(Path(__file__).with_name("login.html").read_text(), headers=HEADERS)
        if (request.headers.get("origin") != ORIGIN or not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), ("Bearer " + self.token).encode())):
            return Response(status_code=403)
        if request.url.path != "/status":
            if self.task and not self.task.done():
                return Response(status_code=409)
            self.state = "starting"
            self.task = asyncio.create_task(self.run(request.url.path == "/login"))
        return JSONResponse(dict(state=self.state, password=self.password, remote=self.remote),
                            headers=HEADERS)

    @asynccontextmanager
    async def lifespan(self, app):
        try:
            yield
        finally:
            if self.task and not self.task.done():
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)

    def app(self):
        return Starlette(lifespan=self.lifespan, routes=[Route("/", self.handle)] + [
            Route(path, self.handle, methods=["POST"]) for path in ("/login", "/verify", "/status")])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--remote", action="store_true", help="Show Chromium via Xpra HTML5")
    remote = parser.parse_args().remote
    if remote and not shutil.which("xpra"):
        parser.error("Install xpra and xpra-html5 on the host")
    console = Console(remote)
    print(f"URL privée : {ORIGIN}/#{console.token}", file=sys.stderr, flush=True)
    uvicorn.run(console.app(), host="127.0.0.1", port=8765, access_log=False, proxy_headers=False)
