"""Web UI: first-run setup, login, user admin, Garmin linking, Claude access."""

from __future__ import annotations

import hmac
import re
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import anyio
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.routing import Route

from . import SITE_NAME, VERSION
from . import policy
from .strava import StravaError
from .i18n import COOKIE as LANG_COOKIE, LABELS, SUPPORTED, _, current_lang
from .changelog import CHANGELOG
from .db import Database
from .garmin_pool import GarminLoginError, GarminPool
from .oauth import API_TOKEN_PREFIX, FitnessOAuthProvider
from .security import (
    DUMMY_HASH,
    generate_password,
    hash_password,
    new_token,
    password_problem,
    token_digest,
    verify_password,
)

SESSION_COOKIE = "mf_session"
CSRF_COOKIE = "mf_csrf"
FLASH_COOKIE = "mf_flash"
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")

SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'"
    ),
}


class Throttle:
    """Tiny in-memory failed-login limiter (per client IP and per username)."""

    def __init__(self, limit: int = 8, window: float = 600.0):
        self.limit, self.window = limit, window
        self._hits: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        cutoff = time.time() - self.window
        hits = [t for t in self._hits.get(key, []) if t > cutoff]
        if hits:
            self._hits[key] = hits
        else:
            self._hits.pop(key, None)
        return hits

    def blocked(self, *keys: str) -> bool:
        return any(len(self._recent(k)) >= self.limit for k in keys)

    def fail(self, *keys: str) -> None:
        for k in keys:
            self._hits.setdefault(k, []).append(time.time())

    def clear(self, *keys: str) -> None:
        for k in keys:
            self._hits.pop(k, None)


def _fdate(ts, with_time: bool = True) -> str:
    if not ts:
        return "—"
    fmt = "%d/%m/%Y" if current_lang() == "fr" else "%Y-%m-%d"
    return time.strftime(fmt + (" %H:%M" if with_time else ""), time.localtime(ts))


def _via(value: str) -> str:
    if value.startswith("token:"):
        return _("Token “{name}”").format(name=value[6:])
    return "OAuth" if value == "oauth" else value


