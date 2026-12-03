"""Records which assistant each user connects with, and when it was last used."""

from __future__ import annotations

import logging

from starlette.types import ASGIApp, Receive, Scope, Send

from .oauth import API_TOKEN_PREFIX

log = logging.getLogger(__name__)

# (needle searched in "client name + user agent", displayed label); order matters.
KNOWN = [
    ("claude", "Claude"), ("anthropic", "Claude"),
    ("chatgpt", "ChatGPT"), ("openai", "ChatGPT"),
    ("gemini", "Gemini"), ("google", "Gemini"),
    ("cursor", "Cursor"),
    ("mistral", "Mistral"),
    ("visual studio code", "VS Code"), ("vscode", "VS Code"), ("copilot", "VS Code"),
]


def identify(client_name: str | None, user_agent: str | None, token_name: str | None = None) -> str:
    haystack = f"{client_name or ''} {user_agent or ''} {token_name or ''}".lower()
    for needle, label in KNOWN:
        if needle in haystack:
            return label
    if client_name:
        return client_name[:40]
    ua = (user_agent or "").split("/")[0].split(" ")[0].strip()
    return ua[:40] or token_name or "Autre"


class UsageMiddleware:
    """Notes every authenticated MCP call (never blocks or alters the request)."""

    def __init__(self, app: ASGIApp, provider, db):
        self.app, self.provider, self.db = app, provider, db

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and scope.get("path", "").rstrip("/") == "/mcp"
        ):
            try:
                await self._record(scope)
            except Exception:  # noqa: BLE001 - statistics must never break the API
                log.exception("usage tracking failed")
        await self.app(scope, receive, send)

    async def _record(self, scope: Scope) -> None:
        headers = {k.lower(): v for k, v in scope.get("headers") or ()}
        scheme, _, credential = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
        if scheme.lower() != "bearer" or not credential:
            return
        token = await self.provider.load_access_token(credential.strip())
        if token is None or not token.subject:
            return
        agent = headers.get(b"user-agent", b"").decode("latin-1")
        if credential.startswith(API_TOKEN_PREFIX):
            from .security import token_digest

            row = self.db.lookup_api_token(token_digest(credential.strip()))
            name = row["name"] if row else None
            label, via = identify(None, agent, name), f"token:{name}"
        else:
            client = await self.provider.get_client(token.client_id)
            label, via = identify(client.client_name if client else None, agent), "OAuth"
        self.db.record_usage(int(token.subject), label, via, agent)
