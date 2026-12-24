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
    with patch("mcp_fitness.strava.request_worker", side_effect=[{"ticket":"test"}, {"state":"connected"}]):
        assert post(client, "/strava", {"action": "verify"}).status_code == 303
        assert "Session Strava vérifiée" in client.get("/strava").text


def test_strava_mcp_owner(client):
    make_admin(client)
    token = _new_api_token(client)
    with patch("mcp_fitness.strava.request_worker", return_value={"title": "Ride"}) as rpc:
        result = mcp_call(client, token, "update_strava_activity", {"activity_id": "12"})
        assert "Supply changes" in str(result)
        rpc.assert_not_called()
        result = mcp_call(client, token, "get_strava_activity", {"activity_id": "12"})
        assert "Ride" in str(result)
        rpc.assert_awaited_once_with("get_strava_activity", {"activity_id": "12"})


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


def test_list_strava_activities_mcp(client):
    make_admin(client)
    token = _new_api_token(client)
    with patch("mcp_fitness.strava.request_worker", return_value={"activities": [{"id": "12"}]}) as rpc:
        result = mcp_call(client, token, "list_strava_activities", {})
        assert "12" in str(result)
        rpc.assert_awaited_once_with("list_strava_activities", {"limit": 10})
        rpc.reset_mock()
        result = mcp_call(client, token, "list_strava_activities", {"limit": 51})
        assert result["result"]["isError"]
        rpc.assert_not_called()


def test_private_service_requires_authentication():
    from starlette.testclient import TestClient
    from strava_mcp.worker import Browser
    with pytest.raises(ValueError):
        Browser("")
    with TestClient(Browser("a" * 64).app()) as worker:
        for path in ("login", "verify", "get_strava_activity", "list_strava_activities", "update_strava_activity"):
            assert worker.post("/" + path).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with worker.websocket_connect("/socket"):
                pass
        worker.headers["Authorization"] = "Bearer " + "a" * 64
        assert worker.post("/finish").status_code == 403
        assert worker.post("/update_strava_activity", json={"activity_id":"../login"}).status_code == 400
        assert worker.post("/get_strava_activity", json={"activity_id":"9", "url":"https://example.org"}).status_code == 400
        with patch("strava_mcp.worker.get_strava_activity", return_value={"title": "Ride"}):
            assert worker.post("/get_strava_activity", json={"activity_id":"9"}).json()["title"] == "Ride"
        with patch("strava_mcp.worker.list_strava_activities", return_value={"activities": []}) as list_activities:
            assert worker.post("/list_strava_activities", json={"limit": 0}).status_code == 400
            assert worker.post("/list_strava_activities", json={"limit": 3}).json() == {"activities": []}
            list_activities.assert_awaited_once_with(3)


def test_desktop_bridge(client, monkeypatch):
    import asyncio
    import socket
    import threading
    import time
    import uvicorn
    from strava_mcp.worker import Browser

    secret = "a" * 64
    worker = Browser(secret)

    async def fake_desktop():
        async def echo(reader, writer):
            writer.write(b"RFB test")
            writer.write(await reader.read(16))
            await writer.drain()
            writer.close()
        async with await asyncio.start_server(echo, "127.0.0.1", 0) as listener:
            worker.port = listener.sockets[0].getsockname()[1]
            worker.state = "ready"
            await worker.finish.wait()

    monkeypatch.setattr(worker, "start", fake_desktop)
    monkeypatch.setenv("STRAVA_SERVICE_TOKEN", secret)
    make_admin(client)
    with socket.socket() as sock, patch("strava_mcp.worker.verify", return_value=True):
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("STRAVA_SERVICE_URL", f"http://127.0.0.1:{sock.getsockname()[1]}")
        server = uvicorn.Server(uvicorn.Config(worker.app(), log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.02)
            assert server.started
            assert post(client, "/strava", {"action": "login"}).status_code == 303
            for _ in range(80):
                if 'id="screen"' in client.get("/strava").text:
                    break
                time.sleep(.05)
            with client.websocket_connect("/strava/socket", headers={"origin": "http://localhost:8000"}) as ws:
                assert ws.receive_bytes() == b"RFB test"
                ws.send_bytes(b"client")
                assert ws.receive_bytes() == b"client"
            post(client, "/strava", {"action": "finish"})
            for _ in range(80):
                if "Session Strava vérifiée" in client.get("/strava").text:
                    break
                time.sleep(.05)
            assert worker.state == "connected"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
