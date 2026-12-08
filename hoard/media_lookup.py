"""Look movies and shows up on TMDB, by the id their folder carries or else by name, in a background thread.

With an id there is nothing to guess: `{tmdb-65}` names the movie, so its work ("tmdb:65", "tvdb:78020") is matched
or not found. A folder without an id has a work named by its title ("title:alien (1979)"), searched by name and year:
one sure answer is matched, else the candidates go to the review page, as IGDB's do for games.
"""
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Protocol

from . import db, enrich, matching
from .grouping import GameKey, copy_key
from .matching import Decision
from .tmdb import Tmdb, TmdbError, candidate, token, work_fields

log = logging.getLogger("hoard.tmdb")

MEDIA = ("movies", "tv")
BATCH = 50


# A folder name's year at its end: "Alien (1979)".
YEAR = re.compile(r"\s*\((\d{4})\)\s*$")
TITLE = "title:"


class Details(Protocol):
    """What the lookup needs from TMDB (Tmdb, or a fake in tests)."""

    def details(self, conn: sqlite3.Connection, category: str, system: str, value: str) -> dict[str, Any] | None:
        """Return TMDB's answer for this id, or None when it has no such entry."""
        ...

    def search(self, conn: sqlite3.Connection, category: str, query: str) -> list[dict[str, Any]]:
        """Return the candidates TMDB finds under a name (tmdb.candidate's shape)."""
        ...


def work_key(key: GameKey) -> str:
    """Return the work group key of a copy key: 'tmdb:65', or 'title:alien (1979)' for a copy known by its title."""
    system, value = key
    return f"{system}:{value}"


def name_and_year(folder_title: str) -> tuple[str, int | None]:
    """Split a folder name into what to search for and its year: "Alien- Covenant (2017)" -> ("Alien: Covenant", 2017)."""
    m = YEAR.search(folder_title)
    name = folder_title[:m.start()] if m else folder_title
    return matching.search_term(name), int(m.group(1)) if m else None


def decide(folder_title: str, candidates: list[dict[str, Any]], searched: str | None = None) -> Decision:
    """Decide a name search: one candidate with the folder's name (and its year, when it has one) is matched.

    Candidates with the name come first, those of the right year before them. A person's own search always ends
    in review; the reason says why the lookup was not sure.
    """
    name, year = name_and_year(searched or folder_title)
    plain = matching.normalize(name)

    def named(c: dict[str, Any]) -> bool:
        """Say whether a candidate has the folder's name, in its own title or its original one."""
        return plain in (matching.normalize(c["name"]), matching.normalize(c.get("original") or ""))

    ranked = sorted(candidates, key=lambda c: (not named(c), not (year and c.get("year") == year)))
    exact = [c for c in ranked if named(c) and (year is None or c.get("year") == year)]
    if not ranked:
        return Decision("not_found")
    if searched:
        return Decision("review", candidates=ranked, reason="Searched under another name: pick the right one.")
    if len(exact) == 1:
        return Decision("matched", exact[0], ranked)
    if exact:
        reason = f"{len(exact)} titles with this name" + (f" from {year}" if year else ": the folder has no year")
    elif any(named(c) for c in ranked):
        reason = f"This name, but not from {year}"
    else:
        reason = "No title with exactly this name"
    return Decision("review", candidates=ranked, reason=reason + ".")


def sync(conn: sqlite3.Connection) -> int:
    """Add a pending work for every movie or show id (or title, without an id) that has none; return how many."""
    have = {(r["category"], r["group_key"]) for r in conn.execute(
        "SELECT category, group_key FROM works WHERE category IN (?, ?)", MEDIA)}
    new: dict[tuple[str, str], str] = {}
    for r in conn.execute("SELECT category, title, external_ids FROM items WHERE missing_since IS NULL"
                          " AND category IN (?, ?) ORDER BY id", MEDIA):
        key = work_key(copy_key({}, r["category"], r["title"], r["external_ids"]))
        if (r["category"], key) not in have:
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
        # A person's own search term (a not-found id searched by name) is a name search too.
        if system + ":" == TITLE or work["search_title"]:
            found = look_up_name(conn, client, work)
        else:
            answer = client.details(conn, work["category"], system, value)
            found = work_fields(work["category"], answer) if answer else None
            store(conn, work["id"], found)
        if found and covers is not None:
            enrich.save_cover(covers, found["cover"])
        log.info("%s: %s", work["folder_title"], "matched" if found else "not found or unsure")
    return len(works)


def fill_companies(conn: sqlite3.Connection, client: Details, limit: int = 50) -> int:
    """Ask TMDB for the companies of matched movies and shows whose work does not hold them yet.

    TMDB's answer is usually still in the cache, so this costs few requests; return how many works were filled.
    """
    rows = conn.execute("SELECT w.id, w.category, e.value FROM works w JOIN external_ids e ON e.work_id = w.id"
                        " AND e.system = 'tmdb' WHERE w.category IN (?, ?) AND w.status = 'matched'"
                        " AND w.developers IS NULL ORDER BY w.id LIMIT ?", (*MEDIA, limit)).fetchall()
    for r in rows:
        answer = client.details(conn, r["category"], "tmdb", r["value"])
        found = work_fields(r["category"], answer) if answer else {"developers": [], "publishers": []}
        with conn:
            conn.execute("UPDATE works SET developers = ?, publishers = ? WHERE id = ?",
                         (json.dumps(found["developers"]), json.dumps(found["publishers"]), r["id"]))
    return len(rows)


