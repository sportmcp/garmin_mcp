"""Minimal translations: English message ids, French catalog (see locales_fr.py).

The language of the current request lives in a context variable set by
``LangMiddleware``; ``_()`` looks it up, so Python code and templates share it.
Unknown strings and unsupported languages fall back to the English id.
"""

from __future__ import annotations

from contextvars import ContextVar

from starlette.types import ASGIApp, Receive, Scope, Send

from .locales_fr import FR

SUPPORTED = ("en", "fr")
DEFAULT = "en"
COOKIE = "mf_lang"
LABELS = {"en": "English", "fr": "Français"}

_lang: ContextVar[str] = ContextVar("mf_lang", default=DEFAULT)


def current_lang() -> str:
    return _lang.get()


def _(message: str) -> str:
    if _lang.get() == "fr":
        return FR.get(message, message)
    return message


def parse_accept_language(header: str | None) -> str:
    """Primary language of the browser if supported, else English.

    Only the browser's top preference counts: a browser set to German answers
    English even when French appears further down its list.
    """
    best, best_q = None, -1.0
    for part in (header or "").split(","):
        tag, _sep, params = part.strip().partition(";")
        tag = tag.strip().lower()
        if not tag or tag == "*":
            continue
        q = 1.0
        for p in params.split(";"):
            k, _eq, v = p.strip().partition("=")
            if k == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if q > best_q:
            best, best_q = tag.split("-")[0], q
    return best if best in SUPPORTED else DEFAULT


def pick_language(cookie: str | None, accept_language: str | None) -> str:
    if cookie in SUPPORTED:
        return cookie
    return parse_accept_language(accept_language)


class LangMiddleware:
    """Sets the language for the duration of each HTTP request."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or ()}
        cookies = {}
        for item in headers.get("cookie", "").split(";"):
            name, _eq, value = item.strip().partition("=")
            cookies[name] = value
        token = _lang.set(pick_language(cookies.get(COOKIE), headers.get("accept-language")))
        try:
            await self.app(scope, receive, send)
        finally:
            _lang.reset(token)
