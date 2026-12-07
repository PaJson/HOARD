"""The folder agent's places: the folders it scans, kept in the database and edited on the Admin page.

A place is a source of kind folder: a library's name (its tab), a path, a layout, the origin of its releases and the
@ folders read whole. The agent asks for its places (GET /api/v1/agents/me/places) before every round, so a change
here needs no restart. A change to what a scan sees makes the next scan a baseline, which reports no news.
"""
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from . import db, layouts, libraries

NAME_MAX = 100


@dataclass
class Place:
    """What the admin says about one place; `layout` names a layout (table layouts), `bundle` holds @ folder names
    (without the @) read as one release."""
    library: str
    path: str
    layout: str = layouts.DEFAULT
    origin: str = ""
    bundle: list[str] = field(default_factory=list)

    def scan_settings(self) -> tuple[str, str, str, list[str]]:
        """Return what decides what a scan sees (all but the library's name, which only names the tab)."""
        return self.path, self.layout, self.origin, self.bundle


def from_form(fields: dict[str, str], known: dict[str, layouts.Layout]) -> tuple[Place, list[str]]:
    """Read a place from the Admin page's form; return it with what is wrong with it (empty when it is fine).

    `known` is every layout by name (layouts.load).
    """
    bundle = [b.strip().lstrip("@") for b in fields.get("bundle", "").split(",") if b.strip().lstrip("@")]
    place = Place(" ".join(fields.get("library", "").split()), fields.get("path", "").strip(),
                  fields.get("layout", layouts.DEFAULT), " ".join(fields.get("origin", "").split()), bundle)
    errors = []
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
            "INSERT INTO sources (agent_id, kind, label, root_path, layout, origin, bundle) VALUES (?,?,?,?,?,?,?)",
            (agent_id, "folder", place.library, place.path, place.layout, place.origin or None,
             json.dumps(place.bundle)))
        assert cur.lastrowid is not None  # an INSERT always sets it
        ask_scan(conn, cur.lastrowid)
    return cur.lastrowid


def read(conn: sqlite3.Connection, source_id: int) -> Place | None:
    """Return a folder place as stored, or None when there is no such place."""
    row = conn.execute("SELECT * FROM sources WHERE id = ? AND kind = 'folder'", (source_id,)).fetchone()
    if row is None:
        return None
    return Place(row["label"], row["root_path"] or "", row["layout"] or layouts.DEFAULT, row["origin"] or "",
                 json.loads(row["bundle"]))


def update(conn: sqlite3.Connection, source_id: int, place: Place) -> bool:
    """Store a place's new settings; return True when its scan settings changed (path, layout, origin, bundle).

    Its items are keyed by folder name, so a new library name only renames the tab (and moves the library's settings
    when this was its last place). New scan settings change what
    each release looks like to the comparison: the caller reads the kept tree again (trees.reread) or, when it
    cannot, asks for a baseline scan (ask_baseline), so neither reports everything as news.
    """
    before = read(conn, source_id)
    if before is None:
        raise KeyError(source_id)
    rescan = before.scan_settings() != place.scan_settings()
    with conn:
        conn.execute("UPDATE sources SET label = ?, root_path = ?, layout = ?, origin = ?, bundle = ? WHERE id = ?",
                     (place.library, place.path, place.layout, place.origin or None, json.dumps(place.bundle),
                      source_id))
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
                      "origin": row["origin"], "bundle": json.loads(row["bundle"])})
    return found
