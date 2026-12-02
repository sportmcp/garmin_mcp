import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

from .conftest import fake_garmin, login, make_admin, mcp_call, post

REDIRECT = "http://localhost:9999/callback"


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _register(client):
    r = client.post("/register", json={
        "redirect_uris": [REDIRECT], "client_name": "Claude Test",
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
    })
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def _authorize(client, client_id, challenge, state="st4te"):
    return client.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
    })


def _exchange(client, client_id, code, verifier):
    return client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": client_id, "code_verifier": verifier,
    })


def test_discovery_metadata(client):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].startswith("http://localhost:8000")
    assert meta["registration_endpoint"].endswith("/register")
    prm = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert prm["resource"].endswith("/mcp")


def test_full_oauth_flow_and_refresh(client):
    make_admin(client)
    admin_id = client.app_state["db"].get_user_by_name("admin")["id"]
    client.app_state["pool"]._clients[admin_id] = fake_garmin("Oauth Admin")

    client_id = _register(client)
    verifier, challenge = _pkce()
    r = _authorize(client, client_id, challenge)
    assert r.status_code == 302 and "/oauth/consent?request=" in r.headers["location"]
    consent_path = r.headers["location"].replace("http://localhost:8000", "")

    page = client.get(consent_path)
    assert page.status_code == 200 and "Claude Test" in page.text

    request_id = parse_qs(urlparse(consent_path).query)["request"][0]
    r = post(client, "/oauth/consent", {"request": request_id, "decision": "allow"})
    assert r.status_code == 302
    back = urlparse(r.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == REDIRECT
    query = parse_qs(back.query)
    assert query["state"] == ["st4te"]
    code = query["code"][0]

    # the pending request is single-use
    assert client.get(consent_path).status_code == 400

    bad = _exchange(client, client_id, code, "wrong-verifier-" + "x" * 40)
    assert bad.status_code == 400
    tok = _exchange(client, client_id, code, verifier)
    assert tok.status_code == 200, tok.text
    tokens = tok.json()
    assert tokens["token_type"].lower() == "bearer" and tokens["refresh_token"]

    # code replay is rejected
    assert _exchange(client, client_id, code, verifier).status_code == 400

    res = mcp_call(client, tokens["access_token"], "get_full_name")
    assert json.loads(res["result"]["content"][0]["text"])["full_name"] == "Oauth Admin"

    refreshed = client.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})
    assert refreshed.status_code == 200, refreshed.text
    new = refreshed.json()
    assert new["access_token"] != tokens["access_token"]
    mcp_call(client, tokens["access_token"], "get_full_name", expect=401)  # rotated out
    mcp_call(client, new["access_token"], "get_full_name")
    # old refresh token is dead
    again = client.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id})
    assert again.status_code == 400

    # revocation (the SDK's /revoke endpoint needs a client secret, so call the provider)
    import asyncio

    provider = client.app_state["provider"]
    token = asyncio.run(provider.load_access_token(new["access_token"]))
    asyncio.run(provider.revoke_token(token))
    mcp_call(client, new["access_token"], "get_full_name", expect=401)
    assert asyncio.run(provider.load_refresh_token(
        asyncio.run(provider.get_client(client_id)), new["refresh_token"])) is None


def test_consent_requires_login_and_resumes(client):
    make_admin(client)
    post(client, "/logout")
    client_id = _register(client)
    _, challenge = _pkce()
    consent_path = _authorize(client, client_id, challenge).headers["location"].replace("http://localhost:8000", "")
    r = client.get(consent_path)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    r = post(client, "/login", {"username": "admin", "password": "correct-horse-1",
                                "next": "/oauth/consent?request=" + consent_path.split("=")[1]})
    assert r.headers["location"].startswith("/oauth/consent?request=")
    assert client.get(r.headers["location"]).status_code == 200


def test_denied_consent_returns_access_denied(client):
    make_admin(client)
    client_id = _register(client)
    _, challenge = _pkce()
    consent = _authorize(client, client_id, challenge).headers["location"]
    request_id = parse_qs(urlparse(consent).query)["request"][0]
    r = post(client, "/oauth/consent", {"request": request_id, "decision": "deny"})
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["error"] == ["access_denied"] and q["state"] == ["st4te"]


def test_unregistered_redirect_uri_is_rejected(client):
    client_id = _register(client)
    _, challenge = _pkce()
    r = client.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": "https://evil.example/cb",
        "code_challenge": challenge, "code_challenge_method": "S256"})
    assert r.status_code == 400
