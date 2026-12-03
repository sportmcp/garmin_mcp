"""Strava connection built on stravalib: per-user OAuth tokens, live API calls."""

from __future__ import annotations

import os
import threading
import time
from urllib.parse import urlparse

from stravalib import Client, exc

from .i18n import _

os.environ.setdefault("SILENCE_TOKEN_WARNINGS", "true")  # tokens are passed explicitly

SCOPES = ["read", "activity:read_all", "activity:write", "profile:read_all"]


class StravaError(Exception):
    """A failure whose message is safe to show to the user / the assistant."""


class StravaNotConnected(StravaError):
    pass


class StravaService:
    def __init__(self, settings, db, session=None):
        self.s, self.db = settings, db
        self.session = session  # replaced in tests; None = stravalib's own requests session
        self._lock = threading.Lock()

    # -- OAuth -----------------------------------------------------------------
    @property
    def redirect_uri(self) -> str:
        return f"{self.s.public_url}/strava/callback"

    @property
    def callback_domain(self) -> str:
        return urlparse(self.s.public_url).hostname or ""

    def _client(self, **kw) -> Client:
        return Client(rate_limit_requests=False, requests_session=self.session, **kw)

    def authorize_url(self, state: str) -> str:
        return self._client().authorization_url(
            client_id=int(self.s.strava_client_id),
            redirect_uri=self.redirect_uri,
            approval_prompt="auto",
            scope=SCOPES,
            state=state,
        )

    def connect(self, user_id: int, code: str, scope: str | None) -> str:
        """Exchange an authorization code; returns the athlete's display name."""
        try:
            info, athlete = self._client().exchange_code_for_token(
                client_id=int(self.s.strava_client_id),
                client_secret=self.s.strava_client_secret,
                code=code,
                return_athlete=True,
            )
        except Exception as exc_:  # noqa: BLE001 - stravalib raises several families
            raise self._translate(exc_) from exc_
        name = ""
        athlete_id = None
        if athlete is not None:
            athlete_id = athlete.id
            name = " ".join(x for x in (athlete.firstname, athlete.lastname) if x)
        self.db.save_strava(
            user_id, info["access_token"], info["refresh_token"], float(info["expires_at"]),
            athlete_id, name or str(athlete_id or ""), scope,
        )
        return name or str(athlete_id or "")

    def disconnect(self, user_id: int) -> None:
        row = self.db.get_strava(user_id)
        if row is not None:
            try:  # best effort: ask Strava to revoke the grant
                self._client(access_token=row["access_token"]).deauthorize()
            except Exception:  # noqa: BLE001
                pass
        self.db.delete_strava(user_id)

    # -- API access ------------------------------------------------------------
    def athlete_id(self, user_id: int):
        row = self.db.get_strava(user_id)
        return row["athlete_id"] if row else None

    def client_for(self, user_id: int) -> Client:
        """A stravalib client holding a fresh access token for this user."""
        with self._lock:
            row = self.db.get_strava(user_id)
            if row is None:
                raise StravaNotConnected(
                    _("No Strava account is connected for this user. Connect it from {url}/strava").format(
                        url=self.s.public_url
                    )
                )
            if row["expires_at"] - 60 <= time.time():
                try:
                    info = self._client().refresh_access_token(
                        client_id=int(self.s.strava_client_id),
                        client_secret=self.s.strava_client_secret,
                        refresh_token=row["refresh_token"],
                    )
                except Exception as exc_:  # noqa: BLE001
                    raise self._translate(exc_) from exc_
                self.db.save_strava(
                    user_id, info["access_token"], info["refresh_token"], float(info["expires_at"])
                )
                return self._client(access_token=info["access_token"])
            return self._client(access_token=row["access_token"])

    def _translate(self, error: Exception) -> StravaError:
        url = self.s.public_url
        if isinstance(error, StravaError):
            return error
        status = getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(error, (exc.RateLimitExceeded, exc.RateLimitTimeout)) or status == 429:
            return StravaError(_("Strava rate limit reached (100 requests / 15 min, 1000 / day). Try again later."))
        if isinstance(error, exc.AccessUnauthorized):
            return StravaError(
                _("Strava rejected the access. Reconnect the account from {url}/strava").format(url=url)
            )
        if isinstance(error, exc.ObjectNotFound):
            return StravaError(_("Not found on Strava."))
        if isinstance(error, (exc.Fault, exc.AuthError)):
            return StravaError(_("Strava error: {error}").format(error=str(error)[:200]))
        return StravaError(_("Unable to reach Strava: {error}").format(error=type(error).__name__))

    def call(self, user_id: int, fn):
        """Run ``fn(client)`` and turn every failure into a StravaError."""
        client = self.client_for(user_id)
        try:
            return fn(client)
        except StravaError:
            raise
        except Exception as exc_:  # noqa: BLE001
            raise self._translate(exc_) from exc_
