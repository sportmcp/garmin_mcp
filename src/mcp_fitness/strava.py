"""Strava connection: per-user OAuth tokens and live (uncached) API calls."""

from __future__ import annotations

import threading
import time
from urllib.parse import urlencode, urlparse

import requests

from .i18n import _

API = "https://www.strava.com/api/v3"
OAUTH = "https://www.strava.com/oauth"
SCOPES = "read,activity:read_all,activity:write,profile:read_all"
TIMEOUT = 20


class StravaError(Exception):
    """A failure whose message is safe to show to the user / the assistant."""


class StravaNotConnected(StravaError):
    pass


class StravaService:
    def __init__(self, settings, db, http=None):
        self.s, self.db = settings, db
        self.http = http or requests.request  # replaced in tests
        self._lock = threading.Lock()

    @property
    def redirect_uri(self) -> str:
        return f"{self.s.public_url}/strava/callback"

    @property
    def callback_domain(self) -> str:
        return urlparse(self.s.public_url).hostname or ""

    def authorize_url(self, state: str) -> str:
        return f"{OAUTH}/authorize?" + urlencode(
            {
                "client_id": self.s.strava_client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "approval_prompt": "auto",
                "scope": SCOPES,
                "state": state,
            },
            safe=",:",
        )

    def _token_call(self, data: dict) -> dict:
        data = {"client_id": self.s.strava_client_id, "client_secret": self.s.strava_client_secret, **data}
        try:
            r = self.http("POST", f"{OAUTH}/token", data=data, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise StravaError(_("Unable to reach Strava: {error}").format(error=type(exc).__name__)) from exc
        if r.status_code != 200:
            raise StravaError(_("Strava refused the authorization (HTTP {code}).").format(code=r.status_code))
        return r.json()

    def connect(self, user_id: int, code: str, scope: str | None) -> str:
        """Exchange an authorization code; returns the athlete's display name."""
        body = self._token_call({"code": code, "grant_type": "authorization_code"})
        athlete = body.get("athlete") or {}
        name = " ".join(x for x in (athlete.get("firstname"), athlete.get("lastname")) if x) or str(
            athlete.get("id", "")
        )
        self.db.save_strava(
            user_id, body["access_token"], body["refresh_token"], float(body["expires_at"]),
            athlete.get("id"), name, scope,
        )
        return name

    def disconnect(self, user_id: int) -> None:
        row = self.db.get_strava(user_id)
        if row is not None:
            try:  # best effort: tell Strava to revoke the grant
                self.http("POST", f"{OAUTH}/deauthorize", data={"access_token": row["access_token"]}, timeout=TIMEOUT)
            except requests.RequestException:
                pass
        self.db.delete_strava(user_id)

    def _access_token(self, user_id: int) -> str:
        with self._lock:
            row = self.db.get_strava(user_id)
            if row is None:
                raise StravaNotConnected(
                    _("No Strava account is connected for this user. Connect it from {url}/strava").format(
                        url=self.s.public_url
                    )
                )
            if row["expires_at"] - 60 > time.time():
                return row["access_token"]
            body = self._token_call({"grant_type": "refresh_token", "refresh_token": row["refresh_token"]})
            self.db.save_strava(user_id, body["access_token"], body["refresh_token"], float(body["expires_at"]))
            return body["access_token"]

    def athlete_id(self, user_id: int):
        row = self.db.get_strava(user_id)
        return row["athlete_id"] if row else None

    def get(self, user_id: int, path: str, params: dict | None = None):
        return self.request(user_id, "GET", path, params=params)

    def put(self, user_id: int, path: str, data: dict):
        return self.request(user_id, "PUT", path, data=data)

    def request(self, user_id: int, method: str, path: str, params: dict | None = None, data: dict | None = None):
        token = self._access_token(user_id)
        extra = {"data": data} if data is not None else {"params": params or {}}
        try:
            r = self.http(
                method, f"{API}{path}", timeout=TIMEOUT,
                headers={"Authorization": f"Bearer {token}"}, **extra,
            )
        except requests.RequestException as exc:
            raise StravaError(_("Unable to reach Strava: {error}").format(error=type(exc).__name__)) from exc
        if r.status_code == 200:
            return r.json()
        if r.status_code == 401:
            raise StravaError(
                _("Strava rejected the access. Reconnect the account from {url}/strava").format(url=self.s.public_url)
            )
        if r.status_code == 403:
            raise StravaError(
                _("Strava denied this request (missing permission). Reconnect from {url}/strava and accept every permission.").format(
                    url=self.s.public_url
                )
            )
        if r.status_code == 429:
            raise StravaError(_("Strava rate limit reached (100 requests / 15 min, 1000 / day). Try again later."))
        if r.status_code == 404:
            raise StravaError(_("Not found on Strava."))
        raise StravaError(_("Strava error (HTTP {code}).").format(code=r.status_code))
