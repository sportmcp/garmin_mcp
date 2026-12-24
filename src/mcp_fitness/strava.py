"""Single-owner Strava integration. Keep the remote desktop inside the container."""
import asyncio
import functools
import os
import httpx
from websockets.asyncio.client import connect
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from mcp.types import ToolAnnotations
from starlette.websockets import WebSocketDisconnect
from starlette.responses import Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from strava_mcp import get_strava_activity, list_strava_activities, update_strava_activity

from .security import token_digest
from . import policy
from .strava_match import garmin_sources, match
from .web import SESSION_COOKIE


def endpoint():
    url = os.getenv("STRAVA_SERVICE_URL", "").rstrip("/")
    token = os.getenv("STRAVA_SERVICE_TOKEN", "")
    if not url.startswith(("http://", "https://")) or len(token) < 32:
        raise RuntimeError("Configure STRAVA_SERVICE_URL et STRAVA_SERVICE_TOKEN dans Coolify.")
    return url, {"Authorization": "Bearer " + token}


async def request_worker(action, args=None, ticket=None):
    url, headers = endpoint()
    if ticket:
        headers["X-Login"] = ticket
    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(90, connect=5)) as client:
        try:
            response = await client.post(f"{url}/{action}", headers=headers, json=args or {})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                raise RuntimeError("Le navigateur Strava est occupé.") from None
            if exc.response.status_code == 403:
                raise RuntimeError("Accès refusé par le service Strava. Vérifie le jeton et la session.") from None
            if action in ("get_strava_activity", "list_strava_activities", "training"):
                messages = {
                    "training_timeout": "Le journal Strava ne répond pas.",
                    "training_format": "Format du journal Strava non reconnu.",
                    "training_unavailable": "Journal Strava inaccessible.",
                    "login_required": "Reconnecte ton compte depuis l’onglet Strava.",
                    "activity_unavailable": "Activité inaccessible en modification pour ce compte.",
                    "navigation_timeout": "Délai dépassé pendant le chargement de Strava.",
                    "navigation_failed": "Impossible de charger la page Strava.",
                    "title_unavailable": "Champ du titre introuvable ou ambigu dans le formulaire Strava.",
                }
                try:
                    code = response.json().get("error")
                except (ValueError, AttributeError):
                    code = None
                raise RuntimeError(messages.get(code, "Échec de la lecture Strava.")) from None
            raise RuntimeError("Opération non confirmée. Vérifie Strava avant de réessayer.") from None
        except httpx.HTTPError:
            raise RuntimeError("Service Strava inaccessible. Vérifie le réseau privé et l’état de l’activité.") from None
        return response.json()


def owner(user):
    return bool(user and user["id"] == 1 and user["is_admin"] and not user["must_change_password"])


def register(mcp, db, current_user_id, client):
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
    async def find_strava_activity(garmin_activity_id: int | None = None, date: str | None = None) -> dict:
        """Find recent Strava activities matching Garmin. Use a Garmin ID, a local YYYY-MM-DD
        date, or neither for the latest activity. Multisport returns each non-transition FIT
        session. Only use matched IDs. Ask for clarification on review or multiple relevant legs.
        Read the existing Strava description before editing and preserve existing reports.
        """
        uid = current_user_id()
        if uid != 1 or not owner(db.get_user(uid)):
            raise PermissionError("Strava is reserved for the original administrator")
        cats, tools = db.permissions_for(uid)

        def require(name):
            if not policy.is_allowed(name, cats, tools):
                raise PermissionError(f"Permission required: {name}")

        require("get_strava_activity")
        sources = await asyncio.to_thread(garmin_sources, client, garmin_activity_id, date, require)
        if not sources:
            return {"activities": [], "pages_checked": 0}
        day = sources[0]["legs"][0]["local"][:10]
        log = await request_worker("training", {"date": day})
        by_id = {}
        for source in sources:
            for leg in source["legs"]:
                leg.update(match(leg, log["activities"]))
                if leg["strava_id"]:
                    by_id.setdefault(leg["strava_id"], []).append(leg)
        for group in by_id.values():
            if len(group) > 1:
                for leg in group:
                    leg.update(status="review", strava_id=None)
        return {"activities": sources, "pages_checked": log["pages_checked"]}

    def restricted(fn):
        @functools.wraps(fn)
        async def call(**kwargs):
            uid = current_user_id()
            if uid != 1 or not owner(db.get_user(uid)):
                raise PermissionError("Strava is reserved for the original administrator")
            if fn is update_strava_activity and not any(
                kwargs.get(key) is not None for key in ("title", "notes", "visibility", "description")
            ):
                raise ValueError("Supply changes to the activity")
            return await request_worker(fn.__name__, kwargs)
        return call

    for fn in (get_strava_activity, list_strava_activities, update_strava_activity):
        read = fn is not update_strava_activity
        mcp.add_tool(restricted(fn), annotations=ToolAnnotations(
            readOnlyHint=read, destructiveHint=not read, openWorldHint=True))


class Desktop:
    def __init__(self, web):
        self.web = web
        self.ticket = None
        self.ready = False
        self.task = None
        self.binding = None
        self.status = "Session non vérifiée."
        self.finish = asyncio.Event()

    async def run(self, interactive):
        messages = {
            "connected": "Session Strava vérifiée.",
            "unknown": "Session non confirmée. Recommence la connexion.",
            "expired": "Délai de connexion dépassé.",
            "error": "Échec du navigateur. Consulte les journaux du service Strava.",
        }
        try:
            result = await request_worker("login" if interactive else "verify")
            self.ticket = result["ticket"]
            finished = False
            for _ in range(680):
                action = "finish" if self.finish.is_set() and not finished else "status"
                if action == "finish":
                    finished = True
                state = (await request_worker(action, ticket=self.ticket))["state"]
                self.ready = state == "ready" and not finished
                if state in messages:
                    self.status = messages[state]
                    return
                if state == "checking" or finished:
                    self.status = "Vérification en cours…"
                await asyncio.sleep(1)
            self.status = messages["expired"]
        except RuntimeError as exc:
            self.status = str(exc)
        except (ValueError, KeyError, TypeError):
            self.status = "Réponse du service Strava invalide."
        finally:
            self.ready = False
            self.binding = self.ticket = None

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
                                   running=busy, desktop=self.ready and not self.finish.is_set())
        response.headers["Content-Security-Policy"] += "; connect-src 'self'; font-src 'self'"
        response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
            "script-src 'unsafe-inline'", "script-src 'self' 'unsafe-inline'")
        return response

    async def bridge(self, ws):
        digest = token_digest(ws.cookies.get(SESSION_COOKIE, ""))
        def authorized():
            return (self.ready and digest == self.binding and
                    owner(self.web.db.user_for_session(digest)))
        if ws.headers.get("origin") != self.web.s.public_url or not authorized():
            await ws.close(code=1008)
            return
        url, headers = endpoint()
        headers["X-Login"] = self.ticket
        async with connect("ws" + url[4:] + "/socket", additional_headers=headers,
                           proxy=None, compression=None, max_size=1048576) as remote:
            await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)

            async def inbound():
                while True:
                    await remote.send(await ws.receive_bytes())

            async def outbound():
                async for chunk in remote:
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
                with suppress(RuntimeError, OSError, WebSocketDisconnect):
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
    app.router.lifespan_context = lifespan
