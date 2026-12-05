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

CREATE TABLE IF NOT EXISTS releases (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    -- files (the server reads the path), store (owned on a store, no download), remote (the agent's PC serves it)
    delivery   TEXT NOT NULL,
    -- main (the game itself), dlc, update or extra: the section of the item's page
    role       TEXT NOT NULL,
    -- what kind of extra (patch, crack, doc...); NULL for the other roles
    tag        TEXT,
    -- where the files came from (GOG, Scene, P2P); the item's badges
    origin     TEXT,
    -- the origin the agent sent (the rules may replace it with the @ folder's name); kept so a changed rule can
    -- decide again without a rescan
    sent_origin TEXT,
    -- the @ folder the release sits in, without the @ (as the agent saw it; the rules read it)
    folder     TEXT,
    -- who decided role and tag: "agent" (it said so) or "rule" (the server, from folder and name), and which rule
    decided_by TEXT NOT NULL,
    rule       TEXT,
    location   TEXT,
    size_bytes INTEGER,
    file_count INTEGER,
    created_at TEXT,
    modified_at TEXT
);

-- The real game behind items with the same title (modules.titles.group_key), with what outside catalogs say
-- about it. Items find their work by category and group key; nothing in items points here, so a rescan never
-- touches a work. status: pending (to look up), matched, review (a person must pick) or not_found.
-- confirmed: a person decided (picked a match or said there is none); the lookup leaves it alone.
CREATE TABLE IF NOT EXISTS works (
    id           INTEGER PRIMARY KEY,
    category     TEXT NOT NULL,
    group_key    TEXT NOT NULL,
    folder_title TEXT NOT NULL,
    search_title TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    confirmed    INTEGER NOT NULL DEFAULT 0,
    title        TEXT,
    description  TEXT,
    genres       TEXT NOT NULL DEFAULT '[]',
    release_year INTEGER,
    cover        TEXT,
    url          TEXT,
    candidates   TEXT NOT NULL DEFAULT '[]',
    checked_at   TEXT,
    UNIQUE (category, group_key)
);

-- A work's ids in outside catalogs (igdb, steam, gog, epic...).
CREATE TABLE IF NOT EXISTS external_ids (
    work_id INTEGER NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    system  TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (work_id, system)
);

-- Answers from outside catalogs, so a second look-up (after a wipe of the works, or a new search) is free.
CREATE TABLE IF NOT EXISTS api_cache (
    system     TEXT NOT NULL,
    request    TEXT NOT NULL,
    answer     TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (system, request)
);

-- What changed between two snapshots of a source (a new game, a new version, a missing item), for the bell,
-- the Updates page and the events API. The title is kept, so an event outlives its purged item.
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    type       TEXT NOT NULL,
    source_id  INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    item_id    INTEGER REFERENCES items(id) ON DELETE SET NULL,
    category   TEXT NOT NULL,
    title      TEXT NOT NULL,
    -- the new release's label, role and tag (new_release events)
    release    TEXT,
    role       TEXT,
    tag        TEXT,
    created_at TEXT NOT NULL,
    read       INTEGER NOT NULL DEFAULT 0,
    -- Whether a notification (ntfy) went out about it.
    sent       INTEGER NOT NULL DEFAULT 0
);

-- Programs that follow the events (a desktop client): their tokens read events and mark them read, nothing else.
CREATE TABLE IF NOT EXISTS clients (
    id         INTEGER PRIMARY KEY,
    label      TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

-- What an agent's last snapshot noted for a person to tidy (empty folders, stray files); replaced with each snapshot.
CREATE TABLE IF NOT EXISTS notes (
    id         INTEGER PRIMARY KEY,
    source_id  INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    path       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    message    TEXT
);

-- The admin's own rules (Rules page): tried in `position` order before the built-in ones; the first match decides.
-- scope: at (an @ folder's name), xtra (a name in @Xtra) or release (a release name without @); pattern: a glob.
CREATE TABLE IF NOT EXISTS rules (
    id         INTEGER PRIMARY KEY,
    position   INTEGER NOT NULL,
    scope      TEXT NOT NULL,
    pattern    TEXT NOT NULL,
    role       TEXT NOT NULL,
    tag        TEXT,
    created_at TEXT NOT NULL
);

-- Rescans the admin asked for on the Admin page and the source's agent has not taken yet. An agent learns of one
-- from its heartbeat's answer, which takes it (deletes the row).
CREATE TABLE IF NOT EXISTS rescans (
    source_id    INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    requested_at TEXT NOT NULL
);

-- Built-in rules the admin switched off: at:<name>, xtra:<name> or word:<word>.
CREATE TABLE IF NOT EXISTS rules_off (
    key TEXT PRIMARY KEY
);

CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_id);
CREATE INDEX IF NOT EXISTS idx_events_read ON events(read);
CREATE INDEX IF NOT EXISTS idx_works_status ON works(status);
CREATE INDEX IF NOT EXISTS idx_releases_item ON releases(item_id);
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
