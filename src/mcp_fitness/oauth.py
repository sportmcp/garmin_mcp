"""OAuth 2.1 authorization server (plus personal API tokens) for the MCP endpoint.

Claude clients discover this through the standard MCP flow: a 401 on ``/mcp``
points at ``/.well-known/oauth-protected-resource``, the client registers itself
dynamically, sends the user to ``/authorize`` (served by the MCP SDK), which
hands off to ``/oauth/consent`` on this site. The user signs in with their MCP
Fitness account there and approves. Personal API tokens (``mcpf_...``) created
in the web UI are accepted on the same endpoint as plain bearer tokens.

The authenticated user id travels as ``AccessToken.subject``.
"""

from __future__ import annotations

import secrets
import time

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .db import Database
from .i18n import _
from .security import new_token, token_digest

SCOPE = "garmin"
API_TOKEN_PREFIX = "mcpf_"
ACCESS_TTL = 8 * 3600
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 5 * 60
REQUEST_TTL = 15 * 60


class FitnessOAuthProvider:
    def __init__(self, db: Database, public_url: str):
        self.db = db
        self.public_url = public_url.rstrip("/")

    # -- clients ---------------------------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.db.connect() as c:
            row = c.execute(
                "SELECT data FROM oauth_clients WHERE client_id=?", (client_id,)
            ).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["data"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self.db.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO oauth_clients (client_id, data) VALUES (?,?)",
                (client_info.client_id, client_info.model_dump_json()),
            )

    # -- authorization (hand-off to the consent page) --------------------------------
    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        request_id = secrets.token_urlsafe(24)
        with self.db.connect() as c:
            c.execute("DELETE FROM oauth_requests WHERE expires_at<?", (time.time(),))
            c.execute(
                "INSERT INTO oauth_requests (id, client_id, data, expires_at) VALUES (?,?,?,?)",
                (request_id, client.client_id, params.model_dump_json(), time.time() + REQUEST_TTL),
            )
        return f"{self.public_url}/oauth/consent?request={request_id}"

    async def load_pending(self, request_id: str):
        """(client, params) of a not-yet-answered authorization request."""
        with self.db.connect() as c:
            row = c.execute(
                "SELECT client_id, data FROM oauth_requests WHERE id=? AND expires_at>?",
                (request_id, time.time()),
            ).fetchone()
        if row is None:
            return None
        client = await self.get_client(row["client_id"])
        if client is None:
            return None
        return client, AuthorizationParams.model_validate_json(row["data"])

    def _take_request(self, request_id: str) -> None:
        with self.db.connect() as c:
            c.execute("DELETE FROM oauth_requests WHERE id=?", (request_id,))

    async def approve(self, request_id: str, user_id: int) -> str | None:
        """Issue an authorization code; returns the redirect back to the client."""
        pending = await self.load_pending(request_id)
        if pending is None:
            return None
        client, params = pending
        self._take_request(request_id)
        code = secrets.token_urlsafe(32)
        record = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=str(user_id),
        )
        with self.db.connect() as c:
            c.execute("DELETE FROM oauth_codes WHERE expires_at<?", (time.time(),))
            c.execute(
                "INSERT INTO oauth_codes (code_hash, user_id, data, expires_at) VALUES (?,?,?,?)",
                (token_digest(code), user_id, record.model_dump_json(), record.expires_at),
            )
        return construct_redirect_uri(
            str(params.redirect_uri), code=code, state=params.state
        )

    async def deny(self, request_id: str) -> str | None:
        pending = await self.load_pending(request_id)
        if pending is None:
            return None
        _client, params = pending
        self._take_request(request_id)
        return construct_redirect_uri(
            str(params.redirect_uri),
            error="access_denied",
            error_description=_("The user denied access."),
            state=params.state,
        )

    # -- authorization codes -> tokens ------------------------------------------------
    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with self.db.connect() as c:
            row = c.execute(
                "SELECT data FROM oauth_codes WHERE code_hash=?",
                (token_digest(authorization_code),),
            ).fetchone()
        if row is None:
            return None
        code = AuthorizationCode.model_validate_json(row["data"])
        return code if code.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        with self.db.transaction() as c:
            deleted = c.execute(
                "DELETE FROM oauth_codes WHERE code_hash=?",
                (token_digest(authorization_code.code),),
            ).rowcount
            if not deleted:  # replayed code
                raise TokenError("invalid_grant", _("Authorization code already used."))
            return self._issue(
                c,
                int(authorization_code.subject),
                client.client_id,
                authorization_code.scopes,
            )

    def _issue(self, conn, user_id: int, client_id: str, scopes: list[str]) -> OAuthToken:
        access, refresh = new_token(), new_token()
        now = time.time()
        scope_text = " ".join(scopes)
        conn.execute(
            "INSERT INTO oauth_tokens (token_hash, kind, user_id, client_id, scopes, "
            "expires_at, pair_hash) VALUES (?,?,?,?,?,?,?)",
            (token_digest(access), "access", user_id, client_id, scope_text,
             now + ACCESS_TTL, token_digest(refresh)),
        )
        conn.execute(
            "INSERT INTO oauth_tokens (token_hash, kind, user_id, client_id, scopes, "
            "expires_at, pair_hash) VALUES (?,?,?,?,?,?,?)",
            (token_digest(refresh), "refresh", user_id, client_id, scope_text,
             now + REFRESH_TTL, token_digest(access)),
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=scope_text,
            refresh_token=refresh,
        )

    # -- refresh ----------------------------------------------------------------------
    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = self._row(refresh_token, "refresh")
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=int(row["expires_at"]),
            subject=str(row["user_id"]),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        granted = scopes or refresh_token.scopes
        with self.db.transaction() as c:
            old = token_digest(refresh_token.token)
            row = c.execute(
                "SELECT pair_hash FROM oauth_tokens WHERE token_hash=? AND kind='refresh'",
                (old,),
            ).fetchone()
            if row is None:
                raise TokenError("invalid_grant", _("Unknown refresh token."))
            c.execute("DELETE FROM oauth_tokens WHERE token_hash IN (?,?)", (old, row["pair_hash"]))
            return self._issue(c, int(refresh_token.subject), client.client_id, granted)

    # -- bearer verification (OAuth access tokens and personal API tokens) -----------------
    def _row(self, token: str, kind: str):
        with self.db.connect() as c:
            return c.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind=? AND expires_at>?",
                (token_digest(token), kind, time.time()),
            ).fetchone()

    async def load_access_token(self, token: str) -> AccessToken | None:
        if token.startswith(API_TOKEN_PREFIX):
            row = self.db.lookup_api_token(token_digest(token))
            if row is None:
                return None
            return AccessToken(
                token=token,
                client_id="api-token",
                scopes=[SCOPE],
                expires_at=None,
                subject=str(row["user_id"]),
            )
        row = self._row(token, "access")
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=int(row["expires_at"]),
            subject=str(row["user_id"]),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        digest = token_digest(token.token)
        with self.db.transaction() as c:
            row = c.execute(
                "SELECT pair_hash FROM oauth_tokens WHERE token_hash=?", (digest,)
            ).fetchone()
            c.execute("DELETE FROM oauth_tokens WHERE token_hash=?", (digest,))
            if row and row["pair_hash"]:
                c.execute("DELETE FROM oauth_tokens WHERE token_hash=?", (row["pair_hash"],))

    # -- housekeeping used by the web UI ---------------------------------------------------
    def revoke_all_for_user(self, user_id: int) -> None:
        with self.db.connect() as c:
            c.execute("DELETE FROM oauth_tokens WHERE user_id=?", (user_id,))
