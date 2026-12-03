import json
import time
from urllib.parse import parse_qs, urlparse

import pytest

from mcp_fitness.config import Settings

from .conftest import make_admin, mcp_call, post
from .test_garmin_and_mcp import _new_api_token


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.headers, self.reason = {}, "reason"

    def json(self):
        return self._body


class FakeStrava:
    """Stands in for the requests session used by stravalib."""

    def __init__(self):
        self.calls = []
        self.api_status = 200
        self.expires_in = 21600
        self.description = "old notes"

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if url.endswith("/oauth/token"):
            return FakeResponse(200, {
                "access_token": f"acc{len(self.calls)}", "refresh_token": "ref1",
                "expires_at": int(time.time()) + self.expires_in,
                "athlete": {"id": 42, "firstname": "Jerome", "lastname": "F"},
            })
        if url.endswith("/oauth/deauthorize"):
            return FakeResponse(200, {})
        if self.api_status != 200:
            return FakeResponse(self.api_status, {"message": "nope"})
        if method == "PUT":
            body = kw.get("json") or {}
            return FakeResponse(200, {"id": 7, "name": "x", "description": self.description, **body})
        if "/streams" in url:
            return FakeResponse(200, {"heartrate": {"data": list(range(2000)), "original_size": 2000}})
        if url.endswith("/athlete/activities"):
            return FakeResponse(200, [{"id": 1, "name": "Run"}])
        if url.endswith("/athlete"):
            return FakeResponse(200, {"id": 42, "firstname": "Jerome"})
        if url.endswith("/stats"):
            return FakeResponse(200, {"biggest_ride_distance": 12.0})
        return FakeResponse(200, {"id": 7, "name": "Run", "description": self.description})

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)


@pytest.fixture
def settings(tmp_path):
    return Settings("http://localhost:8000", tmp_path, "0.0.0.0", 8000,
                    strava_client_id="123", strava_client_secret="sek")


@pytest.fixture
def fake(client):
    f = FakeStrava()
    client.app_state["strava"].session = f
    return f


@pytest.fixture
def client(settings):
    from starlette.testclient import TestClient

    from mcp_fitness.server import create_app

    app = create_app(settings)
    app.state.fitness["strava"] = _find_service(app)
    with TestClient(app, follow_redirects=False) as c:
        c.app_state = app.state.fitness
        yield c


def _find_service(app):
    for route in app.router.routes:
        owner = getattr(getattr(route, "endpoint", None), "__self__", None)
        if owner is not None and getattr(owner, "strava", None) is not None:
            return owner.strava
    raise AssertionError("strava service not wired")


def _connect(client):
    r = post(client, "/strava/connect")
    assert r.status_code == 303
    loc = urlparse(r.headers["location"])
    assert loc.netloc == "www.strava.com" and loc.path == "/oauth/authorize"
    q = parse_qs(loc.query)
    assert q["client_id"] == ["123"] and q["redirect_uri"] == ["http://localhost:8000/strava/callback"]
    assert q["scope"] == ["read,activity:read_all,activity:write,profile:read_all"]
    return q["state"][0]


def test_page_without_configuration(tmp_path):
    from starlette.testclient import TestClient

    from mcp_fitness.server import create_app

    app = create_app(Settings("http://localhost:8000", tmp_path, "0.0.0.0", 8000))
    with TestClient(app, follow_redirects=False) as c:
        c.app_state = app.state.fitness
        make_admin(c)
        assert 'href="/strava"' not in c.get("/").text
        assert "not configured" in c.get("/strava").text


def test_connect_callback_and_disconnect(client, fake):
    make_admin(client)
    assert 'href="/strava"' in client.get("/").text
    state = _connect(client)
    bad = client.get("/strava/callback?code=abc&state=wrong&scope=read,activity:read_all")
    assert bad.status_code == 400
    state = _connect(client)  # a failed attempt discards the pending state
    ok = client.get(f"/strava/callback?code=abc&state={state}&scope=read,activity:read_all,profile:read_all")
    assert ok.status_code == 303
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    row = client.app_state["db"].get_strava(uid)
    assert row["athlete_id"] == 42 and row["athlete_name"] == "Jerome F" and row["refresh_token"] == "ref1"
    assert "Jerome F" in client.get("/strava").text
    post(client, "/strava/disconnect")
    assert client.app_state["db"].get_strava(uid) is None
    assert any(u.endswith("/oauth/deauthorize") for _m, u, _k in fake.calls)


