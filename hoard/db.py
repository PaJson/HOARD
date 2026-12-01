"""SQLite access and schema."""
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

DEFAULT_DB_PATH = "data/hoard.sqlite3"

# Before v1.0 there are no migrations: change the schema here, delete data/hoard.sqlite3*,
# create the source again with hoard.admin and rescan.
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id                INTEGER PRIMARY KEY,
    kind              TEXT NOT NULL,
    label             TEXT NOT NULL,
    badge_text        TEXT,
    badge_color       TEXT,
    root_path         TEXT,
    token_hash        TEXT NOT NULL UNIQUE,
    last_snapshot_at  TEXT,
    last_heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    key           TEXT NOT NULL,
    category      TEXT NOT NULL,
    subcategory   TEXT,
    title         TEXT NOT NULL,
    description   TEXT,
    external_ids  TEXT NOT NULL DEFAULT '{}',
    links         TEXT NOT NULL DEFAULT '[]',
    fields        TEXT NOT NULL DEFAULT '{}',
    last_seen     TEXT NOT NULL,
    first_seen    TEXT NOT NULL,
    missing_since TEXT,
    UNIQUE (source_id, key)
);

CREATE TABLE IF NOT EXISTS versions (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    role       TEXT NOT NULL,
    location   TEXT,
    size_bytes INTEGER,
    file_count INTEGER,
    created_at TEXT,
    modified_at TEXT,
    heading    TEXT
);

CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_id);
CREATE INDEX IF NOT EXISTS idx_versions_item ON versions(item_id);
"""


def utcnow_iso(now: datetime | None = None) -> str:
    """Format a time (default: now) as UTC text like 2026-10-25T18:00:00Z."""
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str) -> sqlite3.Connection:
    """Open the database with rows addressable by name and foreign keys on."""
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str) -> None:
    """Create the tables if missing; use write-ahead logging for file databases."""
    # closing() so the file handle is released even if the schema fails
    with closing(connect(path)) as conn:
        conn.executescript(SCHEMA)
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.commit()