def _ago(ts) -> str:
    if not ts:
        return _("never")
    delta = max(0, time.time() - ts)
    if delta < 90:
        return _("just now")
    for limit, message, size in (
        (3600, "{n} min ago", 60), (86400, "{n} h ago", 3600), (86400 * 60, "{n} d ago", 86400)
    ):
        if delta < limit:
            return _(message).format(n=int(delta // size))
    return _("on {date}").format(date=_fdate(ts, with_time=False))


GUIDES_DIR = Path(__file__).parent / "static" / "guides"


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


class WebApp:
    def __init__(
        self,
        settings,
        db: Database,
        pool: GarminPool,
        provider: FitnessOAuthProvider,
        store=None,
        tool_catalog=None,
        strava=None,
    ):
        self.strava = strava
        self.tool_catalog = tool_catalog or (lambda: [])
        self.s, self.db, self.pool, self.provider = settings, db, pool, provider
        self.store = store
        self.throttle = Throttle()
        self.env = Environment(
            loader=FileSystemLoader(Path(__file__).parent / "templates"),
            autoescape=select_autoescape(["html"]),
        )
        self.env.filters["ago"] = _ago
        self.env.filters["fdate"] = _fdate
        self.env.filters["via"] = _via
        self.env.globals["_"] = _

    # ------------------------------------------------------------------ plumbing
    def routes(self) -> list[Route]:
        r = lambda path, fn, methods=("GET",): Route(path, fn, methods=list(methods))  # noqa: E731
        return [
            r("/", self.home),
            r("/healthz", self.healthz),
            r("/strava", self.strava_page),
            r("/strava/connect", self.strava_connect, ("POST",)),
            r("/strava/callback", self.strava_callback),
            r("/strava/disconnect", self.strava_disconnect, ("POST",)),
            r("/permissions", self.permissions, ("GET", "POST")),
            r("/guides/{name}", self.guide_image),
            r("/favicon.ico", self.static_icon("favicon.ico", "image/x-icon")),
            r("/favicon.svg", self.static_icon("favicon.svg", "image/svg+xml")),
            r("/icon.png", self.static_icon("icon-192.png", "image/png")),
            r("/apple-touch-icon.png", self.static_icon("apple-touch-icon.png", "image/png")),
            r("/lang/{code}", self.set_language),
            r("/changelog", self.changelog),
            r("/setup", self.setup, ("GET", "POST")),
            r("/login", self.login, ("GET", "POST")),
            r("/logout", self.logout, ("POST",)),
            r("/garmin", self.garmin),
            r("/garmin/connect", self.garmin_connect, ("POST",)),
            r("/garmin/mfa", self.garmin_mfa, ("POST",)),
            r("/garmin/import", self.garmin_import, ("POST",)),
            r("/garmin/disconnect", self.garmin_disconnect, ("POST",)),
            r("/llm", self.llm),
            r("/claude", self.claude_redirect),
            r("/llm/tokens", self.token_create, ("POST",)),
            r("/llm/tokens/{token_id:int}/delete", self.token_delete, ("POST",)),
            r("/account", self.account, ("GET", "POST")),
            r("/admin/users", self.users),
            r("/admin/backup/{kind}", self.backup, ("POST",)),
            r("/admin/users/create", self.user_create, ("POST",)),
            r("/admin/users/{uid:int}/reset", self.user_reset, ("POST",)),
            r("/admin/users/{uid:int}/password", self.user_password, ("POST",)),
            r("/admin/users/{uid:int}/admin", self.user_admin, ("POST",)),
            r("/admin/users/{uid:int}/delete", self.user_delete, ("POST",)),
            r("/oauth/consent", self.consent, ("GET", "POST")),
            r("/files/{token}/{name}", self.download),
        ]

    def render(self, request: Request, template: str, status: int = 200, **ctx) -> Response:
        csrf = request.cookies.get(CSRF_COOKIE) or new_token()
        flash = request.cookies.get(FLASH_COOKIE)
        ctx.update(
            site=SITE_NAME,
            version=VERSION,
            lang=current_lang(),
            languages=[(c, LABELS[c]) for c in SUPPORTED],
            csrf=csrf,
            me=getattr(request.state, "user", None),
            flash=unquote(flash) if flash else None,
            path=request.url.path,
            mcp_url=self.s.mcp_url,
            public_url=self.s.public_url,
            strava_enabled=self.strava is not None,
        )
        resp = HTMLResponse(self.env.get_template(template).render(**ctx), status_code=status)
        self._finish(resp, csrf=csrf, clear_flash=bool(flash))
        return resp

    def _finish(self, resp: Response, csrf: str | None = None, clear_flash: bool = False):
        for k, v in SECURITY_HEADERS.items():
            resp.headers[k] = v
        if csrf:
            resp.set_cookie(
                CSRF_COOKIE, csrf, httponly=True, samesite="lax",
                secure=self.s.secure_cookies, max_age=86400 * 30,
            )
        if clear_flash:
            resp.delete_cookie(FLASH_COOKIE)
        return resp

    def redirect(self, url: str, flash: str | None = None) -> Response:
        resp = RedirectResponse(url, status_code=303)
        if flash:
            resp.set_cookie(
                FLASH_COOKIE, quote(flash), httponly=True, samesite="lax",
                secure=self.s.secure_cookies, max_age=60,
            )
        return self._finish(resp)

    def current_user(self, request: Request):
        cached = getattr(request.state, "user", None)
        if cached is not None:
            return cached
        token = request.cookies.get(SESSION_COOKIE)
        user = self.db.user_for_session(token_digest(token)) if token else None
        request.state.user = user
        return user

    async def guard(self, request: Request, *, admin: bool = False):
        """(user, None) when allowed, else (None, response to return)."""
        user = self.current_user(request)
        if user is None:
            if self.db.count_users() == 0:
                return None, self.redirect("/setup")
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return None, self.redirect(f"/login?next={quote(target)}")
        if user["must_change_password"] and request.url.path not in ("/account", "/logout"):
            return None, self.redirect("/account", _("Choose a new password to continue."))
        if admin and not user["is_admin"]:
            return None, self.render(request, "error.html", 403, message=_("Administrator access only."))
        return user, None

    async def form(self, request: Request):
        """Parsed form after CSRF + origin checks; None when the request is rejected."""
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != "null":
                allowed = {
                    f"{urlparse(self.s.public_url).scheme}://{urlparse(self.s.public_url).netloc}",
                    f"{request.url.scheme}://{request.headers.get('host', '')}",
                }
                if origin not in allowed:
                    return None
        data = await request.form()
        cookie = request.cookies.get(CSRF_COOKIE, "")
        sent = str(data.get("csrf", ""))
        if not cookie or not hmac.compare_digest(cookie, sent):
            return None
        return data

    async def bad_form(self, request: Request) -> Response:
        return self.render(
            request, "error.html", 400,
            message=_("Form expired or invalid. Reload the page and try again."),
        )

    def start_session(self, resp: Response, user_id: int) -> Response:
        self.db.touch_login(user_id)
        token = new_token()
        self.db.create_session(
            token_digest(token), user_id, time.time() + self.s.session_days * 86400
        )
        resp.set_cookie(
            SESSION_COOKIE, token, httponly=True, samesite="lax",
            secure=self.s.secure_cookies, max_age=self.s.session_days * 86400,
        )
        return resp

    @staticmethod
    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    # ------------------------------------------------------------------ file links
    async def download(self, request: Request):
        found = self.store.get(request.path_params["token"]) if self.store else None
        if not found:
            return PlainTextResponse(_("Link expired or invalid."), status_code=404)
        path, name, mime = found
        return FileResponse(
            path, media_type=mime, filename=name,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Content-Security-Policy": "sandbox"},
        )

    # ------------------------------------------------------------------ basic pages
    async def changelog(self, request: Request):
        self.current_user(request)  # header only when signed in; page itself is public
        return self.render(request, "changelog.html", releases=CHANGELOG)

    async def set_language(self, request: Request):
        code = request.path_params["code"]
        resp = self.redirect(_safe_next(request.query_params.get("next")))
        if code in SUPPORTED:
            resp.set_cookie(
                LANG_COOKIE, code, samesite="lax", secure=self.s.secure_cookies,
                max_age=365 * 86400,
            )
        return resp

    def static_icon(self, name: str, media_type: str):
        path = Path(__file__).parent / "static" / name

        async def handler(request):
            return FileResponse(
                path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"}
            )

        return handler

    async def guide_image(self, request):
        name = request.path_params["name"]
        path = GUIDES_DIR / name
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.png", name) or not path.is_file():
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    async def healthz(self, request):
        return PlainTextResponse("ok")

    async def home(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        return self.render(
            request, "home.html",
            garmin_connected=self.pool.is_connected(user["id"]),
            token_count=len(self.db.list_api_tokens(user["id"])),
        )

    async def setup(self, request: Request):
        if self.db.count_users() > 0:
            return self.redirect("/login")
        if request.method == "GET":
            return self.render(request, "setup.html", error=None, username="")
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        username = str(data.get("username", "")).strip()
        password, confirm = str(data.get("password", "")), str(data.get("confirm", ""))
        error = (
            None if USERNAME_RE.match(username)
            else _("Username: 3 to 32 characters (letters, digits, . _ -).")
        ) or password_problem(password) or (
            None if password == confirm else _("Passwords do not match.")
        )
        if error:
            return self.render(request, "setup.html", 400, error=error, username=username)
        phash = await anyio.to_thread.run_sync(hash_password, password)
        uid = self.db.create_user(username, phash, is_admin=True, only_if_empty=True)
        if uid is None:
            return self.redirect("/login")
        return self.start_session(self.redirect("/", _("Administrator account created. Welcome!")), uid)

    async def login(self, request: Request):
        if self.db.count_users() == 0:
            return self.redirect("/setup")
        nxt = _safe_next(request.query_params.get("next"))
        if request.method == "GET":
            if self.current_user(request):
                return self.redirect(nxt)
            return self.render(request, "login.html", error=None, next=nxt, username="")
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        nxt = _safe_next(str(data.get("next", "/")))
        ip_key, user_key = f"ip:{self.client_ip(request)}", f"user:{username.lower()}"
        if self.throttle.blocked(ip_key, user_key):
            return self.render(
                request, "login.html", 429, next=nxt, username=username,
                error=_("Too many attempts. Try again in a few minutes."),
            )
        user = self.db.get_user_by_name(username)
        ok = await anyio.to_thread.run_sync(
            verify_password, password, user["password_hash"] if user else DUMMY_HASH
        )
        if not (user and ok):
            self.throttle.fail(ip_key, user_key)
            return self.render(
                request, "login.html", 401, next=nxt, username=username,
                error=_("Incorrect username or password."),
            )
        self.throttle.clear(ip_key, user_key)
        return self.start_session(self.redirect(nxt), user["id"])

    async def logout(self, request: Request):
        if await self.form(request) is None:
            return await self.bad_form(request)
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            self.db.delete_session(token_digest(token))
        resp = self.redirect("/login")
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    # ------------------------------------------------------------------ Garmin
    async def garmin(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        return self.render(
            request, "garmin.html",
            connected=self.pool.is_connected(user["id"]),
            error=None, success=None, mfa_handle=None, email="",
        )

    async def _garmin_page(self, request, user, status=200, **extra):
        ctx = dict(
            connected=self.pool.is_connected(user["id"]),
            error=None, success=None, mfa_handle=None, email="",
        )
        ctx.update(extra)
        return self.render(request, "garmin.html", status, **ctx)

    async def garmin_connect(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        email, password = str(data.get("email", "")).strip(), str(data.get("password", ""))
        is_cn = bool(data.get("is_cn"))
        if not email or not password:
            return await self._garmin_page(request, user, 400, error=_("Garmin e-mail and password required."), email=email)
        self.db.set_garmin_region(user["id"], is_cn)
        try:
            state, value = await anyio.to_thread.run_sync(
                self.pool.start_login, user["id"], email, password, is_cn
            )
        except GarminLoginError as exc:
            return await self._garmin_page(request, user, 400, error=str(exc), email=email)
        if state == "mfa":
            return await self._garmin_page(request, user, mfa_handle=value, email=email)
        return await self._garmin_page(request, user, success=_("Garmin account connected: {name}.").format(name=value))

    async def garmin_mfa(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        handle, code = str(data.get("handle", "")), str(data.get("code", "")).strip()
        try:
            name = await anyio.to_thread.run_sync(self.pool.finish_mfa, user["id"], handle, code)
        except GarminLoginError as exc:
            return await self._garmin_page(request, user, 400, error=str(exc))
        return await self._garmin_page(request, user, success=_("Garmin account connected: {name}.").format(name=name))

    async def garmin_import(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        is_cn = bool(data.get("is_cn"))
        self.db.set_garmin_region(user["id"], is_cn)
        try:
            name = await anyio.to_thread.run_sync(
                self.pool.import_tokens, user["id"], str(data.get("tokens", "")), is_cn
            )
        except GarminLoginError as exc:
            return await self._garmin_page(request, user, 400, error=str(exc))
        return await self._garmin_page(request, user, success=_("Token imported, account: {name}.").format(name=name))

    async def garmin_disconnect(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        self.pool.disconnect(user["id"])
        return self.redirect("/garmin", _("Garmin account disconnected."))

    # ------------------------------------------------------------------ Claude access
    def _claude_page(self, request, user, status=200, **extra):
        return self.render(
            request, "llm.html", status,
            **{
                "new_token": None, "new_token_name": None, "new_token_for": None,
                "usage": {r["label"]: r for r in reversed(self.db.usage_for_user(user["id"]))},
                "guides": sorted(p.name for p in GUIDES_DIR.glob("*.png")),
                **extra,
            },
        )

    async def claude_redirect(self, request: Request):
        return self.redirect("/llm")

    async def llm(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        return self._claude_page(request, user)

    async def token_create(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        name = (str(data.get("name", "")).strip() or _("Unnamed"))[:60]
        key = str(data.get("for", ""))
        key = key if key in ("claude-code", "gemini", "cursor", "vscode", "other") else "other"
        token = new_token(API_TOKEN_PREFIX)
        self.db.create_api_token(user["id"], name, token_digest(token))
        return self._claude_page(
            request, user, new_token=token, new_token_name=name, new_token_for=key
        )

    async def token_delete(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        self.db.delete_api_token(user["id"], request.path_params["token_id"])
        return self.redirect("/account", _("Token revoked."))

    # ------------------------------------------------------------------ Strava
    def _strava_page(self, request, user, status=200, **extra):
        row = self.strava.db.get_strava(user["id"]) if self.strava else None
        return self.render(
            request, "strava.html", status,
            row=row, configured=self.strava is not None,
            callback_domain=self.strava.callback_domain if self.strava else "",
            redirect_uri=f"{self.s.public_url}/strava/callback",
            **extra,
        )

    async def strava_page(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        return self._strava_page(request, user)

    async def strava_connect(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        if self.strava is None:
            return self.redirect("/strava")
        state = new_token()
        out = RedirectResponse(self.strava.authorize_url(state), status_code=303)
        out.set_cookie(
            "mf_strava_state", state, httponly=True, samesite="lax",
            secure=self.s.secure_cookies, max_age=600,
        )
        return self._finish(out)

    async def strava_callback(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        q = request.query_params
        expected = request.cookies.get("mf_strava_state")
        out = None
        if self.strava is None or not expected or not hmac.compare_digest(expected, q.get("state", "")):
            out = self._strava_page(request, user, 400, error=_("Invalid or expired Strava request. Try connecting again."))
        elif q.get("error") or not q.get("code"):
            out = self._strava_page(request, user, 400, error=_("Strava authorization was cancelled."))
        else:
            try:
                name = await anyio.to_thread.run_sync(
                    self.strava.connect, user["id"], q["code"], q.get("scope")
                )
            except StravaError as exc:
                out = self._strava_page(request, user, 400, error=str(exc))
            else:
                msg = _("Strava account connected: {name}.").format(name=name)
                granted = q.get("scope") or ""
                if "activity:read_all" not in granted:
                    msg += " " + _("Private activities will not be readable: reconnect and accept every permission.")
                if "activity:write" not in granted:
                    msg += " " + _("Editing activities is not allowed: reconnect and accept every permission.")
                out = self.redirect("/strava", msg)
        out.delete_cookie("mf_strava_state")
        return out

    async def strava_disconnect(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        if self.strava is not None:
            await anyio.to_thread.run_sync(self.strava.disconnect, user["id"])
        return self.redirect("/strava", _("Strava account disconnected."))

    # ------------------------------------------------------------------ tool permissions
    def _permissions_ctx(self, user_id: int):
        cats, tools = self.db.permissions_for(user_id)
        groups = {c: [] for c in policy.CATEGORIES}
        for name, desc in sorted(self.tool_catalog()):
            groups[policy.category_of(name)].append(
                {
                    "name": name, "desc": desc, "override": tools.get(name),
                    "allowed": policy.is_allowed(name, cats, tools),
                }
            )
        return dict(
            categories=[
                {"key": c, "allowed": cats.get(c, policy.DEFAULTS[c]), "tools": groups[c]}
                for c in policy.CATEGORIES
            ]
        )

    async def permissions(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if request.method == "POST":
            data = await self.form(request)
            if data is None:
                return await self.bad_form(request)
            cats = {
                c: str(data.get(f"cat_{c}")) == "allow"
                for c in policy.CATEGORIES if str(data.get(f"cat_{c}")) in ("allow", "deny")
            }
            known = {name for name, _desc in self.tool_catalog()}
            tools = {}
            for name in known:
                value = str(data.get(f"tool_{name}", "default"))
                if value in ("allow", "deny"):
                    tools[name] = value == "allow"
            self.db.set_permissions(user["id"], cats, tools)
            return self.redirect("/permissions", _("Permissions saved."))
        return self.render(request, "permissions.html", **self._permissions_ctx(user["id"]))

    # ------------------------------------------------------------------ own account
    async def account(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if request.method == "GET":
            return self.render(request, "account.html", error=None, tokens=self.db.list_api_tokens(user["id"]))
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        current, new, confirm = (str(data.get(k, "")) for k in ("current", "new", "confirm"))
        ok = await anyio.to_thread.run_sync(verify_password, current, user["password_hash"])
        error = (
            None if ok else _("Current password is incorrect.")
        ) or password_problem(new) or (
            None if new == confirm else _("Passwords do not match.")
        ) or (None if new != current else _("The new password must be different."))
        if error:
            return self.render(request, "account.html", 400, error=error, tokens=self.db.list_api_tokens(user["id"]))
        phash = await anyio.to_thread.run_sync(hash_password, new)
        self.db.set_password(user["id"], phash, must_change=False)  # logs out other sessions
        return self.start_session(self.redirect("/", _("Password changed.")), user["id"])

    # ------------------------------------------------------------------ user admin
    async def users(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        return self._users_response(request)

    def _users_response(self, request, status=200, **extra):
        usage = self.db.usage_all()
        rows = []
        for u in self.db.list_users():
            used = usage.get(u["id"], [])
            rows.append({
                **dict(u), "garmin": self.pool.is_connected(u["id"]), "llms": used,
                "last_used": max((r["last_seen"] for r in used), default=None),
            })
        week = time.time() - 7 * 86400
        stats = {
            "users": len(rows),
            "garmin": sum(1 for r in rows if r["garmin"]),
            "llm": sum(1 for r in rows if r["llms"]),
            "active": sum(1 for r in rows if r["last_used"] and r["last_used"] > week),
        }
        ctx = dict(users=rows, stats=stats, secret=None, error=None)
        ctx.update(extra)
        return self.render(request, "users.html", status, **ctx)

    async def user_create(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", "")) or generate_password()
        generated = not str(data.get("password", ""))
        error = (
            None if USERNAME_RE.match(username)
            else _("Username: 3 to 32 characters (letters, digits, . _ -).")
        ) or password_problem(password) or (
            _("This username already exists.") if self.db.get_user_by_name(username) else None
        )
        if error:
            return self._users_response(request, 400, error=error)
        phash = await anyio.to_thread.run_sync(hash_password, password)
        self.db.create_user(
            username, phash, is_admin=bool(data.get("is_admin")), must_change=True
        )
        return self._users_response(
            request,
            secret={"username": username, "password": password, "kind": "created", "generated": generated},
        )

    async def user_reset(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        target = self.db.get_user(request.path_params["uid"])
        if target is None:
            return self.redirect("/admin/users", _("User not found."))
        password = generate_password()
        phash = await anyio.to_thread.run_sync(hash_password, password)
        self.db.set_password(target["id"], phash, must_change=True)
        self.provider.revoke_all_for_user(target["id"])
        return self._users_response(
            request,
            secret={"username": target["username"], "password": password, "kind": "reset", "generated": True},
        )

    async def user_password(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        target = self.db.get_user(request.path_params["uid"])
        if target is None:
            return self.redirect("/admin/users", _("User not found."))
        password = str(data.get("password", ""))
        error = password_problem(password)
        if error:
            return self._users_response(request, 400, error=error)
        phash = await anyio.to_thread.run_sync(hash_password, password)
        self.db.set_password(target["id"], phash, must_change=True)
        self.provider.revoke_all_for_user(target["id"])
        return self.redirect(
            "/admin/users",
            _("Password of {name} changed; they will have to change it at next sign-in.").format(name=target["username"]),
        )

    async def user_admin(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        data = await self.form(request)
        if data is None:
            return await self.bad_form(request)
        target = self.db.get_user(request.path_params["uid"])
        if target is None:
            return self.redirect("/admin/users", _("User not found."))
        make_admin = str(data.get("make_admin")) == "1"
        if not self.db.set_admin(target["id"], make_admin):
            return self._users_response(request, 400, error=_("Cannot remove the last administrator."))
        return self.redirect("/admin/users", _("Permissions updated."))

    async def user_delete(self, request: Request):
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        uid = request.path_params["uid"]
        target = self.db.get_user(uid)
        if target is None:
            return self.redirect("/admin/users", _("User not found."))
        if uid == user["id"]:
            return self._users_response(request, 400, error=_("You cannot delete your own account."))
        if not self.db.delete_user(uid):
            return self._users_response(request, 400, error=_("Cannot delete the last administrator."))
        self.pool.disconnect(uid)
        return self.redirect("/admin/users", _("User {name} deleted.").format(name=target["username"]))

    async def backup(self, request: Request):
        """Admin-only download: ``db`` (SQLite file) or ``full`` (zip with Garmin tokens)."""
        user, resp = await self.guard(request, admin=True)
        if resp:
            return resp
        if await self.form(request) is None:
            return await self.bad_form(request)
        kind = request.path_params["kind"]
        if kind not in ("db", "full"):
            return self.render(request, "error.html", 404, message=_("Unknown backup."))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        workdir = tempfile.mkdtemp(prefix="mf-backup-")
        snap = Path(workdir) / "mcp_fitness.sqlite3"
        await anyio.to_thread.run_sync(self.db.snapshot, snap)
        if kind == "db":
            path, name, mime = snap, f"mcp-fitness-{stamp}.sqlite3", "application/vnd.sqlite3"
        else:
            path, name, mime = Path(workdir) / "backup.zip", f"mcp-fitness-backup-{stamp}.zip", "application/zip"

            def build():
                with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                    z.write(snap, "mcp_fitness.sqlite3")
                    for f in sorted(self.pool.base_dir.glob("*/garmin_tokens.json")):
                        z.write(f, f"garmin/{f.parent.name}/{f.name}")

            await anyio.to_thread.run_sync(build)
        import shutil

        return FileResponse(
            path, media_type=mime, filename=name,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            background=BackgroundTask(shutil.rmtree, workdir, ignore_errors=True),
        )

    # ------------------------------------------------------------------ OAuth consent
    async def consent(self, request: Request):
        user, resp = await self.guard(request)
        if resp:
            return resp
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
        else:
            data = await self.form(request)
            if data is None:
                return await self.bad_form(request)
            request_id = str(data.get("request", ""))
        pending = await self.provider.load_pending(request_id)
        if pending is None:
            return self.render(
                request, "error.html", 400,
                message=_("This authorization request has expired. Start the connection again from your assistant."),
            )
        client, params = pending
        if request.method == "GET":
            return self.render(
                request, "consent.html", request_id=request_id,
                client_name=client.client_name or "Application inconnue",
                redirect_host=urlparse(str(params.redirect_uri)).netloc or str(params.redirect_uri),
                garmin_connected=self.pool.is_connected(user["id"]),
            )
        if str(data.get("decision")) == "allow":
            target = await self.provider.approve(request_id, user["id"])
        else:
            target = await self.provider.deny(request_id)
        return self._finish(RedirectResponse(target, status_code=302)) if target else self.render(
            request, "error.html", 400, message=_("Authorization request expired.")
        )