def test_cancelled_authorization(client, fake):
    make_admin(client)
    state = _connect(client)
    r = client.get(f"/strava/callback?error=access_denied&state={state}")
    assert r.status_code == 400 and "cancelled" in r.text


def _text(res):
    return res["result"]["content"][0]["text"]


def _connected(client):
    make_admin(client)
    token = _new_api_token(client)
    client.get(f"/strava/callback?code=abc&state={_connect(client)}&scope=read,activity:read_all,activity:write")
    return token


def test_tools_read_live_and_refresh_token(client, fake):
    make_admin(client)
    token = _new_api_token(client)
    assert "No Strava account is connected" in _text(mcp_call(client, token, "strava_get_athlete"))
    state = _connect(client)
    client.get(f"/strava/callback?code=abc&state={state}&scope=read,activity:read_all")
    out = json.loads(_text(mcp_call(client, token, "strava_list_activities",
                                    {"after": "2026-01-01", "before": "2026-01-31", "limit": 5})))
    assert out[0]["id"] == 1
    call = [(kw) for _m, u, kw in fake.calls if u.endswith("/athlete/activities")][0]
    assert call["params"]["after"] < call["params"]["before"]
    assert call["headers"]["Authorization"].startswith("Bearer acc")
    assert json.loads(_text(mcp_call(client, token, "strava_get_athlete")))["firstname"] == "Jerome"
    # expired access token is refreshed transparently and persisted
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    row = client.app_state["db"].get_strava(uid)
    client.app_state["db"].save_strava(uid, row["access_token"], row["refresh_token"], time.time() - 5)
    mcp_call(client, token, "strava_get_athlete")
    assert sum(1 for _m, u, _k in fake.calls if u.endswith("/oauth/token")) == 2
    assert client.app_state["db"].get_strava(uid)["expires_at"] > time.time()


def test_streams_are_downsampled_and_errors_are_friendly(client, fake):
    token = _connected(client)
    out = json.loads(_text(mcp_call(client, token, "strava_get_activity_streams",
                                    {"activity_id": 1, "max_points": 100})))
    assert len(out["heartrate"]["data"]) == 100 and out["heartrate"]["original_size"] == 2000
    fake.api_status = 429
    assert "rate limit" in _text(mcp_call(client, token, "strava_get_activity", {"activity_id": 1}))
    fake.api_status = 401
    assert "Reconnect" in _text(mcp_call(client, token, "strava_get_activity", {"activity_id": 1}))
    fake.api_status = 404
    assert "Not found" in _text(mcp_call(client, token, "strava_get_activity", {"activity_id": 1}))
    assert "YYYY-MM-DD" in _text(mcp_call(client, token, "strava_list_activities", {"after": "yesterday"}))


def test_strava_tools_are_read_and_follow_permissions(client, fake):
    from mcp_fitness import policy

    assert policy.category_of("strava_get_activity") == "read"
    assert policy.category_of("strava_list_activities") == "read"
    assert policy.category_of("strava_update_activity") == "modify"
    token = _connected(client)
    post(client, "/permissions", {"cat_read": "deny", "tool_strava_get_athlete": "allow"})
    assert "disabled" in _text(mcp_call(client, token, "strava_get_activity", {"activity_id": 1}))
    assert "firstname" in json.loads(_text(mcp_call(client, token, "strava_get_athlete")))


def test_update_activity_sends_json_and_has_no_visibility(client, fake):
    token = _connected(client)
    out = json.loads(_text(mcp_call(client, token, "strava_update_activity",
                                    {"activity_id": 7, "name": "Sortie longue", "description": "RAS", "hide_from_home": True})))
    assert out["name"] == "Sortie longue" and out["description"] == "RAS" and out["hide_from_home"] is True
    put = [(u, kw) for m, u, kw in fake.calls if m == "PUT"][-1]
    assert put[0].endswith("/activities/7")
    assert put[1]["json"] == {"name": "Sortie longue", "description": "RAS", "hide_from_home": True}


def test_update_activity_append_and_validation(client, fake):
    token = _connected(client)
    assert "Nothing to change" in _text(mcp_call(client, token, "strava_update_activity", {"activity_id": 7}))
    mcp_call(client, token, "strava_update_activity", {"activity_id": 7, "description": "added", "append_description": True})
    sent = [kw["json"] for m, u, kw in fake.calls if m == "PUT"][-1]
    assert sent["description"] == "old notes\n\nadded"
    # a modify tool: denied when the "modify" category is switched off
    post(client, "/permissions", {"cat_modify": "deny"})
    assert "disabled" in _text(mcp_call(client, token, "strava_update_activity", {"activity_id": 7, "name": "x"}))
