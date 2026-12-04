"""Look movies and shows up on TMDB by the id their folder carries, in a background thread, and keep it in works.

There is nothing to guess: `{tmdb-65}` names the movie, so a work is matched or not found, never sent to review.
A work's group key is the id ("tmdb:65", "tvdb:78020"); items without an id have no work and keep plain pages.
"""
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Protocol

from . import db, enrich
from .grouping import GameKey, copy_key
from .tmdb import Tmdb, TmdbError, token, work_fields

log = logging.getLogger("hoard.tmdb")

MEDIA = ("movies", "tv")
BATCH = 50


class Details(Protocol):
    """What the lookup needs from TMDB (Tmdb, or a fake in tests)."""

    def details(self, conn: sqlite3.Connection, category: str, system: str, value: str) -> dict[str, Any] | None:
        """Return TMDB's answer for this id, or None when it has no such entry."""
        ...


def work_key(key: GameKey) -> str | None:
    """Return the work group key of a copy key: 'tmdb:65'; None for a copy known only by its title."""
    system, value = key
    return None if system == "title" else f"{system}:{value}"


def sync(conn: sqlite3.Connection) -> int:
    """Add a pending work for every movie or show id that has none; return how many were added."""
    have = {(r["category"], r["group_key"]) for r in conn.execute(
        "SELECT category, group_key FROM works WHERE category IN (?, ?)", MEDIA)}
    new: dict[tuple[str, str], str] = {}
    for r in conn.execute("SELECT category, title, external_ids FROM items WHERE missing_since IS NULL"
                          " AND category IN (?, ?) ORDER BY id", MEDIA):
        key = work_key(copy_key({}, r["category"], r["title"], r["external_ids"]))
        if key and (r["category"], key) not in have:
            new.setdefault((r["category"], key), r["title"])
    with conn:
        conn.executemany("INSERT INTO works (category, group_key, folder_title) VALUES (?,?,?)",
                         [(c, k, t) for (c, k), t in new.items()])
    return len(new)


def lookup_pending(conn: sqlite3.Connection, client: Details, covers: Path | None, limit: int = BATCH) -> int:
    """Look up to `limit` pending movie and show works; return how many were looked up (0: nothing left)."""
    sync(conn)
    works = conn.execute("SELECT * FROM works WHERE status = 'pending' AND category IN (?, ?) ORDER BY id LIMIT ?",
                         (*MEDIA, limit)).fetchall()
    for work in works:
        system, _, value = work["group_key"].partition(":")
        answer = client.details(conn, work["category"], system, value)
        found = work_fields(work["category"], answer) if answer else None
        with conn:
            if found:
                conn.execute("UPDATE works SET status='matched', title=?, other_titles=?, description=?, genres=?,"
                             " release_year=?, cover=?, url=?, checked_at=? WHERE id=?",
                             (found["title"], json.dumps(found["other_titles"]), found["description"],
                              json.dumps(found["genres"]),
                              found["release_year"], found["cover"], found["url"], db.utcnow_iso(), work["id"]))
                conn.execute("INSERT OR REPLACE INTO external_ids (work_id, system, value) VALUES (?, 'tmdb', ?)",
                             (work["id"], found["tmdb_id"]))
            else:
                conn.execute("UPDATE works SET status='not_found', checked_at=? WHERE id=?",
                             (db.utcnow_iso(), work["id"]))
        if found and covers is not None:
            enrich.save_cover(covers, found["cover"])
        log.info("%s: %s", work["folder_title"], "matched" if found else "not found")
    return len(works)


def work_of(conn: sqlite3.Connection, category: str, item: sqlite3.Row) -> sqlite3.Row | None:
    """Return the work of a movie or show item (by its id), if it has one yet."""
    key = work_key(copy_key({}, category, item["title"], item["external_ids"]))
    if key is None:
        return None
    return conn.execute("SELECT * FROM works WHERE category = ? AND group_key = ?", (category, key)).fetchone()


class MediaWorker(enrich.Worker):
    """The background thread that looks movies and shows up on TMDB."""

    PAUSE = (TmdbError,)
    NAME = "hoard-tmdb"

    def __init__(self, db_path: str, covers: Path, client: Details) -> None:
        """Prepare the thread; start() runs it."""
        super().__init__(db_path, covers, None)
        self.client = client

    def round(self, conn: sqlite3.Connection) -> int:
        """Look up one batch of movies and shows."""
        return lookup_pending(conn, self.client, self.covers)


def start_worker(db_path: str, covers: Path) -> MediaWorker | None:
    """Start the TMDB thread if TMDB_TOKEN is set; otherwise return None (movies and shows keep plain pages)."""
    access = token()
    if access is None:
        log.warning("TMDB_TOKEN not set: movies and shows are not looked up")
        return None
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    worker = MediaWorker(db_path, covers, Tmdb(access))
    worker.start()
    return worker
