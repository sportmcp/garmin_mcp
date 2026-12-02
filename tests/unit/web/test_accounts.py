import re

from .conftest import login, make_admin, post


def test_first_run_goes_to_setup_then_locks(client):
    assert client.get("/").headers["location"] == "/setup"
    assert client.get("/login").headers["location"] == "/setup"
    assert client.get("/setup").status_code == 200
    make_admin(client)
    assert client.get("/setup").headers["location"] == "/login"
    # setup can no longer be used to mint a second admin
    other = post(client, "/setup", {"username": "evil", "password": "x" * 12, "confirm": "x" * 12})
    assert other.headers["location"] == "/login"
    assert client.get("/").status_code == 200  # still logged in as the admin


def test_setup_validation(client):
    r = post(client, "/setup", {"username": "a", "password": "short", "confirm": "short"})
    assert r.status_code == 400
    r = post(client, "/setup", {"username": "admin", "password": "long-enough-1", "confirm": "nope-nope-12"})
    assert r.status_code == 400 and "ne correspondent pas" in r.text


def test_csrf_required(client):
    client.get("/setup")
    r = client.post("/setup", data={"username": "admin", "password": "long-enough-1", "confirm": "long-enough-1"})
    assert r.status_code == 400
    r = client.post("/setup", data={"username": "admin", "password": "long-enough-1",
                                    "confirm": "long-enough-1", "csrf": "forged"})
    assert r.status_code == 400


def test_cross_origin_post_rejected(client):
    client.get("/setup")
    r = client.post("/setup", data={"csrf": client.cookies["mf_csrf"], "username": "admin",
                                    "password": "long-enough-1", "confirm": "long-enough-1"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 400


def test_login_logout_and_bad_password(client):
    make_admin(client)
    post(client, "/logout")
    assert client.get("/").headers["location"].startswith("/login")
    assert login(client, "admin", "wrong").status_code == 401
    assert login(client, "nobody", "wrong").status_code == 401
    ok = login(client, "ADMIN", "correct-horse-1")  # usernames are case-insensitive
    assert ok.status_code == 303
    assert client.get("/").status_code == 200


def test_login_redirect_target_is_local_only(client):
    make_admin(client)
    post(client, "/logout")
    r = post(client, "/login", {"username": "admin", "password": "correct-horse-1", "next": "//evil.example"})
    assert r.headers["location"] == "/"


def test_login_throttle(client):
    make_admin(client)
    post(client, "/logout")
    for _ in range(8):
        assert login(client, "admin", "bad").status_code == 401
    assert login(client, "admin", "correct-horse-1").status_code == 429


def test_admin_user_lifecycle(client):
    make_admin(client)
    r = post(client, "/admin/users/create", {"username": "alice", "password": ""})
    assert r.status_code == 200
    temp = re.search(r'id="pw">([^<]+)<', r.text).group(1)
    alice = client.app_state["db"].get_user_by_name("alice")
    assert alice["must_change_password"] == 1 and not alice["is_admin"]

    # duplicate / invalid names
    assert post(client, "/admin/users/create", {"username": "Alice"}).status_code == 400
    assert post(client, "/admin/users/create", {"username": "a b"}).status_code == 400

    # alice logs in with the temp password and is forced to change it
    post(client, "/logout")
    assert login(client, "alice", temp).status_code == 303
    assert client.get("/garmin").headers["location"] == "/account"
    r = post(client, "/account", {"current": temp, "new": "brand-new-pass-1", "confirm": "brand-new-pass-1"})
    assert r.status_code == 303
    assert client.get("/garmin").status_code == 200
    # alice is not an admin
    assert client.get("/admin/users").status_code == 403
    assert post(client, "/admin/users/create", {"username": "bob"}).status_code == 403
    post(client, "/logout")

    # admin resets, then sets, then deletes
    login(client, "admin", "correct-horse-1")
    uid = alice["id"]
    r = post(client, f"/admin/users/{uid}/reset")
    new_temp = re.search(r'id="pw">([^<]+)<', r.text).group(1)
    assert new_temp != temp
    assert post(client, f"/admin/users/{uid}/password", {"password": "short"}).status_code == 400
    assert post(client, f"/admin/users/{uid}/password", {"password": "chosen-by-admin-1"}).status_code == 303
    post(client, "/logout")
    assert login(client, "alice", new_temp).status_code == 401
    assert login(client, "alice", "chosen-by-admin-1").status_code == 303
    post(client, "/logout")

    login(client, "admin", "correct-horse-1")
    assert post(client, f"/admin/users/{uid}/delete").status_code == 303
    assert client.app_state["db"].get_user_by_name("alice") is None


def test_cannot_delete_self_or_demote_last_admin(client):
    make_admin(client)
    admin = client.app_state["db"].get_user_by_name("admin")
    assert post(client, f"/admin/users/{admin['id']}/delete").status_code == 400
    assert post(client, f"/admin/users/{admin['id']}/admin", {"make_admin": "0"}).status_code == 400
    assert client.app_state["db"].get_user(admin["id"])["is_admin"] == 1


def test_password_change_logs_out_other_sessions(client):
    from starlette.testclient import TestClient

    make_admin(client)
    other = TestClient(client.app, follow_redirects=False)
    other.app_state = client.app_state
    assert login(other, "admin", "correct-horse-1").status_code == 303
    assert other.get("/").status_code == 200
    post(client, "/account", {"current": "correct-horse-1", "new": "another-pass-12", "confirm": "another-pass-12"})
    assert other.get("/").status_code == 303  # session revoked
    assert client.get("/").status_code == 200


def test_version_in_header_and_public_changelog(client):
    from mcp_fitness import VERSION

    assert isinstance(VERSION, int) and VERSION >= 3
    assert f"v{VERSION}" in client.get("/changelog").text  # public, even before setup
    make_admin(client)
    home = client.get("/").text
    assert f'href="/changelog"' in home and f"v{VERSION}" in home
    page = client.get("/changelog").text
    assert "Journal des modifications" in page and "Service web multi-utilisateurs" in page


def test_changelog_head_matches_version():
    from mcp_fitness import VERSION
    from mcp_fitness.changelog import CHANGELOG

    assert CHANGELOG[0]["version"] == VERSION
