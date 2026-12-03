"""Environment-driven configuration for the web service."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class Settings:
    public_url: str
    data_dir: Path
    host: str
    port: int
    session_days: int = 14
    strava_client_id: str = ""
    strava_client_secret: str = ""

    @property
    def strava_enabled(self) -> bool:
        return bool(self.strava_client_id and self.strava_client_secret)

    @property
    def secure_cookies(self) -> bool:
        return urlparse(self.public_url).scheme == "https"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mcp_fitness.sqlite3"

    @property
    def garmin_dir(self) -> Path:
        return self.data_dir / "garmin"

    @property
    def mcp_url(self) -> str:
        return f"{self.public_url}/mcp"


def load_settings() -> Settings:
    """Read MCP_FITNESS_* variables (nothing is read at import time)."""
    public_url = os.getenv("MCP_FITNESS_PUBLIC_URL", "").strip().rstrip("/")
    port = int(os.getenv("MCP_FITNESS_PORT", "8000"))
    if not public_url:
        public_url = f"http://localhost:{port}"
    parsed = urlparse(public_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(
            f"Invalid MCP_FITNESS_PUBLIC_URL {public_url!r}; expected e.g. "
            "https://fitness.example.com"
        )
    data_dir = Path(os.getenv("MCP_FITNESS_DATA_DIR", "/data")).expanduser()
    return Settings(
        public_url=public_url,
        data_dir=data_dir,
        host=os.getenv("MCP_FITNESS_HOST", "0.0.0.0"),
        port=port,
        strava_client_id=os.getenv("STRAVA_CLIENT_ID", "").strip(),
        strava_client_secret=os.getenv("STRAVA_CLIENT_SECRET", "").strip(),
    )
