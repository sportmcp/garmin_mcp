import json
import time

from .conftest import fake_garmin, make_admin, mcp_call, post
from .test_garmin_and_mcp import _new_api_token

GPX = ('<?xml version="1.0"?><gpx><trk><trkseg>'
       + "".join(f'<trkpt lat="45.{i}" lon="5.{i}"><ele>{100+i}</ele><time>2026-01-01T10:00:0{i}Z</time></trkpt>' for i in range(5))
       + "</trkseg></trk></gpx>")


def _setup(client, payload=GPX.encode()):
    make_admin(client)
    uid = client.app_state["db"].get_user_by_name("admin")["id"]
    g = fake_garmin("x")
    g.download_activity.return_value = payload
    client.app_state["pool"]._clients[uid] = g
    return _new_api_token(client), g


def _text(res):
    return res["result"]["content"][0]["text"]


def test_activity_gpx_inline_and_link(client):
    token, g = _setup(client)
    out = json.loads(_text(mcp_call(client, token, "download_activity_file", {"activity_id": 42})))
    assert out["filename"] == "42.gpx" and "<trkpt" in out["content"]
    assert out["summary"]["track_points"] == 5 and out["summary"]["elevation_max_m"] == 104.0
    url = out["download_url"].replace("http://localhost:8000", "")
    r = client.get(url)  # no login needed: the link itself is the secret
    assert r.status_code == 200 and r.text == GPX
    assert "attachment" in r.headers["content-disposition"]
    assert client.get("/files/" + "a" * 32 + "/42.gpx").status_code == 404


def test_long_file_is_paged(client):
    token, _ = _setup(client, ("<gpx>" + "x" * 5000 + "</gpx>").encode())
    first = json.loads(_text(mcp_call(client, token, "download_activity_file",
                                      {"activity_id": 1, "max_chars": 1000})))
    assert len(first["content"]) == 1000 and first["next_offset"] == 1000
    second = json.loads(_text(mcp_call(client, token, "download_activity_file",
                                       {"activity_id": 1, "max_chars": 1000, "offset": 1000})))
    assert second["content_range"] == [1000, 2000]
    no_body = json.loads(_text(mcp_call(client, token, "download_activity_file",
                                        {"activity_id": 1, "include_content": False})))
    assert "content" not in no_body and no_body["download_url"]


def test_links_expire_and_bad_format(client):
    token, _ = _setup(client)
    out = json.loads(_text(mcp_call(client, token, "download_activity_file", {"activity_id": 7})))
    url = out["download_url"].replace("http://localhost:8000", "")
    store = client.app.state.fitness["store"] if "store" in client.app.state.fitness else None
    assert store is not None
    store.ttl = -1
    for meta in store.dir.glob("*.json"):
        d = json.loads(meta.read_text()); d["expires"] = time.time() - 5; meta.write_text(json.dumps(d))
    assert client.get(url).status_code == 404
    assert "Invalid format" in _text(mcp_call(client, token, "download_activity_file",
                                              {"activity_id": 7, "format": "doc"}))


def test_server_side_tools_are_gone(client):
    token, _ = _setup(client)
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})
    from .conftest import sse_json
    names = {t["name"] for t in sse_json(r)["result"]["tools"]}
    assert "download_activity_file" in names and "download_course_gpx" in names
    assert "set_fit_download_dir" not in names


def test_course_gpx_is_returned_not_saved_on_server(client):
    token, g = _setup(client)
    g.client.connectapi.return_value = {
        "courseName": "Boucle <Test>",
        "geoPoints": [{"latitude": 45.1, "longitude": 5.1, "elevation": 200.0},
                      {"latitude": 45.2, "longitude": 5.2, "elevation": 210.0}],
        "coursePoints": [],
    }
    out = json.loads(_text(mcp_call(client, token, "download_course_gpx", {"course_id": 99})))
    assert out["filename"] == "course-99.gpx" and "<trkpt" in out["content"]
    assert out["track_points_count"] == 2 and out["download_url"].endswith("course-99.gpx")
    assert client.get(out["download_url"].replace("http://localhost:8000", "")).status_code == 200
