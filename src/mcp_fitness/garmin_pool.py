"""Per-user Garmin sessions.

Each user owns a token directory (``<data>/garmin/<user id>``) holding the same
``garmin_tokens.json`` that ``garmin-mcp-auth`` produces. Clients are built
lazily from it and cached. Passwords are used for the login exchange only and
are never stored.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from .i18n import _
from garmin_mcp.token_utils import TOKEN_FILE_NAME, secure_token_dir

MFA_TTL_SECONDS = 10 * 60


class GarminNotConnected(RuntimeError):
    """The user has not linked a Garmin account yet."""


class GarminLoginError(Exception):
    """A login attempt failed; the message is safe to show to the user."""


@dataclass
class PendingMfa:
    user_id: int
    garmin: Garmin
    state: object
    is_cn: bool
    created: float = field(default_factory=time.time)


def _friendly(exc: BaseException) -> str:
    if isinstance(exc, GarminConnectTooManyRequestsError):
        return (
            _("Garmin is limiting attempts (too many requests). Wait a few minutes, "
              "or import a token generated with garmin-mcp-auth.")
        )
    if isinstance(exc, GarminConnectAuthenticationError):
        return _("Garmin rejected the credentials (wrong e-mail, password or MFA code).")
    if isinstance(exc, GarminConnectConnectionError):
        return _("Unable to connect to Garmin: {error}").format(error=str(exc)[:200])
    return _("Unexpected error while connecting to Garmin: {error}").format(error=type(exc).__name__)


class GarminPool:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self._clients: dict[int, Garmin] = {}
        self._user_locks: dict[int, threading.Lock] = {}
        self._guard = threading.Lock()
        self._pending: dict[str, PendingMfa] = {}

    # -- paths ---------------------------------------------------------------
    def token_dir(self, user_id: int) -> Path:
        return self.base_dir / str(int(user_id))

    def is_connected(self, user_id: int) -> bool:
        return (self.token_dir(user_id) / TOKEN_FILE_NAME).is_file()

    def _lock(self, user_id: int) -> threading.Lock:
        with self._guard:
            return self._user_locks.setdefault(user_id, threading.Lock())

    # -- client access (called from MCP tool threads) --------------------------
    def get_client(self, user_id: int, is_cn: bool = False) -> Garmin:
        with self._lock(user_id):
            client = self._clients.get(user_id)
            if client is not None:
                return client
            if not self.is_connected(user_id):
                raise GarminNotConnected(
                    _("No Garmin account is connected for this user. "
                      "Connect it from the “Garmin” page of the MCP Fitness site.")
                )
            client = Garmin(is_cn=is_cn)
            try:
                client.login(str(self.token_dir(user_id)))
            except (
                GarminConnectAuthenticationError,
                GarminConnectConnectionError,
                GarminConnectTooManyRequestsError,
            ) as exc:
                raise GarminNotConnected(
                    f"{_friendly(exc)} Reconnectez votre compte Garmin depuis le "
                    "site MCP Fitness."
                ) from exc
            self._clients[user_id] = client
            return client

    def invalidate(self, user_id: int) -> None:
        with self._lock(user_id):
            self._clients.pop(user_id, None)

    # -- web login flow ----------------------------------------------------------
    def _save(self, user_id: int, garmin: Garmin) -> None:
        target = self.token_dir(user_id)
        target.mkdir(parents=True, exist_ok=True)
        garmin.client.dump(str(target))
        secure_token_dir(str(target))

    def verify(self, user_id: int, is_cn: bool) -> str:
        """Fresh token-based login; returns the account's display name."""
        self.invalidate(user_id)
        client = Garmin(is_cn=is_cn)
        try:
            client.login(str(self.token_dir(user_id)))
            name = client.get_full_name() or client.display_name or "compte Garmin"
        except Exception as exc:  # noqa: BLE001 - reported to the user
            self.disconnect(user_id)
            raise GarminLoginError(_friendly(exc)) from exc
        with self._lock(user_id):
            self._clients[user_id] = client
        return name

    def start_login(self, user_id, email, password, is_cn):
        """Returns ``("done", name)`` or ``("mfa", handle)``."""
        try:
            garmin = Garmin(email=email, password=password, is_cn=is_cn, return_on_mfa=True)
            result, state = garmin.client.login(email, password, return_on_mfa=True)
        except Exception as exc:  # noqa: BLE001
            raise GarminLoginError(_friendly(exc)) from exc
        if result == "needs_mfa":
            handle = base64.urlsafe_b64encode(secrets.token_bytes(18)).decode()
            with self._guard:
                self._purge_pending()
                self._pending[handle] = PendingMfa(user_id, garmin, state, is_cn)
            return "mfa", handle
        self._save(user_id, garmin)
        return "done", self.verify(user_id, is_cn)

    def finish_mfa(self, user_id: int, handle: str, code: str) -> str:
        with self._guard:
            self._purge_pending()
            pending = self._pending.pop(handle, None)
        if pending is None or pending.user_id != user_id:
            raise GarminLoginError(_("The MFA request expired; start the connection again."))
        try:
            pending.garmin.resume_login(pending.state, code.strip())
        except Exception as exc:  # noqa: BLE001
            raise GarminLoginError(_friendly(exc)) from exc
        self._save(user_id, pending.garmin)
        return self.verify(user_id, pending.is_cn)

    def _purge_pending(self) -> None:
        cutoff = time.time() - MFA_TTL_SECONDS
        for key in [k for k, v in self._pending.items() if v.created < cutoff]:
            del self._pending[key]

    # -- manual token import ------------------------------------------------------
    @staticmethod
    def parse_token_blob(text: str) -> dict:
        """Accept garmin_tokens.json content, or its base64 encoding."""
        text = text.strip()
        candidates = [text]
        try:
            candidates.append(base64.b64decode(text, validate=False).decode())
        except (binascii.Error, UnicodeDecodeError, ValueError):
            pass
        for candidate in candidates:
            try:
                data = json.loads(candidate)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("di_token") and data.get("di_refresh_token"):
                return {
                    "di_token": data["di_token"],
                    "di_refresh_token": data["di_refresh_token"],
                    "di_client_id": data.get("di_client_id"),
                }
        raise GarminLoginError(
            _("Unreadable token: paste the content of garmin_tokens.json (or its "
              "base64 encoding) generated by garmin-mcp-auth.")
        )

    def import_tokens(self, user_id: int, text: str, is_cn: bool) -> str:
        data = self.parse_token_blob(text)
        target = self.token_dir(user_id)
        target.mkdir(parents=True, exist_ok=True)
        (target / TOKEN_FILE_NAME).write_text(json.dumps(data))
        secure_token_dir(str(target))
        return self.verify(user_id, is_cn)

    # -- removal ---------------------------------------------------------------------
    def disconnect(self, user_id: int) -> None:
        self.invalidate(user_id)
        shutil.rmtree(self.token_dir(user_id), ignore_errors=True)
