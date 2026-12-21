from unittest.mock import patch

import pytest
from starlette.websockets import WebSocketDisconnect

from .conftest import make_admin, post, mcp_call
from .test_garmin_and_mcp import _new_api_token


def test_strava_web(client):
    assert client.get("/strava").status_code == 303
    make_admin(client)
    assert 'href="/strava"' in client.get("/").text
    assert "Se connecter" in client.get("/strava").text
    assert client.post("/strava", data={"action": "login"}).status_code == 400
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/strava/socket", headers={"origin": "https://other.test"}):
            pass
    with patch("mcp_fitness.strava.verify", return_value=True):
        assert post(client, "/strava", {"action": "verify"}).status_code == 303
        assert "Session Strava vérifiée" in client.get("/strava").text


def test_strava_mcp_owner(client):
    make_admin(client)
    token = _new_api_token(client)
    with patch("strava_mcp.open_editor") as editor:
        from strava_mcp import session
        with patch.object(session, "page") as browser:
            result = mcp_call(client, token, "update_strava_activity", {"activity_id": "12"})
            assert "Supply changes" in str(result)
            browser.assert_not_called()
            editor.assert_not_called()


def test_second_admin_denied(client):
    from .conftest import login
    make_admin(client)
    db = client.app_state["db"]
    db.create_user("second", db.get_user(1)["password_hash"], is_admin=True)
    post(client, "/logout")
    assert login(client, "second", "correct-horse-1").status_code == 303
    assert client.get("/strava").status_code == 403
    token = _new_api_token(client)
    result = mcp_call(client, token, "get_strava_activity", {"activity_id": "123"})
    assert "reserved for the original administrator" in str(result)
