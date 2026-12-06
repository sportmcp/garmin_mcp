import io
import json
import time
import zipfile

import pytest

from mcp_fitness.backup import BackupConfig, load_config, load_last, save_config

from .conftest import make_admin, post

FORM = {
    "endpoint": "http://nas.local:3900", "bucket": "bk", "access_key": "AK", "secret_key": "SK",
    "prefix": "mcp/", "interval_hours": "24", "keep": "2", "include_tokens": "1", "verify_tls": "1",
}


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.fail = None

    def _check(self):
        if self.fail:
            raise RuntimeError(self.fail)

    def head_bucket(self, Bucket):
        self._check()

    def upload_file(self, filename, bucket, key):
        self._check()
        self.objects[key] = open(filename, "rb").read()

    def list_objects_v2(self, Bucket, Prefix="", MaxKeys=1000, ContinuationToken=None):
        self._check()
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


@pytest.fixture
def s3(client):
    fake = FakeS3()
    client.app_state["backup"].factory = lambda cfg: fake
    make_admin(client)
    return fake


def test_page_settings_and_secret_is_kept(client, s3):
    assert "Backup to an S3 bucket" in client.get("/admin/backup").text
    r = post(client, "/admin/backup/settings", FORM)
    assert r.status_code == 303
    cfg = load_config(client.app_state["db"])
    assert (cfg.endpoint, cfg.bucket, cfg.secret_key, cfg.keep) == ("http://nas.local:3900", "bk", "SK", 2)
    page = client.get("/admin/backup").text
    assert "SK" not in page and "(unchanged)" in page
    post(client, "/admin/backup/settings", {**FORM, "secret_key": "", "bucket": "other"})
    cfg = load_config(client.app_state["db"])
    assert cfg.secret_key == "SK" and cfg.bucket == "other"


def test_settings_validation(client, s3):
    r = post(client, "/admin/backup/settings", {**FORM, "endpoint": "nas.local"})
    assert r.status_code == 400 and "must be a URL" in r.text
    r = post(client, "/admin/backup/settings", {**FORM, "bucket": ""})
    assert r.status_code == 400 and "Fill in" in r.text
    assert load_config(client.app_state["db"]).endpoint == ""


def test_connection_test(client, s3):
    assert "works" in post(client, "/admin/backup/test", FORM).text
    s3.fail = "AccessDenied"
    r = post(client, "/admin/backup/test", FORM)
    assert r.status_code == 400 and "AccessDenied" in r.text


def test_run_uploads_archive_and_prunes(client, s3):
    pool = client.app_state["pool"]
    d = pool.token_dir(1)
    d.mkdir(parents=True)
    (d / "garmin_tokens.json").write_text(json.dumps({"di_token": "t"}))
    post(client, "/admin/backup/settings", FORM)
    s3.objects["mcp/mcp-fitness-20200101-000000.zip"] = b"old1"
    s3.objects["mcp/mcp-fitness-20200102-000000.zip"] = b"old2"
    s3.objects["mcp/notes.txt"] = b"unrelated"
    r = post(client, "/admin/backup/run")
    assert r.status_code == 303
    keys = sorted(s3.objects)
    assert "mcp/notes.txt" in keys and "mcp/mcp-fitness-20200101-000000.zip" not in keys
    new = [k for k in keys if "2026" in k or k not in ("mcp/notes.txt", "mcp/mcp-fitness-20200102-000000.zip")][0]
    z = zipfile.ZipFile(io.BytesIO(s3.objects[new]))
    assert sorted(z.namelist()) == ["garmin/1/garmin_tokens.json", "manifest.json", "mcp_fitness.sqlite3"]
    last = load_last(client.app_state["db"])
    assert last["ok"] and last["key"] == new
    assert "Last backup" in client.get("/admin/backup").text


def test_run_without_tokens_and_failure_is_recorded(client, s3):
    d = client.app_state["pool"].token_dir(1)
    d.mkdir(parents=True)
    (d / "garmin_tokens.json").write_text("{}")
    post(client, "/admin/backup/settings", {k: v for k, v in FORM.items() if k != "include_tokens"})
    post(client, "/admin/backup/run")
    z = zipfile.ZipFile(io.BytesIO(next(iter(s3.objects.values()))))
    assert "garmin/1/garmin_tokens.json" not in z.namelist()
    s3.fail = "boom"
    r = post(client, "/admin/backup/run")
    assert r.status_code == 400 and "boom" in r.text
    assert load_last(client.app_state["db"])["ok"] is False


def test_schedule_due_logic(client, s3):
    svc, db = client.app_state["backup"], client.app_state["db"]
    assert not svc.due()  # not configured
    save_config(db, BackupConfig("http://x", "b", "a", "s", interval_hours=24))
    assert svc.due()  # never ran
    assert svc.run_if_due()["ok"]
    assert not svc.due() and svc.run_if_due() is None
    assert svc.due(time.time() + 25 * 3600)
    s3.fail = "down"
    svc.run()
    assert not svc.due(time.time() + 600) and svc.due(time.time() + 3700)  # retry after an hour
    save_config(db, BackupConfig("http://x", "b", "a", "s", interval_hours=0))
    assert not svc.due(time.time() + 10**6)  # automatic backups disabled


def test_backup_pages_need_admin_and_csrf(client, s3):
    post(client, "/admin/users/create", {"username": "bob", "password": "bob-password-12"})
    assert client.post("/admin/backup/run", data={"csrf": "x"}).status_code == 400
    post(client, "/logout")
    from .conftest import login

    login(client, "bob", "bob-password-12")
    assert client.get("/admin/backup").status_code in (303, 403)
    assert post(client, "/admin/backup/run").status_code in (303, 403)