def store(conn: sqlite3.Connection, work_id: int, found: dict[str, Any] | None,
          candidates: list[dict[str, Any]] | None = None, confirmed: bool = False) -> None:
    """Store a work's details (tmdb.work_fields), or that it was not found; candidates for the review page."""
    with conn:
        if found:
            conn.execute("UPDATE works SET status='matched', title=?, original_title=?, description=?, genres=?,"
                         " release_year=?, cover=?, url=?, candidates=?, confirmed=?, checked_at=?, developers=?, publishers=?"
                         " WHERE id=?",
                         (found["title"], found["original_title"], found["description"], json.dumps(found["genres"]),
                          found["release_year"], found["cover"], found["url"], json.dumps(candidates or []),
                          int(confirmed), db.utcnow_iso(),
                          # Fields from a review candidate (no details asked) carry no companies: NULL, asked later.
                          json.dumps(found["developers"]) if "developers" in found else None,
                          json.dumps(found["publishers"]) if "publishers" in found else None, work_id))
            conn.execute("INSERT OR REPLACE INTO external_ids (work_id, system, value) VALUES (?, 'tmdb', ?)",
                         (work_id, found["tmdb_id"]))
        else:
            conn.execute("UPDATE works SET status='not_found', title=NULL, original_title=NULL, description=NULL,"
                         " genres='[]', release_year=NULL, cover=NULL, url=NULL, candidates=?, confirmed=?,"
                         " checked_at=?, developers='[]', publishers='[]' WHERE id=?",
                         (json.dumps(candidates or []), int(confirmed), db.utcnow_iso(), work_id))
            conn.execute("DELETE FROM external_ids WHERE work_id = ? AND system = 'tmdb'", (work_id,))


def look_up_name(conn: sqlite3.Connection, client: Details, work: sqlite3.Row) -> dict[str, Any] | None:
    """Search TMDB for a work known by its folder name; store a sure match, or the candidates for review."""
    name, _year = name_and_year(work["search_title"] or work["folder_title"])
    found_by_name = client.search(conn, work["category"], name)
    if name.isdigit():
        # A number may be a TMDB id (a person looked the entry up on themoviedb.org): that entry comes first.
        answer = client.details(conn, work["category"], "tmdb", name)
        if answer:
            by_id = candidate(work["category"], answer)
            found_by_name = [by_id, *(c for c in found_by_name if c["tmdb_id"] != by_id["tmdb_id"])]
    decision = decide(work["folder_title"], found_by_name, work["search_title"])
    if decision.chosen:
        answer = client.details(conn, work["category"], "tmdb", str(decision.chosen["tmdb_id"]))
        if answer:
            found = work_fields(work["category"], answer)
            store(conn, work["id"], found, decision.candidates)
            return found
    status = "review" if decision.candidates else "not_found"
    with conn:
        conn.execute("UPDATE works SET status=?, candidates=?, checked_at=? WHERE id=?",
                     (status, json.dumps(decision.candidates), db.utcnow_iso(), work["id"]))
    return None


def pick(conn: sqlite3.Connection, client: Details | None, work_id: int, tmdb_id: int) -> bool:
    """Confirm one of a work's candidates (a person picked it); False if it is not among them.

    TMDB's details fill the work when it can be asked (genres are only there), else the candidate's own fields.
    """
    row = conn.execute("SELECT category, candidates FROM works WHERE id = ?", (work_id,)).fetchone()
    candidates = json.loads(row["candidates"]) if row else []
    chosen = next((c for c in candidates if c.get("tmdb_id") == tmdb_id), None)
    if chosen is None:
        return False
    answer = None
    if client is not None:
        try:
            answer = client.details(conn, row["category"], "tmdb", str(tmdb_id))
        except TmdbError as e:
            log.warning("Details of TMDB %s: %s", tmdb_id, e)
    kind = "movie" if row["category"] == "movies" else "tv"
    found = work_fields(row["category"], answer) if answer else {
        "title": chosen["name"], "original_title": chosen.get("original"), "description": chosen.get("summary") or None,
        "genres": [], "release_year": chosen.get("year"), "cover": chosen.get("cover"),
        "url": f"https://www.themoviedb.org/{kind}/{tmdb_id}", "tmdb_id": str(tmdb_id)}
    store(conn, work_id, found, candidates, confirmed=True)
    return True


def reject(conn: sqlite3.Connection, work_id: int) -> None:
    """Record that a work is not on TMDB (a person said so); the lookup will not try again."""
    row = conn.execute("SELECT candidates FROM works WHERE id = ?", (work_id,)).fetchone()
    store(conn, work_id, None, json.loads(row["candidates"]) if row else [], confirmed=True)


def work_of(conn: sqlite3.Connection, category: str, item: sqlite3.Row) -> sqlite3.Row | None:
    """Return the work of a movie or show item (by its id, else by its title), if it has one yet."""
    key = work_key(copy_key({}, category, item["title"], item["external_ids"]))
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
        """Look up one batch of movies and shows; when none waits, fill in the companies of those matched earlier."""
        return lookup_pending(conn, self.client, self.covers) or fill_companies(conn, self.client)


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
