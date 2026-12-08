"""The folder agent's places: the folders it scans, kept in the database and edited on the Admin page.

A place is a source of kind folder: a library's name (its tab), a path, a layout, the origin of its releases, the
@ folders read whole and its interval. The agent asks for its places and heartbeats each every half minute; the answer
says when to scan (take_scan), so nothing needs a restart. New scan settings make the next scan a baseline (no news).
"""
import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from . import db, layouts, libraries
from .categories import CATEGORIES

NAME_MAX = 100
# Minutes between a place's scans when it has no interval of its own and HOARD_SCAN_EVERY_MINUTES is not set.
DEFAULT_EVERY = 360
# The longest interval the form takes (30 days); 0 means only when the admin asks.
EVERY_MAX = 30 * 24 * 60
# A place that was never scanned is due at once.
NEVER = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class Place:
    """What the admin says about one place; `layout` names a layout (table layouts), `bundle` holds @ folder names
    (without the @) read as one release, `every` the minutes between scans (None: the default, 0: only on Rescan)."""
    library: str
    path: str
    layout: str = layouts.DEFAULT
    origin: str = ""
    bundle: list[str] = field(default_factory=list)
    every: int | None = None

    def scan_settings(self) -> tuple[str, str, str, list[str]]:
        """Return what decides what a scan sees (not the library's name, which only names the tab, nor the interval)."""
        return self.path, self.layout, self.origin, self.bundle


def from_form(fields: dict[str, str], known: dict[str, layouts.Layout]) -> tuple[Place, list[str]]:
    """Read a place from the Admin page's form; return it with what is wrong with it (empty when it is fine).

    `known` is every layout by name (layouts.load).
    """
    bundle = [b.strip().lstrip("@") for b in fields.get("bundle", "").split(",") if b.strip().lstrip("@")]
    every_text = fields.get("every", "").strip()
    every = int(every_text) if every_text.isdigit() else None
    place = Place(" ".join(fields.get("library", "").split()), fields.get("path", "").strip(),
                  fields.get("layout", layouts.DEFAULT), " ".join(fields.get("origin", "").split()), bundle, every)
    errors = []
    if every_text and (every is None or every > EVERY_MAX):
        errors.append(f"Scan every takes whole minutes from 0 (only on Rescan) to {EVERY_MAX} (30 days), or nothing "
                      "for the default.")
    if not place.library:
        errors.append("Give the library a name.")
    if len(place.library) > NAME_MAX or len(place.origin) > NAME_MAX:
        errors.append(f"A name may be at most {NAME_MAX} characters.")
    if not place.path:
        errors.append("Give the folder's path as the agent sees it (/srv/Storage1/Games).")
    if place.layout not in known:
        errors.append(f"Unknown layout {place.layout!r}.")
    elif place.bundle and known[place.layout].kind != "games":
        errors.append("Only game libraries have group folders to read whole.")
    return place, errors


def library_categories(conn: sqlite3.Connection) -> dict[str, str]:
    """Return each library's category (its first place's layout's); a library whose layout is gone is left out."""
    known = layouts.load(conn)
    found: dict[str, str] = {}
    for r in conn.execute("SELECT label, layout FROM sources WHERE kind = 'folder' ORDER BY id"):
        layout = known.get(r["layout"] or "")
        if layout is not None:
            found.setdefault(r["label"], layout.category)
    return found


def category_clash(conn: sqlite3.Connection, library: str, layout: str, known: dict[str, layouts.Layout],
                   source_id: int | None = None) -> str | None:
    """Say what is wrong when a place's layout holds another category than the library's other places, else None.

    A library is one tab on one category's page, so it holds games, movies or TV shows, not a mix.
    """
    mine = known.get(layout)
    if mine is None:
        return None
    for r in conn.execute("SELECT layout FROM sources WHERE kind = 'folder' AND label = ? AND id IS NOT ?",
                          (library, source_id)):
        other = known.get(r["layout"] or "")
        if other is not None and other.category != mine.category:
            return (f"{library} already holds {CATEGORIES[other.category].name}, and a library holds one category: "
                    f"give this place ({CATEGORIES[mine.category].name}) another library name.")
    return None


