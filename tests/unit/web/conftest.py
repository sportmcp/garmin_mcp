import json
from unittest.mock import MagicMock

import pytest
from starlette.testclient import TestClient

from mcp_fitness.config import Settings
from mcp_fitness.server import create_app


@pytest.fixture(autouse=True)
def _fresh_sse_event():
    """sse-starlette caches one anyio Event per process; each TestClient has its own loop."""
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None


@pytest.fixture
def settings(tmp_path):
    return Settings("http://localhost:8000", tmp_path, "0.0.0.0", 8000)


@pytest.fixture
def client(settings):
    app = create_app(settings)
    with TestClient(app, follow_redirects=False) as c:
        c.app_state = app.state.fitness
        yield c


def post(client, path, data=None, **kw):
    if "mf_csrf" not in client.cookies:
        client.get("/setup" if client.app_state["db"].count_users() == 0 else "/login")
    form = dict(data or {})
    form["csrf"] = client.cookies.get("mf_csrf")
    return client.post(path, data=form, **kw)


def make_admin(client, username="admin", password="correct-horse-1"):
    r = post(client, "/setup", {"username": username, "password": password, "confirm": password})
    assert r.status_code == 303, r.text
    return r


def login(client, username, password):
    return post(client, "/login", {"username": username, "password": password, "next": "/"})


def fake_garmin(name):
    g = MagicMock()
    g.get_full_name.return_value = name
    return g


def sse_json(response):
    """JSON body of a (possibly SSE-framed) MCP response."""
    if not response.headers["content-type"].startswith("text/event-stream"):
        return response.json()
    # not splitlines(): tool descriptions may hold U+2028 and friends
    line = next(l for l in response.text.split("\n") if l.startswith("data: "))
    return json.loads(line[6:].rstrip("\r"))


def mcp_call(client, token, tool, args=None, expect=200, headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args or {}}}
    r = client.post(
        "/mcp", json=body,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/json, text/event-stream", **(headers or {})},
    )
    assert r.status_code == expect, r.text
    if expect != 200:
        return r
    return sse_json(r)
