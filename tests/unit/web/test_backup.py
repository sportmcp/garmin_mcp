import io
import json
import sqlite3
import zipfile

from .conftest import login, make_admin, post


def _users_in(db_bytes, tmp_path):
    f = tmp_path / "dl.sqlite3"
    f.write_bytes(db_bytes)
    con = sqlite3.connect(f)
    try:
        return [r[0] for r in con.execute("SELECT username FROM users")]
    finally:
        con.close()


def test_admin_downloads_db_and_full_backup(client, tmp_path):
    make_admin(client)
    pool = client.app_state["pool"]
    d = pool.token_dir(1)
    d.mkdir(parents=True)
    (d / "garmin_tokens.json").write_text(json.dumps({"di_token": "t"}))

    r = post(client, "/admin/backup/db")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert _users_in(r.content, tmp_path) == ["admin"]

    r = post(client, "/admin/backup/full")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(z.namelist()) == ["garmin/1/garmin_tokens.json", "manifest.json", "mcp_fitness.sqlite3"]
    assert json.loads(z.read("garmin/1/garmin_tokens.json")) == {"di_token": "t"}


def test_backup_needs_admin_and_csrf(client):
    make_admin(client)
    post(client, "/admin/users/create", {"username": "bob", "password": "bob-password-12"})
    assert client.post("/admin/backup/db", data={"csrf": "x"}).status_code == 400
    post(client, "/logout")
    login(client, "bob", "bob-password-12")
    post(client, "/account", {"current": "bob-password-12", "new": "bob-password-34", "confirm": "bob-password-34"})
    assert post(client, "/admin/backup/db").status_code == 403
    post(client, "/logout")
    assert post(client, "/admin/backup/db").status_code in (303, 400)  # anonymous: login redirect
