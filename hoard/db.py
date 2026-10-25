"""SQLite access and schema."""
import os
import sqlite3
from datetime import UTC, datetime

DEFAULT_DB_PATH = "data/hoard.sqlite3"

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
    missing_since TEXT,
    UNIQUE (source_id, key)
);

CREATE TABLE IF NOT EXISTS versions (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    role       TEXT NOT NULL DEFAULT 'main',
    location   TEXT,
    size_bytes INTEGER,
    file_count INTEGER
);

CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_id);
CREATE INDEX IF NOT EXISTS idx_versions_item ON versions(item_id);
"""


def utcnow_iso(now=None):
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path):
    conn = connect(path)
    conn.executescript(SCHEMA)
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.commit()
    conn.close()
