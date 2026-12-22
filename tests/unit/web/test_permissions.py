import json

from mcp_fitness import policy

from .conftest import fake_garmin, make_admin, mcp_call, post
from .test_garmin_and_mcp import _new_api_token


def _text(res):
    return res["result"]["content"][0]["text"]


def test_classification_is_complete_and_fail_closed():
    assert policy.category_of("get_activities") == "read"
    assert policy.category_of("download_activity_file") == "read"
    assert policy.category_of("create_run_workout") == "write"
    assert policy.category_of("set_activity_name") == "modify"
    assert policy.category_of("delete_workout") == "delete"
    assert policy.category_of("unschedule_workout") == "delete"
    assert policy.category_of("brand_new_tool") == "modify"  # unknown never counts as read


def test_every_registered_tool_is_classified_upstream(client):
    from garmin_mcp.tool_annotations import ALL_ANNOTATED_TOOLS

    make_admin(client)
    token = _new_api_token(client)
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {token}",
                             "Accept": "application/json, text/event-stream"})
    from .conftest import sse_json

    tools = {t["name"]: t for t in sse_json(r)["result"]["tools"]}
    assert tools["get_strava_activity"]["annotations"]["readOnlyHint"] is True
    assert tools["update_strava_activity"]["annotations"]["destructiveHint"] is True
    assert policy.category_of("get_strava_activity") == "read"
    assert policy.category_of("update_strava_activity") == "modify"
    assert tools["find_strava_activity"]["annotations"]["readOnlyHint"] is True
    assert policy.category_of("find_strava_activity") == "read"
    names = set(tools) - {"find_strava_activity", "get_strava_activity", "update_strava_activity"}
    assert not set(names) - ALL_ANNOTATED_TOOLS, "classify new upstream tools"


def test_resolution_order():
    assert policy.is_allowed("delete_workout", {}, {}) is False  # default
    assert policy.is_allowed("delete_workout", {"delete": True}, {}) is True  # category
    assert policy.is_allowed("delete_workout", {"delete": True}, {"delete_workout": False}) is False
    assert policy.is_allowed("get_activities", {"read": False}, {"get_activities": True}) is True


def test_denied_tool_stays_listed_and_answers_with_link(client):
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    client.app_state["pool"]._clients[uid] = fake_garmin("Alice")
    token = _new_api_token(client)
    # delete is denied by default, but still listed
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {token}",
                             "Accept": "application/json, text/event-stream"})
    from .conftest import sse_json

    assert "delete_workout" in {t["name"] for t in sse_json(r)["result"]["tools"]}
    text = _text(mcp_call(client, token, "delete_workout", {"workout_id": "1"}))
    assert "disabled" in text and "/permissions#delete_workout" in text
    client.app_state["pool"]._clients[uid].client.delete_workout.assert_not_called()
    # reads still work
    assert json.loads(_text(mcp_call(client, token, "get_full_name")))["full_name"] == "Alice"


def test_permissions_page_saves_and_applies(client):
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    client.app_state["pool"]._clients[uid] = fake_garmin("Alice")
    token = _new_api_token(client)
    page = client.get("/permissions").text
    assert 'id="delete_workout"' in page and 'name="cat_delete"' in page
    data = {"cat_read": "deny", "cat_write": "allow", "cat_modify": "allow", "cat_delete": "allow",
            "tool_get_full_name": "allow"}
    r = post(client, "/permissions", data)
    assert r.status_code in (200, 302, 303)
    cats, tools = client.app_state["db"].permissions_for(uid)
    assert cats["read"] is False and cats["delete"] is True and tools == {"get_full_name": True}
    assert json.loads(_text(mcp_call(client, token, "get_full_name")))["full_name"] == "Alice"  # override
    assert "disabled" in _text(mcp_call(client, token, "get_stats", {"date": "2026-01-01"}))  # category denied


def test_permissions_are_per_user(client):
    make_admin(client)
    token = _new_api_token(client)
    post(client, "/permissions", {"cat_read": "deny"})
    post(client, "/admin/users/create", {"username": "bob", "password": "bob-password-12"})
    bob = client.app_state["db"].get_user_by_name("bob")["id"]
    assert client.app_state["db"].permissions_for(bob) == ({}, {})
    assert "disabled" in _text(mcp_call(client, token, "get_full_name"))
