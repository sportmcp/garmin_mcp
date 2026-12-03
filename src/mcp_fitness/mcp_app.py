"""The MCP server itself: every upstream tool, routed to the calling user's Garmin."""

from __future__ import annotations

import importlib
import pkgutil

import garmin_mcp
from garmin_mcp import (  # reuse upstream behaviour: timeouts, filters, annotations
    _GarminProxy,
    _resolve_tool_filters,
    _resolve_tool_profile,
    _ToolFilter,
)
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from mcp.types import Icon

from . import SITE_NAME
from . import policy
from .i18n import _
from .garmin_pool import GarminNotConnected, GarminPool
from .oauth import SCOPE, FitnessOAuthProvider


def current_user_id() -> int | None:
    """Id of the user behind the MCP call being served, or None.

    The per-message request context is preferred over the auth contextvar: it is
    bound to the exact HTTP request that carried the message.
    """
    ctx = request_ctx.get(None)
    request = getattr(ctx, "request", None)
    scope = getattr(request, "scope", None)
    user = scope.get("user") if isinstance(scope, dict) else None
    if isinstance(user, AuthenticatedUser) and user.access_token.subject:
        return int(user.access_token.subject)
    token = get_access_token()
    if token is not None and token.subject:
        return int(token.subject)
    return None


class UserClientRouter:
    """Stands in for the Garmin client; resolves the real one per call.

    ``_GarminProxy`` looks attributes up on this object inside the tool's own
    thread, so the lookup sees that request's user.
    """

    def __init__(self, pool: GarminPool, db):
        self._pool = pool
        self._db = db

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        user_id = current_user_id()
        if user_id is None:
            raise GarminNotConnected(_("Unauthenticated MCP request."))
        user = self._db.get_user(user_id)
        if user is None:
            raise GarminNotConnected("Ce compte utilisateur n'existe plus.")
        client = self._pool.get_client(user_id, bool(user["garmin_is_cn"]))
        return getattr(client, name)


def _garmin_modules():
    """Upstream modules exposing tools, discovered so new upstream modules just work."""
    for info in pkgutil.iter_modules(garmin_mcp.__path__):
        if info.name.startswith("_") or info.name == "auth_cli":
            continue  # __main__ would start the single-user server on import
        module = importlib.import_module(f"garmin_mcp.{info.name}")
        if hasattr(module, "register_tools") and hasattr(module, "configure"):
            yield module
        elif hasattr(module, "register_resources"):
            yield module


def build_mcp(settings, db, pool: GarminPool, provider: FitnessOAuthProvider, store=None, strava=None) -> FastMCP:
    client = _GarminProxy(UserClientRouter(pool, db))
    enabled, disabled = _resolve_tool_filters()
    profile = _resolve_tool_profile()

    fastmcp = FastMCP(
        SITE_NAME,
        website_url=settings.public_url,
        icons=[
            Icon(src=f"{settings.public_url}/icon.png", mimeType="image/png", sizes=["192x192"]),
            Icon(src=f"{settings.public_url}/favicon.svg", mimeType="image/svg+xml", sizes=["any"]),
        ],
        host=settings.host,
        port=settings.port,
        # One fresh transport per request: every message carries its own bearer
        # token, so there is no session that could outlive or cross users.
        stateless_http=True,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=settings.public_url,
            resource_server_url=settings.mcp_url,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    app = _ToolFilter(fastmcp, enabled, disabled, profile)
    for module in _garmin_modules():
        if hasattr(module, "configure"):
            module.configure(client)
        if hasattr(module, "register_tools"):
            module.register_tools(app)
        if hasattr(module, "register_resources"):
            module.register_resources(app)
    if store is not None:
        from .file_tools import register_file_tools

        register_file_tools(fastmcp, client, store, settings.public_url)
    if strava is not None:
        from .strava_tools import register as register_strava

        register_strava(fastmcp, strava, current_user_id)
    policy.install(fastmcp, db, settings.public_url, current_user_id)
    return fastmcp
