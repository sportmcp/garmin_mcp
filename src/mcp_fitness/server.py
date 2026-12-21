"""Entry point: one ASGI app serving the web UI, the OAuth endpoints and /mcp."""

from __future__ import annotations

import sys

from .config import Settings, load_settings
from .backup import BackupService
from .db import Database
from .downloads import DownloadStore
from .garmin_pool import GarminPool
from .mcp_app import build_mcp
from .oauth import FitnessOAuthProvider
from .i18n import LangMiddleware
from .usage import UsageMiddleware
from .web import WebApp


def create_app(settings: Settings | None = None):
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_path)
    pool = GarminPool(settings.garmin_dir)
    provider = FitnessOAuthProvider(db, settings.public_url)
    store = DownloadStore(settings.data_dir / "downloads")
    fastmcp = build_mcp(settings, db, pool, provider, store)
    backup = BackupService(settings, db)

    def tool_catalog():
        return [
            (t.name, (t.description or "").strip().splitlines()[0] if t.description else "")
            for t in fastmcp._tool_manager.list_tools()
        ]

    app = fastmcp.streamable_http_app()  # /mcp + OAuth endpoints (/authorize, /token, ...)
    app.add_middleware(UsageMiddleware, provider=provider, db=db)
    app.add_middleware(LangMiddleware)
    web = WebApp(settings, db, pool, provider, store, tool_catalog, backup)
    app.router.routes.extend(web.routes())
    from .strava import install
    install(app, web)
    app.state.fitness = {"db": db, "pool": pool, "settings": settings, "provider": provider, "store": store, "backup": backup}
    return app


def main() -> None:
    import uvicorn

    try:
        settings = load_settings()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    app = create_app(settings)
    app.state.fitness["backup"].start_scheduler()
    print(f"MCP Fitness: {settings.public_url}  (data: {settings.data_dir})", file=sys.stderr)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        # Behind Coolify's reverse proxy: trust X-Forwarded-* for client IP/scheme.
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )


if __name__ == "__main__":
    main()
