"""SQLite storage: users, web sessions, API tokens and OAuth state."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    garmin_is_cn INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used_at REAL
);
CREATE TABLE IF NOT EXISTS usage (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label TEXT NOT NULL,             -- detected assistant: Claude, ChatGPT, ...
    via TEXT NOT NULL,               -- 'OAuth' or 'token:name'
    user_agent TEXT,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    requests INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, label, via)
);
CREATE TABLE IF NOT EXISTS strava_tokens (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    access_token TEXT NOT NULL,
    refresh_token TEXT NOT NULL,
    expires_at REAL NOT NULL,
    athlete_id INTEGER,
    athlete_name TEXT,
    scope TEXT
);
CREATE TABLE IF NOT EXISTS tool_permissions (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,              -- 'category' or 'tool'
    name TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    PRIMARY KEY (user_id, kind, name)
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_requests (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    data TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    data TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL,              -- 'access' | 'refresh'
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL,
    scopes TEXT NOT NULL,
    expires_at REAL,
    pair_hash TEXT                   -- links an access token to its refresh token
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
            if "last_login_at" not in cols:  # migration for databases created before v4
                conn.execute("ALTER TABLE users ADD COLUMN last_login_at REAL")

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    # -- users ---------------------------------------------------------------
    def count_users(self) -> int:
        with self.connect() as c:
            return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create_user(
        self,
        username: str,
        password_hash: str,
        *,
        is_admin: bool = False,
        must_change: bool = False,
        only_if_empty: bool = False,
    ) -> int | None:
        """Insert a user; returns its id, or None if ``only_if_empty`` lost the race."""
        with self.transaction() as c:
            if only_if_empty and c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                return None
            cur = c.execute(
                "INSERT INTO users (username, password_hash, is_admin, "
                "must_change_password, created_at) VALUES (?,?,?,?,?)",
                (username, password_hash, int(is_admin), int(must_change), time.time()),
            )
            return cur.lastrowid

    def get_user(self, user_id: int):
        with self.connect() as c:
            return c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

    def get_user_by_name(self, username: str):
        with self.connect() as c:
            return c.execute(
                "SELECT * FROM users WHERE username=?", (username,)
            ).fetchone()

    def list_users(self):
        with self.connect() as c:
            return c.execute("SELECT * FROM users ORDER BY username").fetchall()

    def set_password(self, user_id: int, password_hash: str, must_change: bool) -> None:
        with self.transaction() as c:
            c.execute(
                "UPDATE users SET password_hash=?, must_change_password=? WHERE id=?",
                (password_hash, int(must_change), user_id),
            )
            # A new password logs the account out everywhere and revokes tokens
            # that were minted through the old one.
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def set_garmin_region(self, user_id: int, is_cn: bool) -> None:
        with self.connect() as c:
            c.execute("UPDATE users SET garmin_is_cn=? WHERE id=?", (int(is_cn), user_id))

    def set_admin(self, user_id: int, is_admin: bool) -> bool:
        """Change the admin flag; refuses to remove the last administrator."""
        with self.transaction() as c:
            if not is_admin:
                others = c.execute(
                    "SELECT COUNT(*) FROM users WHERE is_admin=1 AND id<>?", (user_id,)
                ).fetchone()[0]
                if not others:
                    return False
            c.execute("UPDATE users SET is_admin=? WHERE id=?", (int(is_admin), user_id))
            return True

    def delete_user(self, user_id: int) -> bool:
        """Delete a user and everything owned by it (FK cascade)."""
        with self.transaction() as c:
            row = c.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                return False
            if row["is_admin"]:
                others = c.execute(
                    "SELECT COUNT(*) FROM users WHERE is_admin=1 AND id<>?", (user_id,)
                ).fetchone()[0]
                if not others:
                    return False
            c.execute("DELETE FROM users WHERE id=?", (user_id,))
            return True

    # -- web sessions --------------------------------------------------------
    def create_session(self, token_hash: str, user_id: int, expires_at: float) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM sessions WHERE expires_at<?", (time.time(),))
            c.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?,?,?)",
                (token_hash, user_id, expires_at),
            )

    def user_for_session(self, token_hash: str):
        with self.connect() as c:
            return c.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.expires_at>?",
                (token_hash, time.time()),
            ).fetchone()

    def delete_session(self, token_hash: str) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    # -- API tokens ----------------------------------------------------------
    def create_api_token(self, user_id: int, name: str, token_hash: str) -> None:
        with self.connect() as c:
            c.execute(
                "INSERT INTO api_tokens (user_id, name, token_hash, created_at) "
                "VALUES (?,?,?,?)",
                (user_id, name, token_hash, time.time()),
            )

    def list_api_tokens(self, user_id: int):
        with self.connect() as c:
            return c.execute(
                "SELECT id, name, created_at, last_used_at FROM api_tokens "
                "WHERE user_id=? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()

    def delete_api_token(self, user_id: int, token_id: int) -> None:
        with self.connect() as c:
            c.execute(
                "DELETE FROM api_tokens WHERE id=? AND user_id=?", (token_id, user_id)
            )

    def lookup_api_token(self, token_hash: str):
        with self.connect() as c:
            row = c.execute(
                "SELECT id, user_id, name FROM api_tokens WHERE token_hash=?", (token_hash,)
            ).fetchone()
            if row:
                c.execute(
                    "UPDATE api_tokens SET last_used_at=? WHERE id=?",
                    (time.time(), row["id"]),
                )
            return row

    # -- usage statistics ------------------------------------------------------
    def touch_login(self, user_id: int) -> None:
        with self.connect() as c:
            c.execute("UPDATE users SET last_login_at=? WHERE id=?", (time.time(), user_id))

    def record_usage(self, user_id: int, label: str, via: str, user_agent: str) -> None:
        now = time.time()
        with self.connect() as c:
            c.execute(
                "INSERT INTO usage (user_id,label,via,user_agent,first_seen,last_seen) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(user_id,label,via) DO UPDATE SET "
                "last_seen=excluded.last_seen, requests=requests+1, user_agent=excluded.user_agent",
                (user_id, label, via, user_agent[:200], now, now),
            )

    def get_strava(self, user_id: int):
        with self.connect() as c:
            return c.execute("SELECT * FROM strava_tokens WHERE user_id=?", (user_id,)).fetchone()

    def save_strava(self, user_id: int, access_token: str, refresh_token: str, expires_at: float,
                    athlete_id=None, athlete_name=None, scope=None) -> None:
        """Insert or refresh a user's Strava tokens (athlete info kept when not given)."""
        with self.transaction() as c:
            old = c.execute("SELECT * FROM strava_tokens WHERE user_id=?", (user_id,)).fetchone()
            if old is not None:
                athlete_id = athlete_id if athlete_id is not None else old["athlete_id"]
                athlete_name = athlete_name if athlete_name is not None else old["athlete_name"]
                scope = scope if scope is not None else old["scope"]
            c.execute(
                "INSERT OR REPLACE INTO strava_tokens VALUES (?,?,?,?,?,?,?)",
                (user_id, access_token, refresh_token, expires_at, athlete_id, athlete_name, scope),
            )

    def delete_strava(self, user_id: int) -> None:
        with self.transaction() as c:
            c.execute("DELETE FROM strava_tokens WHERE user_id=?", (user_id,))

    def permissions_for(self, user_id: int) -> tuple[dict[str, bool], dict[str, bool]]:
        with self.connect() as c:
            rows = c.execute(
                "SELECT kind, name, allowed FROM tool_permissions WHERE user_id=?", (user_id,)
            ).fetchall()
        cats = {r["name"]: bool(r["allowed"]) for r in rows if r["kind"] == "category"}
        tools = {r["name"]: bool(r["allowed"]) for r in rows if r["kind"] == "tool"}
        return cats, tools

    def set_permissions(self, user_id: int, categories: dict[str, bool], tools: dict[str, bool]) -> None:
        """Replace every stored permission of a user."""
        with self.transaction() as c:
            c.execute("DELETE FROM tool_permissions WHERE user_id=?", (user_id,))
            rows = [(user_id, "category", k, int(v)) for k, v in categories.items()]
            rows += [(user_id, "tool", k, int(v)) for k, v in tools.items()]
            c.executemany("INSERT INTO tool_permissions VALUES (?,?,?,?)", rows)

    def usage_for_user(self, user_id: int):
        with self.connect() as c:
            return c.execute(
                "SELECT * FROM usage WHERE user_id=? ORDER BY last_seen DESC", (user_id,)
            ).fetchall()

    def usage_all(self) -> dict[int, list]:
        with self.connect() as c:
            rows = c.execute("SELECT * FROM usage ORDER BY last_seen DESC").fetchall()
        out: dict[int, list] = {}
        for r in rows:
            out.setdefault(r["user_id"], []).append(r)
        return out

    def snapshot(self, dest: Path) -> None:
        """Consistent copy of the live database (safe while the app is serving)."""
        with self.connect() as src:
            out = sqlite3.connect(dest)
            try:
                src.backup(out)
            finally:
                out.close()
