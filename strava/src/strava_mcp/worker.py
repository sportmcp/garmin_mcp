"""Private, single-profile browser service for Dockerfile.strava only."""
import asyncio
import logging
import os
import secrets
import signal
import socket
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute

from starlette.websockets import WebSocketDisconnect

from . import (ActivityLimit, EditorError, Visibility, get_strava_activity, list_strava_activities,
               profile, session, update_strava_activity)
from .web import verify
from .training import recent_activities


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    activity_id: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    title: str | None = None
    description: str | None = None
    notes: str | None = None
    visibility: Visibility | None = None


class ActivityList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: ActivityLimit = 10


class Browser:
    def __init__(self, secret):
        if len(secret) < 32 or not secret.isascii() or not secret.isalnum():
            raise ValueError("Set STRAVA_SERVICE_TOKEN using openssl rand -hex 32")
        self.auth = ("Bearer " + secret).encode()
        self.port = self.task = self.ticket = None
        self.finish = asyncio.Event()
        self.state = "idle"

    def allowed(self, request):
        return secrets.compare_digest(request.headers.get("authorization", "").encode(), self.auth)

    async def start(self):
        # The only network listener is loopback inside the container. The
        # authenticated WebSocket below is its only externally reachable path.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = await asyncio.create_subprocess_exec(
            "xvfb-run", "-a", "-s", "-screen 0 1280x820x24 -nolisten tcp",
            "sh", "-ec", """
            x11vnc -localhost -no6 -rfbport "$1" -display "$DISPLAY" -nopw -forever -quiet -noclipboard &
            exec "$2" --user-data-dir="$3" --no-sandbox --no-first-run --disable-background-mode \
              --window-position=0,0 --window-size=1280,820 https://www.strava.com/login
            """, "strava", str(port), os.environ["STRAVA_CHROMIUM"], str(profile()),
            start_new_session=True, env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
                                         "LANG": "C.UTF-8"})
        try:
            for _ in range(100):
                await asyncio.sleep(.1)
                if proc.returncode is not None:
                    raise RuntimeError("Chromium failed to start")
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                except OSError:
                    continue
                writer.close()
                self.port = port
                self.state = "ready"
                break
            else:
                raise RuntimeError("Desktop not ready")
            for _ in range(1200):
                if proc.returncode not in (0, None):
                    raise RuntimeError("Browser stopped")
                if self.finish.is_set() or proc.returncode == 0:
                    return
                await asyncio.sleep(.5)
            raise TimeoutError()
        finally:
            self.port = None
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 5)
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    async def run(self, interactive):
        async with session.lock:
            try:
                await session.close()
                if interactive:
                    await self.start()
                self.state = "checking"
                self.state = "connected" if await verify(sandbox=False) else "unknown"
            except asyncio.TimeoutError:
                self.state = "expired"
            except Exception as exc:
                logging.error("Browser failed during %s (%s)", self.state, type(exc).__name__)
                self.state = "error"

    async def handle(self, request):
        if not self.allowed(request):
            return Response(status_code=403)
        action = request.path_params["action"]
        busy = self.task and not self.task.done()
        if action in ("status", "finish"):
            if not self.ticket or request.headers.get("x-login") != self.ticket:
                return Response(status_code=403)
            if action == "finish":
                self.finish.set()
            return JSONResponse({"state": self.state})
        if busy or session.lock.locked():
            return Response(status_code=409)
        if action in ("login", "verify"):
            self.finish.clear()
            self.ticket = secrets.token_hex(24)
            self.state = "starting"
            self.task = asyncio.create_task(self.run(action == "login"))
            return JSONResponse({"ticket": self.ticket})
        if action in ("training", "list_strava_activities"):
            try:
                if action == "list_strava_activities":
                    args = ActivityList.model_validate_json(await request.body())
                    return JSONResponse(await list_strava_activities(args.limit))
                return JSONResponse(await recent_activities((await request.json())["date"]))
            except EditorError as exc:
                return JSONResponse({"error": str(exc)}, status_code=502)
            except (KeyError, ValueError, TypeError):
                return Response(status_code=400)
        if action not in ("get_strava_activity", "update_strava_activity"):
            return Response(status_code=404)
        try:
            args = Changes.model_validate_json(await request.body())
        except ValidationError:
            return Response(status_code=400)
        try:
            if action == "get_strava_activity":
                result = await get_strava_activity(args.activity_id)
            else:
                result = await update_strava_activity(**args.model_dump())
            if result.get("unavailable_fields"):
                logging.warning("Strava unavailable fields: %s", result["unavailable_fields"])
            return JSONResponse(result)
        except EditorError as exc:
            logging.warning("Strava %s failed: %s", action, exc)
            return JSONResponse({"error": str(exc)}, status_code=502)
        except Exception as exc:
            logging.error("Strava operation failed (%s)", type(exc).__name__)
            return Response(status_code=502)

    async def bridge(self, ws):
        if not self.allowed(ws) or not self.port or ws.headers.get("x-login") != self.ticket:
            await ws.close(code=1008)
            return
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        await ws.accept()

        async def inbound():
            while True:
                writer.write(await ws.receive_bytes())
                await writer.drain()

        async def outbound():
            while chunk := await reader.read(65536):
                await ws.send_bytes(chunk)

        tasks = [asyncio.create_task(fn()) for fn in (inbound, outbound)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await ws.close()

    @asynccontextmanager
    async def lifespan(self, app):
        try:
            yield
        finally:
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            await session.close()

    def app(self):
        return Starlette(lifespan=self.lifespan, routes=[
            Route("/healthz", lambda request: Response("ok")),
            Route("/{action}", self.handle, methods=["POST"]),
            WebSocketRoute("/socket", self.bridge),
        ])


if __name__ == "__main__":
    if os.getuid() != 10002 or Path("/data").exists() or not Path("/profile").is_dir():
        raise SystemExit("Run only inside the dedicated Strava container")
    service = Browser(os.environ.pop("STRAVA_SERVICE_TOKEN", ""))
    session.sandbox = False
    uvicorn.run(service.app(), host="0.0.0.0", port=8090, proxy_headers=False, access_log=False)
