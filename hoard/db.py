"""SQLite access and schema."""
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from . import layouts

DEFAULT_DB_PATH = "data/hoard.sqlite3"

# Before v1.0 there are no migrations: change the schema here, delete data/hoard.sqlite3*,
# create the source again with hoard.admin and rescan.
SCHEMA = """
-- The programs that send snapshots. kind: folder (the folder agent: scans the places set on the Admin page) or single
-- (one source, made with hoard.admin create-source: a store agent). An agent's token may replace the items of its
-- own sources and list them; only the token's hash is stored.
CREATE TABLE IF NOT EXISTS agents (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL,
    label      TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

-- One place a library is read from (label = the library's name, a tab). A folder place has its path, its layout
-- (a name in table layouts), the origin of its releases and the @ folders read whole (bundle, a JSON
-- list); the Admin page edits them and the agent asks for them (GET /api/v1/agents/me/places). scan_every: minutes
-- between a folder place's scans (NULL: HOARD_SCAN_EVERY_MINUTES, 0: only when the admin asks).
CREATE TABLE IF NOT EXISTS sources (
    id                INTEGER PRIMARY KEY,
    agent_id          INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    kind              TEXT NOT NULL,
    label             TEXT NOT NULL,
    badge_text        TEXT,
    badge_color       TEXT,
    root_path         TEXT,
    layout            TEXT,
    origin            TEXT,
    bundle            TEXT NOT NULL DEFAULT '[]',
    scan_every        INTEGER,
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
    -- who decided role and tag: "agent" (it said so) or "rule" (the server, from folder and name), which rule in
    -- words (for the admin) and its id (NULL when no rule matched)
    decided_by TEXT NOT NULL,
    rule       TEXT,
    rule_id    INTEGER,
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
-- title is the catalog's own (TMDB: the international one); original_title the original-language one (TMDB only).
CREATE TABLE IF NOT EXISTS works (
    id           INTEGER PRIMARY KEY,
    category     TEXT NOT NULL,
    group_key    TEXT NOT NULL,
    folder_title TEXT NOT NULL,
    search_title TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    confirmed    INTEGER NOT NULL DEFAULT 0,
    -- 1: the admin split this title off; it keeps its match but is no copy of the other folders matched to it.
    alone        INTEGER NOT NULL DEFAULT 0,
    title        TEXT,
    original_title TEXT,
    description  TEXT,
    genres       TEXT NOT NULL DEFAULT '[]',
    -- JSON lists of company names; NULL until the catalog was asked (works matched before they existed).
    -- IGDB: developers, publishers. TMDB: production companies, and a show's networks.
    developers   TEXT,
    publishers   TEXT,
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

-- Every download that started, for the admin's Downloads page: when, which password, which address, what, how it ended.
CREATE TABLE IF NOT EXISTS downloads (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    ip         TEXT NOT NULL,
    who        TEXT NOT NULL,
    -- file, folder zip or section zip
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    release    TEXT,
    path       TEXT,
    -- bytes sent when it runs to its end: the file size, or the zip's exact length
    size_bytes INTEGER,
    -- when it ended or stopped; NULL while it runs (hoard/transfers.py) and when the server stopped first
    finished_at TEXT,
    -- different bytes sent by then: less than size_bytes means it stopped early
    sent_bytes INTEGER,
    -- seconds spent sending, without the pause before a resume
    seconds    REAL
);
CREATE INDEX IF NOT EXISTS downloads_created ON downloads (created_at);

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

-- The rules (Rules page): one list, tried in `position` order; the first enabled rule that matches decides. A new
-- database starts from hoard/rules_template.toml. scope: at (an @ folder's name), xtra (a name in an extras folder,
-- an @ folder whose rule has entries = 1: each entry is read by its own name, @Xtra in the template) or release
-- (a release name without @); match: name (the whole name) or word (a word of a release name); pattern: globs
-- split by |. confirm: list its decisions to confirm; advice: what the Folder check says about a folder it decided.
-- template_key: the template rule it came from (a newer template offers its changes), NULL for the admin's own.
CREATE TABLE IF NOT EXISTS rules (
    id           INTEGER PRIMARY KEY,
    position     INTEGER NOT NULL,
    scope        TEXT NOT NULL,
    match        TEXT NOT NULL,
    pattern      TEXT NOT NULL,
    role         TEXT NOT NULL,
    tag          TEXT,
    confirm      INTEGER NOT NULL DEFAULT 0,
    advice       TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1,
    template_key TEXT,
    entries      INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);

-- The template's rules as the admin last saw them (when the list was started, a suggestion taken or ignored):
-- a template rule whose content differs from this is offered on the Rules page.
CREATE TABLE IF NOT EXISTS template_seen (
    key     TEXT PRIMARY KEY,
    content TEXT NOT NULL
);

-- What an extra's tag is called on the pages (patch: Patch, art: Artwork); a tag not listed shows capitalized.
CREATE TABLE IF NOT EXISTS tags (
    tag   TEXT PRIMARY KEY,
    label TEXT NOT NULL
);

-- Small settings by name: rules_template = the template version the rule list was started from; downloads_cleared =
-- the id of the newest download cleared from the badge in the top bar.
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Rescans the admin asked for on the Admin page. An agent learns of one from its heartbeat's answer, which takes it
-- (sets taken_at); the source's next snapshot fulfils it (deletes the row), so the page can say "scanning" meanwhile.
CREATE TABLE IF NOT EXISTS rescans (
    source_id    INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    requested_at TEXT NOT NULL,
    taken_at     TEXT
);

-- The ways a library's folders may be laid out (hoard/layouts.py), started from its TEMPLATE and edited on the
-- Layouts page; a folder place names one (sources.layout). kind: games, movies or shows. patterns: a JSON list of
-- [pattern, mode, advice] (mode: expected, misplaced or ignore; a game layout's are read; movies and shows show theirs,
-- their code is built in). rest: what a game layout does with a folder no pattern takes (misplaced or ignore). videos:
-- the file types a movies or shows layout counts as video, space-separated (.mkv .mp4); empty for games. ids: 1 when
-- a movies or shows layout reads `{tmdb-N}`, `{tvdb-N}` and `{imdb-N}` in folder names as catalog ids. loose: 1 when a movies layout also reads a video straight in the library (no movie
-- folder around it) as a movie, its same-named subtitles and notes with it.
CREATE TABLE IF NOT EXISTS layouts (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE,
    kind     TEXT NOT NULL,
    patterns TEXT NOT NULL,
    about    TEXT NOT NULL DEFAULT '',
    videos   TEXT NOT NULL DEFAULT '',
    rest     TEXT NOT NULL DEFAULT 'misplaced',
    ids      INTEGER NOT NULL DEFAULT 1,
    loose    INTEGER NOT NULL DEFAULT 0
);

-- A library's own settings (a library is the name its sources share, sources.label; one without a row has the
-- defaults). titles: a JSON list of where its titles come from, in order: catalogs ("igdb", "tmdb") and "folder",
-- the folder's own name, which is always the last resort. original: when a catalog's original-language title is
-- shown instead of its international one (always, latin: when written in Latin letters, never). show_other: the
-- other of the two follows in brackets when they differ. position: its place in the order of the tabs and the
-- Admin table (NULL: not placed yet, after the placed ones, by name).
CREATE TABLE IF NOT EXISTS libraries (
    name       TEXT PRIMARY KEY,
    position   INTEGER,
    titles     TEXT NOT NULL DEFAULT '["folder"]',
    show_other INTEGER NOT NULL DEFAULT 0,
    original   TEXT NOT NULL DEFAULT 'latin'
);

-- Each folder place's last tree from the folder agent (gzipped JSON as hoard/layouts.py reads it), so a changed
-- layout, origin or bundle applies to it at once, without a rescan. depth: how deep it was listed (NULL: all).
CREATE TABLE IF NOT EXISTS trees (
    source_id    INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    generated_at TEXT NOT NULL,
    depth        INTEGER,
    body         BLOB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_id);
CREATE INDEX IF NOT EXISTS idx_sources_agent ON sources(agent_id);
CREATE INDEX IF NOT EXISTS idx_events_read ON events(read);
CREATE INDEX IF NOT EXISTS idx_works_status ON works(status);
CREATE INDEX IF NOT EXISTS idx_releases_item ON releases(item_id);
"""


def utcnow_iso(now: datetime | None = None) -> str:
    """Format a time (default: now) as UTC text like 2026-10-25T18:00:00Z."""
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(stamp: str) -> datetime:
    """Read a time stored by utcnow_iso (2026-10-25T18:00:00Z) back as an aware UTC datetime."""
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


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
        layouts.seed(conn)
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.commit()
