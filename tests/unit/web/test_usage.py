import re

from mcp_fitness.usage import identify

from .conftest import fake_garmin, make_admin, mcp_call, post
from .test_garmin_and_mcp import _new_api_token
from .test_oauth import REDIRECT, _authorize, _exchange, _pkce, _register  # noqa: F401


def test_identify():
    assert identify(None, "claude-code/2.1 (cli)") == "Claude"
    assert identify("ChatGPT", None) == "ChatGPT"
    assert identify(None, "openai-mcp/1.0.0") == "ChatGPT"
    assert identify(None, "gemini-cli/0.9") == "Gemini"
    assert identify(None, "node", "Mon Cursor") == "Cursor"
    assert identify("Widget Co", "x/1") == "Widget Co"
    assert identify(None, "curl/8.5") == "curl"


def test_usage_per_user_and_admin_stats(client):
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    client.app_state["pool"]._clients[uid] = fake_garmin("A")
    token = _new_api_token(client)
    assert client.app_state["db"].usage_for_user(uid) == []

    mcp_call(client, token, "get_full_name", headers={"User-Agent": "claude-code/2.0"})
    mcp_call(client, token, "get_full_name", headers={"User-Agent": "claude-code/2.0"})
    rows = client.app_state["db"].usage_for_user(uid)
    assert [(r["label"], r["requests"]) for r in rows] == [("Claude", 2)]

    page = client.get("/llm").text  # the LLM block shows as connected
    assert re.search(r"<h2>Claude</h2>\s*<p>\s*<span class=\"pill g\">connecté", page)
    assert re.search(r"<h2>Gemini</h2>\s*<p>\s*<span class=\"pill\">non connecté", page)

    users = client.get("/admin/users").text
    assert "Claude" in users and "Garmin connecté" in users and "web :" in users


def test_oauth_client_is_identified_by_registered_name(client):
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    client.app_state["pool"]._clients[uid] = fake_garmin("A")
    from urllib.parse import parse_qs, urlparse

    cid = _register(client)  # registered as "Claude Test"
    verifier, challenge = _pkce()
    consent = _authorize(client, cid, challenge).headers["location"]
    rid = parse_qs(urlparse(consent).query)["request"][0]
    code = parse_qs(urlparse(post(client, "/oauth/consent", {"request": rid, "decision": "allow"})
                             .headers["location"]).query)["code"][0]
    tok = _exchange(client, cid, code, verifier).json()["access_token"]
    mcp_call(client, tok, "get_full_name", headers={"User-Agent": "python-httpx/0.28"})
    rows = client.app_state["db"].usage_for_user(uid)
    assert [(r["label"], r["via"]) for r in rows] == [("Claude", "OAuth")]


def test_llm_page_block_order_and_legacy_url(client):
    make_admin(client)
    assert client.get("/claude").headers["location"] == "/llm"
    page = client.get("/llm").text
    order = [page.index(f"<h2>{n}</h2>") for n in
             ("Claude", "Gemini", "ChatGPT", "Cursor", "VS Code (Copilot)", "Autre client MCP")]
    assert order == sorted(order)
    assert "Configuration LLM" in page


def test_web_login_time_is_recorded(client):
    make_admin(client)  # setup signs the admin in
    assert client.app_state["db"].get_user_by_name("admin")["last_login_at"] is not None
