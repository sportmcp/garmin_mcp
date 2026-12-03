import base64
import json
import re
from unittest.mock import MagicMock

import pytest

from mcp_fitness import garmin_pool

from .conftest import fake_garmin, login, make_admin, mcp_call, post, sse_json


def _make_user(client, name, password="user-password-1"):
    post(client, "/admin/users/create", {"username": name, "password": password})
    return client.app_state["db"].get_user_by_name(name)["id"]


def _new_api_token(client, name="t"):
    r = post(client, "/llm/tokens", {"name": name})
    assert r.status_code == 200
    return re.search(r'id="tk-[a-z-]+">(mcpf_[^<]+)<', r.text).group(1)


# ------------------------------------------------------------------ Garmin linking
class FakeGarminLib:
    """Replaces garminconnect.Garmin inside garmin_pool."""

    needs_mfa = False
    dumped = []

    def __init__(self, email=None, password=None, is_cn=False, return_on_mfa=False):
        self.client = MagicMock()
        self.client.login.return_value = ("needs_mfa", {"s": 1}) if self.needs_mfa else (None, None)
        self.client.dump.side_effect = self._dump
        self.display_name = "dn"

    @staticmethod
    def _dump(path):
        import os
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "garmin_tokens.json"), "w") as fh:
            json.dump({"di_token": "a", "di_refresh_token": "b", "di_client_id": "c"}, fh)

    def resume_login(self, state, code):
        if code != "123456":
            raise garmin_pool.GarminConnectAuthenticationError("bad code")
        return None, None

    def login(self, tokenstore=None):
        return None, None

    def get_full_name(self):
        return "Jane Runner"


def test_garmin_connect_without_mfa(client, monkeypatch):
    monkeypatch.setattr(garmin_pool, "Garmin", FakeGarminLib)
    monkeypatch.setattr(FakeGarminLib, "needs_mfa", False)
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    r = post(client, "/garmin/connect", {"email": "me@x.fr", "password": "pw"})
    assert r.status_code == 200 and "Jane Runner" in r.text
    assert client.app_state["pool"].is_connected(uid)
    post(client, "/garmin/disconnect")
    assert not client.app_state["pool"].is_connected(uid)


def test_garmin_connect_with_mfa(client, monkeypatch):
    monkeypatch.setattr(garmin_pool, "Garmin", FakeGarminLib)
    monkeypatch.setattr(FakeGarminLib, "needs_mfa", True)
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    r = post(client, "/garmin/connect", {"email": "me@x.fr", "password": "pw"})
    handle = re.search(r'name="handle" value="([^"]+)"', r.text).group(1)
    assert not client.app_state["pool"].is_connected(uid)

    bad = post(client, "/garmin/mfa", {"handle": handle, "code": "000000"})
    assert bad.status_code == 400  # a wrong code burns the pending login

    r = post(client, "/garmin/connect", {"email": "me@x.fr", "password": "pw"})
    handle = re.search(r'name="handle" value="([^"]+)"', r.text).group(1)
    ok = post(client, "/garmin/mfa", {"handle": handle, "code": "123456"})
    assert "Jane Runner" in ok.text and client.app_state["pool"].is_connected(uid)


def test_mfa_handle_is_bound_to_the_user(client, monkeypatch):
    monkeypatch.setattr(garmin_pool, "Garmin", FakeGarminLib)
    monkeypatch.setattr(FakeGarminLib, "needs_mfa", True)
    make_admin(client)
    _make_user(client, "mallory", "mallory-pass-1")
    r = post(client, "/garmin/connect", {"email": "me@x.fr", "password": "pw"})
    handle = re.search(r'name="handle" value="([^"]+)"', r.text).group(1)
    post(client, "/logout")
    post(client, "/login", {"username": "mallory", "password": "mallory-pass-1", "next": "/"})
    post(client, "/account", {"current": "mallory-pass-1", "new": "mallory-pass-2", "confirm": "mallory-pass-2"})
    r = post(client, "/garmin/mfa", {"handle": handle, "code": "123456"})
    assert r.status_code == 400


def test_import_token_formats(client, monkeypatch):
    monkeypatch.setattr(garmin_pool, "Garmin", FakeGarminLib)
    make_admin(client)
    blob = json.dumps({"di_token": "t", "di_refresh_token": "r", "di_client_id": "c"})
    for text in (blob, base64.b64encode(blob.encode()).decode()):
        r = post(client, "/garmin/import", {"tokens": text})
        assert "Token imported" in r.text
    assert post(client, "/garmin/import", {"tokens": "garbage"}).status_code == 400


# ------------------------------------------------------------------ MCP endpoint
def test_mcp_requires_authentication(client):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    assert "resource_metadata" in r.headers["www-authenticate"]
    assert mcp_call(client, "mcpf_not-a-real-token", "get_full_name", expect=401)


def test_each_user_reaches_only_their_own_garmin(client):
    make_admin(client)
    admin_id = client.app_state["db"].get_user_by_name("admin")["id"]
    admin_token = _new_api_token(client)
    bob_id = _make_user(client, "bob", "bob-password-12")
    post(client, "/logout")
    post(client, "/login", {"username": "bob", "password": "bob-password-12", "next": "/"})
    post(client, "/account", {"current": "bob-password-12", "new": "bob-password-34", "confirm": "bob-password-34"})
    bob_token = _new_api_token(client)

    pool = client.app_state["pool"]
    pool._clients[admin_id] = fake_garmin("Alice Admin")
    pool._clients[bob_id] = fake_garmin("Bob Builder")

    def full_name(token):
        res = mcp_call(client, token, "get_full_name")
        return json.loads(res["result"]["content"][0]["text"])["full_name"]

    for _ in range(3):  # interleave to catch any context leakage
        assert full_name(admin_token) == "Alice Admin"
        assert full_name(bob_token) == "Bob Builder"


def test_tool_reports_missing_garmin_link(client):
    make_admin(client)
    token = _new_api_token(client)
    res = mcp_call(client, token, "get_full_name")
    assert "Garmin" in res["result"]["content"][0]["text"]
    assert "connect" in res["result"]["content"][0]["text"].lower()


def test_revoked_and_deleted_tokens_stop_working(client):
    make_admin(client)
    token = _new_api_token(client)
    tid = client.app_state["db"].list_api_tokens(1)[0]["id"]
    mcp_call(client, token, "get_full_name")
    post(client, f"/llm/tokens/{tid}/delete")
    mcp_call(client, token, "get_full_name", expect=401)

    bob_id = _make_user(client, "bob", "bob-password-12")
    post(client, "/logout")
    post(client, "/login", {"username": "bob", "password": "bob-password-12", "next": "/"})
    post(client, "/account", {"current": "bob-password-12", "new": "bob-password-34", "confirm": "bob-password-34"})
    bob_token = _new_api_token(client)
    post(client, "/logout")
    login(client, "admin", "correct-horse-1")
    mcp_call(client, bob_token, "get_full_name")
    post(client, f"/admin/users/{bob_id}/delete")
    mcp_call(client, bob_token, "get_full_name", expect=401)


def test_all_upstream_tools_are_registered(client):
    make_admin(client)
    token = _new_api_token(client)
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {token}",
                             "Accept": "application/json, text/event-stream"})
    names = {t["name"] for t in sse_json(r)["result"]["tools"]}
    assert len(names) > 100 and {"get_full_name", "get_activities"} <= names
