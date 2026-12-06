"""Backups of the database (and optionally the Garmin tokens) to an S3 bucket.

Works with any S3-compatible store (Garage, MinIO, ...): path-style addressing and
a fixed dummy region, so only an endpoint, a bucket and a key pair are needed.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from urllib.parse import urlparse

from . import VERSION
from .i18n import _

CONFIG_KEY, LAST_KEY = "backup_s3", "backup_last"
NAME_RE = re.compile(r"mcp-fitness-\d{8}-\d{6}\.zip$")
RETRY_AFTER_FAILURE = 3600


class BackupError(Exception):
    """A failure whose message is safe to show to the administrator."""


@dataclass
class BackupConfig:
    endpoint: str = ""
    bucket: str = ""
    access_key: str = ""
    secret_key: str = ""
    prefix: str = "mcp-fitness/"
    verify_tls: bool = True
    include_tokens: bool = True
    interval_hours: int = 24  # 0 = no automatic backup
    keep: int = 14  # 0 = never delete old backups

    @property
    def usable(self) -> bool:
        return bool(self.endpoint and self.bucket and self.access_key and self.secret_key)


def load_config(db) -> BackupConfig:
    try:
        raw = json.loads(db.get_setting(CONFIG_KEY) or "{}")
    except ValueError:
        raw = {}
    known = {f.name for f in fields(BackupConfig)}
    return BackupConfig(**{k: v for k, v in raw.items() if k in known})


def save_config(db, cfg: BackupConfig) -> None:
    db.set_setting(CONFIG_KEY, json.dumps(asdict(cfg)))


def load_last(db) -> dict | None:
    try:
        return json.loads(db.get_setting(LAST_KEY) or "null")
    except ValueError:
        return None


def validate(cfg: BackupConfig) -> str | None:
    """A user-facing problem with the settings, or None."""
    if cfg.endpoint:
        u = urlparse(cfg.endpoint)
        if u.scheme not in ("http", "https") or not u.netloc:
            return _("The endpoint must be a URL such as http://nas.local:3900.")
    if cfg.interval_hours < 0 or cfg.keep < 0:
        return _("Interval and retention cannot be negative.")
    if cfg.interval_hours and not cfg.usable:
        return _("Fill in the endpoint, bucket and keys to enable automatic backups.")
    return None


def build_archive(db, garmin_dir: Path, dest: Path, include_tokens: bool = True) -> None:
    """Zip a consistent database snapshot (+ per-user Garmin tokens) into ``dest``."""
    with tempfile.TemporaryDirectory(prefix="mf-snap-") as tmp:
        snap = Path(tmp) / "mcp_fitness.sqlite3"
        db.snapshot(snap)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "mcp_fitness.sqlite3")
            z.writestr("manifest.json", json.dumps({"version": VERSION, "created": time.time(), "tokens": include_tokens}))
            if include_tokens:
                for f in sorted(Path(garmin_dir).glob("*/garmin_tokens.json")):
                    z.write(f, f"garmin/{f.parent.name}/{f.name}")


def make_client(cfg: BackupConfig):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=cfg.endpoint,
        aws_access_key_id=cfg.access_key,
        aws_secret_access_key=cfg.secret_key,
        region_name="garage",
        verify=cfg.verify_tls,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"max_attempts": 2},
            connect_timeout=10,
            read_timeout=60,
        ),
    )


class BackupService:
    def __init__(self, settings, db, client_factory=make_client):
        self.s, self.db, self.factory = settings, db, client_factory
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- operations ------------------------------------------------------------
    def _explain(self, error: Exception) -> str:
        return _("S3 error: {error}").format(error=f"{type(error).__name__}: {str(error)[:200]}")

    def test(self, cfg: BackupConfig) -> None:
        if not cfg.usable:
            raise BackupError(_("Fill in the endpoint, bucket and keys first."))
        try:
            client = self.factory(cfg)
            client.head_bucket(Bucket=cfg.bucket)
            client.list_objects_v2(Bucket=cfg.bucket, Prefix=cfg.prefix, MaxKeys=1)
        except Exception as exc:  # noqa: BLE001 - botocore raises many families
            raise BackupError(self._explain(exc)) from exc

    def run(self, cfg: BackupConfig | None = None) -> dict:
        """Upload one backup now; records and returns the outcome."""
        cfg = cfg or load_config(self.db)
        if not self._lock.acquire(blocking=False):
            raise BackupError(_("A backup is already running."))
        try:
            result = {"time": time.time(), "ok": False, "message": "", "key": None, "size": 0}
            workdir = Path(tempfile.mkdtemp(prefix="mf-backup-"))
            try:
                if not cfg.usable:
                    raise BackupError(_("Fill in the endpoint, bucket and keys first."))
                name = f"mcp-fitness-{time.strftime('%Y%m%d-%H%M%S')}.zip"
                path = workdir / name
                build_archive(self.db, self.s.garmin_dir, path, cfg.include_tokens)
                key = f"{cfg.prefix.lstrip('/')}{name}"
                client = self.factory(cfg)
                client.upload_file(str(path), cfg.bucket, key)
                result.update(ok=True, key=key, size=path.stat().st_size, message=_("Backup uploaded."))
                pruned = self._prune(client, cfg)
                if pruned:
                    result["message"] = _("Backup uploaded; {n} old backup(s) deleted.").format(n=pruned)
            except BackupError as exc:
                result["message"] = str(exc)
            except Exception as exc:  # noqa: BLE001
                result["message"] = self._explain(exc)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
            self.db.set_setting(LAST_KEY, json.dumps(result))
            return result
        finally:
            self._lock.release()

    def _prune(self, client, cfg: BackupConfig) -> int:
        if cfg.keep <= 0:
            return 0
        prefix = cfg.prefix.lstrip("/")
        keys = []
        token = None
        while True:
            kw = {"Bucket": cfg.bucket, "Prefix": prefix}
            if token:
                kw["ContinuationToken"] = token
            page = client.list_objects_v2(**kw)
            keys += [o["Key"] for o in page.get("Contents", []) if NAME_RE.search(o["Key"].rsplit("/", 1)[-1])]
            token = page.get("NextContinuationToken")
            if not page.get("IsTruncated") or not token:
                break
        old = sorted(keys)[: -cfg.keep]
        for i in range(0, len(old), 1000):
            client.delete_objects(
                Bucket=cfg.bucket, Delete={"Objects": [{"Key": k} for k in old[i : i + 1000]], "Quiet": True}
            )
        return len(old)

    # -- scheduling ------------------------------------------------------------
    def due(self, now: float | None = None) -> bool:
        cfg = load_config(self.db)
        if not cfg.usable or cfg.interval_hours <= 0:
            return False
        last = load_last(self.db)
        if not last:
            return True
        wait = cfg.interval_hours * 3600 if last.get("ok") else min(RETRY_AFTER_FAILURE, cfg.interval_hours * 3600)
        return (now or time.time()) - last["time"] >= wait

    def run_if_due(self) -> dict | None:
        return self.run() if self.due() else None

    def start_scheduler(self, poll_seconds: int = 60) -> None:
        if self._thread is not None:
            return

        def loop():
            while not self._stop.wait(poll_seconds):
                try:
                    self.run_if_due()
                except Exception:  # noqa: BLE001 - never kill the scheduler
                    pass

        self._thread = threading.Thread(target=loop, name="backup-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
