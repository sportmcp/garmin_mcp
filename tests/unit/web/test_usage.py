import re

from mcp_fitness.usage import identify

from .conftest import fake_garmin, make_admin, mcp_call, post
from .test_garmin_and_mcp import _new_api_token
from .test_oauth import REDIRECT, _authorize, _exchange, _pkce, _register  # noqa: F401


def test_identify():
    assert identify(None, "claude-code/2.1 (cli)") == "Claude"
    assert identify("mistral-mcp-client", None) == "Mistral"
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
    assert re.search(r"<h2>Claude</h2>\s*<p>\s*<span class=\"pill g\">connected", page)
    assert re.search(r"<h2>Gemini</h2>\s*<p>\s*<span class=\"pill\">not connected", page)

    users = client.get("/admin/users").text
    assert "Claude" in users and "Garmin connected" in users and "web:" in users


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
             ("Claude", "Gemini", "ChatGPT", "Cursor", "Mistral (Le Chat)", "VS Code (Copilot)", "Other MCP client")]
    assert order == sorted(order)
    assert "LLM setup" in page


def test_web_login_time_is_recorded(client):
    make_admin(client)  # setup signs the admin in
    assert client.app_state["db"].get_user_by_name("admin")["last_login_at"] is not None


def test_token_button_per_client_and_token_inserted(client):
    make_admin(client)
    page = client.get("/llm").text
    assert "Bearer mcpf_YOUR_TOKEN" in page and "Personal tokens" not in page
    assert page.count('action="/llm/tokens#') >= 4
    r = post(client, "/llm/tokens", {"name": "Gemini CLI", "for": "gemini"})
    token = re.search(r"mcpf_[A-Za-z0-9_\-]+", r.text).group(0)
    assert token != "mcpf_YOUR_TOKEN" and f"Bearer {token}" in r.text and r.text.count(token) >= 5
    assert 'id="gemini-token"' in r.text
    acct = client.get("/account").text
    assert "Gemini CLI" in acct and token not in acct and "Revoke" in acct


def test_icons_are_public_and_declared(client):
    for path, kind in (("/favicon.ico", "image/x-icon"), ("/favicon.svg", "image/svg+xml"),
                       ("/icon.png", "image/png"), ("/apple-touch-icon.png", "image/png")):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind) and r.content
    assert 'href="/favicon.ico"' in client.get("/setup").text


def test_claude_web_instructions_lead_with_screenshots(client):
    make_admin(client)
    page = client.get("/llm").text
    assert page.index("claude.ai") < page.index("<details id=\"claude-code\"") < page.index("claude mcp add")
    for i in range(1, 5):
        assert f"/guides/claude-web-{i}.png" in page
        assert client.get(f"/guides/claude-web-{i}.png").headers["content-type"] == "image/png"
    assert client.get("/guides/missing.png").status_code == 404
    assert client.get("/guides/..%2Fx.png").status_code == 404


def test_csp_allows_own_images(client):
    csp = client.get("/setup").headers["content-security-policy"]
    assert "img-src 'self'" in csp


def test_chatgpt_screenshots_are_shown(client):
    make_admin(client)
    page = client.get("/llm").text
    for i in range(1, 5):
        assert f"/guides/chatgpt-{i}.png" in page
        assert client.get(f"/guides/chatgpt-{i}.png").status_code == 200


def test_mistral_screenshots_are_shown(client):
    make_admin(client)
    page = client.get("/llm").text
    for i in range(1, 5):
        assert f"/guides/mistral-{i}.png" in page
