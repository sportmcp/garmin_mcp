"""Single-owner Strava integration. Keep the remote desktop inside the container."""
import asyncio
import functools
import os
import signal
import socket
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from mcp.types import ToolAnnotations
from starlette.responses import Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from strava_mcp import get_strava_activity, update_strava_activity, profile, session
from strava_mcp.web import verify
from .security import token_digest
from .web import SESSION_COOKIE


def owner(user):
    return bool(user and user["id"] == 1 and user["is_admin"] and not user["must_change_password"])


def register(mcp, db, current_user_id):
    def restricted(fn):
        @functools.wraps(fn)
        async def call(**kwargs):
            uid = current_user_id()
            if uid != 1 or not owner(db.get_user(uid)):
                raise PermissionError("Strava is reserved for the original administrator")
            if session.lock.locked():
                raise RuntimeError("Strava is busy. Try again after login or the current operation.")
            return await fn(**kwargs)
        return call

    for fn in (get_strava_activity, update_strava_activity):
        read = fn is get_strava_activity
        mcp.add_tool(restricted(fn), annotations=ToolAnnotations(
            readOnlyHint=read, destructiveHint=not read, openWorldHint=True))


class Desktop:
    def __init__(self, web):
        self.web = web
        self.port = None
        self.task = None
        self.binding = None
        self.status = "Session non vérifiée."
        self.finish = asyncio.Event()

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
            exec "$2" --user-data-dir="$3" --no-first-run --disable-background-mode \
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
                break
            else:
                raise RuntimeError("Desktop not ready")
            for _ in range(1200):
                if self.finish.is_set() or proc.returncode is not None:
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
                self.status = "Vérification en cours…"
                self.status = ("Session Strava vérifiée." if await verify()
                               else "Session non confirmée. Recommence la connexion.")
            except TimeoutError:
                self.status = "Délai de connexion dépassé."
            except Exception:
                self.status = "Connexion impossible. Vérifie les journaux du serveur."
            finally:
                self.binding = None

    async def page(self, request):
        user, response = await self.web.guard(request, admin=True)
        if response:
            return response
        if not owner(user):
            return Response(status_code=403)
        binding = token_digest(request.cookies[SESSION_COOKIE])
        busy = self.task and not self.task.done()
        if busy and binding != self.binding:
            return Response("Connexion en cours dans une autre session.", 409)
        if request.method == "POST":
            form = await self.web.form(request)
            if form is None:
                return await self.web.bad_form(request)
            action = form.get("action")
            if action == "finish" and busy:
                self.finish.set()
            elif action in ("login", "verify") and not busy:
                self.finish.clear()
                self.binding = binding
                self.status = "Démarrage…"
                self.task = asyncio.create_task(self.run(action == "login"))
            return self.web.redirect("/strava")
        response = self.web.render(request, "strava.html", message=self.status,
                                   running=busy, desktop=self.port and not self.finish.is_set())
        response.headers["Content-Security-Policy"] += "; connect-src 'self'; font-src 'self'"
        response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
            "script-src 'unsafe-inline'", "script-src 'self' 'unsafe-inline'")
        return response

    async def bridge(self, ws):
        digest = token_digest(ws.cookies.get(SESSION_COOKIE, ""))
        def authorized():
            return (self.port and digest == self.binding and
                    owner(self.web.db.user_for_session(digest)))
        if ws.headers.get("origin") != self.web.s.public_url or not authorized():
            await ws.close(code=1008)
            return
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)

        async def inbound():
            while True:
                writer.write(await ws.receive_bytes())
                await writer.drain()

        async def outbound():
            while chunk := await reader.read(65536):
                await ws.send_bytes(chunk)

        async def watchdog():
            while authorized():
                await asyncio.sleep(2)

        tasks = [asyncio.create_task(fn()) for fn in (inbound, outbound, watchdog)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            with suppress(RuntimeError, OSError):
                await ws.close()


def install(app, web):
    desktop = Desktop(web)
    app.router.routes.extend([Route("/strava", desktop.page, methods=["GET", "POST"]),
                              WebSocketRoute("/strava/socket", desktop.bridge)])
    assets = Path("/usr/share/novnc")
    if assets.is_dir():
        for part in ("core", "vendor"):
            if (assets / part).is_dir():
                app.router.routes.append(Mount("/strava/" + part, StaticFiles(directory=assets / part)))
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application) as state:
            try:
                yield state
            finally:
                if desktop.task:
                    desktop.task.cancel()
                    await asyncio.gather(desktop.task, return_exceptions=True)
                await session.close()
    app.router.lifespan_context = lifespan
