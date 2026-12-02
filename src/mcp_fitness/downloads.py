"""Short-lived, unguessable download links for files produced by MCP tools.

Upstream download tools write to the server's disk, which a remote LLM can never
read. These links let the user (or an assistant with web access) fetch the file
over HTTPS instead; the file is also returned inline by the tools when small.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path

TTL_SECONDS = 3600


def safe_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "file"
    return name[:100]


class DownloadStore:
    def __init__(self, directory: Path, ttl: int = TTL_SECONDS):
        self.dir = Path(directory)
        self.ttl = ttl
        self.dir.mkdir(parents=True, exist_ok=True)

    def put(self, filename: str, data: bytes, mime: str) -> str:
        self.purge()
        token = secrets.token_urlsafe(24)
        (self.dir / f"{token}.bin").write_bytes(data)
        (self.dir / f"{token}.json").write_text(json.dumps({
            "name": safe_filename(filename), "mime": mime,
            "expires": time.time() + self.ttl,
        }))
        return token

    def get(self, token: str):
        """(path, name, mime) while the link is valid, else None."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token):
            return None
        try:
            meta = json.loads((self.dir / f"{token}.json").read_text())
        except (OSError, ValueError):
            return None
        if meta["expires"] < time.time():
            self.purge()
            return None
        return self.dir / f"{token}.bin", meta["name"], meta["mime"]

    def purge(self) -> None:
        now = time.time()
        for meta_path in self.dir.glob("*.json"):
            try:
                expired = json.loads(meta_path.read_text())["expires"] < now
            except (OSError, ValueError, KeyError):
                expired = True
            if expired:
                meta_path.unlink(missing_ok=True)
                meta_path.with_suffix(".bin").unlink(missing_ok=True)