def folder_agents(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return the agents that scan folders, oldest first (compose makes one on start)."""
    return conn.execute("SELECT id, label FROM agents WHERE kind = 'folder' ORDER BY id").fetchall()


def path_taken(conn: sqlite3.Connection, agent_id: int, path: str, source_id: int | None = None) -> bool:
    """Say whether another place of this agent already has this path (a path is scanned once)."""
    return conn.execute("SELECT 1 FROM sources WHERE agent_id = ? AND root_path = ? AND id IS NOT ?",
                        (agent_id, path, source_id)).fetchone() is not None


def ask_scan(conn: sqlite3.Connection, source_id: int) -> None:
    """Ask the agent to scan the place at its next heartbeat (inside the caller's transaction; the Rescan button).

    A request still waiting keeps its time (asking twice is once); one the agent already took is asked again.
    """
    conn.execute("INSERT INTO rescans (source_id, requested_at) VALUES (?, ?) ON CONFLICT (source_id) DO UPDATE"
                 " SET requested_at = excluded.requested_at, taken_at = NULL WHERE rescans.taken_at IS NOT NULL",
                 (source_id, db.utcnow_iso()))


def ask_baseline(conn: sqlite3.Connection, source_id: int) -> None:
    """Ask the agent to scan a place again and make that scan a baseline (its layout changed under it: no news)."""
    with conn:
        conn.execute("UPDATE sources SET last_snapshot_at = NULL WHERE id = ?", (source_id,))
        ask_scan(conn, source_id)


def add(conn: sqlite3.Connection, agent_id: int, place: Place) -> int:
    """Store a new place for an agent and ask for its first scan (a baseline, as for every new source)."""
    with conn:
        cur = conn.execute(
            "INSERT INTO sources (agent_id, kind, label, root_path, layout, origin, bundle, scan_every)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (agent_id, "folder", place.library, place.path, place.layout, place.origin or None,
             json.dumps(place.bundle), place.every))
        assert cur.lastrowid is not None  # an INSERT always sets it
        ask_scan(conn, cur.lastrowid)
    return cur.lastrowid


def read(conn: sqlite3.Connection, source_id: int) -> Place | None:
    """Return a folder place as stored, or None when there is no such place."""
    row = conn.execute("SELECT * FROM sources WHERE id = ? AND kind = 'folder'", (source_id,)).fetchone()
    if row is None:
        return None
    return Place(row["label"], row["root_path"] or "", row["layout"] or layouts.DEFAULT, row["origin"] or "",
                 json.loads(row["bundle"]), row["scan_every"])


def update(conn: sqlite3.Connection, source_id: int, place: Place) -> bool:
    """Store a place's new settings; return True when its scan settings changed (path, layout, origin, bundle).

    A new library name only renames the tab (items are keyed by folder name), and moves the library's settings when
    this was its last place. New scan settings change what each release looks like to the comparison: the caller reads
    the kept tree again (trees.reread) or asks for a baseline scan (ask_baseline), so nothing is reported as news.
    """
    before = read(conn, source_id)
    if before is None:
        raise KeyError(source_id)
    rescan = before.scan_settings() != place.scan_settings()
    with conn:
        conn.execute("UPDATE sources SET label = ?, root_path = ?, layout = ?, origin = ?, bundle = ?, scan_every = ?"
                     " WHERE id = ?", (place.library, place.path, place.layout, place.origin or None,
                                       json.dumps(place.bundle), place.every, source_id))
        # A library whose only place got a new name takes its title settings and position along.
        libraries.follow_rename(conn, before.library, place.library)
        if before.path != place.path:
            # The last tree is of the old folder.
            conn.execute("DELETE FROM trees WHERE source_id = ?", (source_id,))
    return rescan


def for_agent(conn: sqlite3.Connection, agent_id: int) -> list[dict[str, Any]]:
    """Return what the agent needs to scan each of its places, in the Admin page's order.

    The agent only uses the source, path and depth (how many folder levels to list); the rest is for others to read.
    """
    found = []
    known = layouts.load(conn)
    for row in conn.execute("SELECT * FROM sources WHERE agent_id = ? AND kind = 'folder'"
                            " ORDER BY label COLLATE NOCASE, id", (agent_id,)):
        layout = known.get(row["layout"] or "")
        # A place whose layout is gone (it cannot be deleted while in use) is listed 3 deep, as a game library.
        found.append({"source_id": row["id"], "library": row["label"], "path": row["root_path"] or "",
                      "layout": row["layout"], "depth": layout.depth if layout else 3,
                      "category": layout.category if layout else "games",
                      "origin": row["origin"], "bundle": json.loads(row["bundle"]),
                      "every": every_of(row["scan_every"])})
    return found


def default_every() -> int:
    """Return the minutes between scans of a place without its own interval: HOARD_SCAN_EVERY_MINUTES, else 360."""
    text = os.environ.get("HOARD_SCAN_EVERY_MINUTES", "").strip()
    return int(text) if text.isdigit() else DEFAULT_EVERY


def every_of(own: int | None) -> int:
    """Return a place's minutes between scans: its own (0: only on Rescan), else the default."""
    return default_every() if own is None else own


def due_at(last_scan: str | None, taken: str | None, every: int) -> datetime | None:
    """Return when a place is next due, or None when it is scanned only on Rescan (`every` 0).

    The interval counts from the scan the agent last took (`taken`, kept until its tree comes, so a failed scan is
    tried again one interval later), else from the last scan that arrived; a place never scanned is due at once.
    """
    if every <= 0:
        return None
    since = taken or last_scan
    return NEVER if since is None else db.parse_utc(since) + timedelta(minutes=every)


def take_scan(conn: sqlite3.Connection, source_id: int, now: datetime | None = None) -> str | None:
    """Answer a heartbeat: 'asked' (a Rescan waits), 'due' (a folder place's interval is up) or None (no scan).

    Either way the answer takes the scan (rescans.taken_at), so the Admin page says it runs and the next heartbeats
    say no; the place's next tree fulfils it. A source that is no folder place (a store agent) only scans when asked.
    """
    now = datetime.now(UTC) if now is None else now
    stamp = db.utcnow_iso(now)
    with conn:
        if conn.execute("UPDATE rescans SET taken_at = ? WHERE source_id = ? AND taken_at IS NULL",
                        (stamp, source_id)).rowcount:
            return "asked"
        row = conn.execute("SELECT s.kind, s.scan_every, s.last_snapshot_at,"
                           " (SELECT taken_at FROM rescans WHERE source_id = s.id) AS taken"
                           " FROM sources s WHERE s.id = ?", (source_id,)).fetchone()
        if row is None or row["kind"] != "folder":
            return None
        due = due_at(row["last_snapshot_at"], row["taken"], every_of(row["scan_every"]))
        if due is None or due > now:
            return None
        conn.execute("INSERT INTO rescans (source_id, requested_at, taken_at) VALUES (?, ?, ?) ON CONFLICT (source_id)"
                     " DO UPDATE SET requested_at = excluded.requested_at, taken_at = excluded.taken_at",
                     (source_id, stamp, stamp))
        return "due"
