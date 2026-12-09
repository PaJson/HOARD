"""Look up what each game is in an outside catalog (IGDB), in a background thread, and keep the answer in works.

A work is the game behind every item with the same title. The thread finds works still to look up, searches the
catalog, accepts sure matches and leaves the rest for the review page. Covers are saved on disk, so the pages never
wait for an outside service. A person's choice (confirmed) is never changed by the lookup.
"""
import json
import logging
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

from modules.titles import group_key

from . import db
from .igdb import IMAGE_ID, Igdb, IgdbError, credentials, download_image
from .matching import EDITION, EXACT, Decision, decide, search_term, without_editions
from .tmdb import COVER_ID, TmdbError, download_poster

log = logging.getLogger("hoard.enrich")

# Categories that have a catalog to look things up in; others simply have no works.
CATEGORIES = ("games",)
BATCH = 25
# IGDB takes a list of ids in one query; this many games' companies are asked for at a time.
COMPANY_BATCH = 100
# The works the review page lists: unsure or not found, not settled by a person. A movie or show whose folder id
# the catalog does not know is listed too, to be searched by name instead.
WAITING = "status IN ('review', 'not_found') AND confirmed = 0"
# How long the thread rests when there is nothing to do, or after IGDB could not be reached.
IDLE_SECONDS = 3600
RETRY_SECONDS = 600


class Catalog(Protocol):
    """What the lookup needs from a catalog: candidates for a search term (Igdb, or a fake in tests)."""

    def search(self, conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
        """Return the candidates for a search term."""
        ...

    def named(self, conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
        """Return the entries named exactly like the term (case ignored)."""
        ...

    def companies(self, ids: list[int]) -> dict[int, tuple[list[str], list[str]]]:
        """Return (developers, publishers) for each catalog id."""
        ...


def sync_works(conn: sqlite3.Connection) -> int:
    """Add a work, to be looked up, for every current game title that has none; return how many were added."""
    have = {(r["category"], r["group_key"]) for r in conn.execute("SELECT category, group_key FROM works")}
    new: dict[tuple[str, str], str] = {}
    marks = ",".join("?" * len(CATEGORIES))
    for r in conn.execute(f"SELECT category, title FROM items WHERE missing_since IS NULL AND category IN ({marks})"
                          " ORDER BY id", CATEGORIES):
        key = (r["category"], group_key(r["title"]))
        if key not in have:
            new.setdefault(key, r["title"])
    with conn:
        conn.executemany("INSERT INTO works (category, group_key, folder_title) VALUES (?,?,?)",
                         [(c, k, t) for (c, k), t in new.items()])
    return len(new)


def work_for(conn: sqlite3.Connection, category: str, title: str) -> sqlite3.Row | None:
    """Return the work of an item with this category and title, if it has one yet."""
    return conn.execute("SELECT * FROM works WHERE category = ? AND group_key = ?",
                        (category, group_key(title))).fetchone()


def apply(conn: sqlite3.Connection, work_id: int, decision: Decision, confirmed: bool = False) -> None:
    """Store a decision on a work: the chosen game's data (or none), the ranked candidates and the igdb id.

    A new decision ends a split: the work joins whatever else is matched to the chosen game.
    """
    c = decision.chosen or {}
    with conn:
        conn.execute(
            "UPDATE works SET status=?, confirmed=?, alone=0, title=?, description=?, genres=?, release_year=?, cover=?,"
            " url=?, candidates=?, checked_at=?, developers=?, publishers=? WHERE id=?",
            (decision.status, int(confirmed), c.get("name"), c.get("summary"), json.dumps(c.get("genres") or []),
             c.get("year"), c.get("cover"), c.get("url"), json.dumps(decision.candidates), db.utcnow_iso(),
             # No chosen game: nothing to wait for. A candidate stored before companies were read has none: NULL.
             json.dumps(c["developers"]) if "developers" in c else (None if c else "[]"),
             json.dumps(c["publishers"]) if "publishers" in c else (None if c else "[]"), work_id))
        conn.execute("DELETE FROM external_ids WHERE work_id = ? AND system = 'igdb'", (work_id,))
        if c:
            conn.execute("INSERT INTO external_ids (work_id, system, value) VALUES (?, 'igdb', ?)",
                         (work_id, str(c["igdb_id"])))


def pick(conn: sqlite3.Connection, work_id: int, igdb_id: int) -> bool:
    """Confirm one of a work's candidates as the game; False if it is not among them."""
    row = conn.execute("SELECT candidates FROM works WHERE id = ?", (work_id,)).fetchone()
    candidates = json.loads(row["candidates"]) if row else []
    chosen = next((c for c in candidates if c["igdb_id"] == igdb_id), None)
    if chosen is None:
        return False
    apply(conn, work_id, Decision("matched", chosen, candidates), confirmed=True)
    return True


def reject(conn: sqlite3.Connection, work_id: int) -> None:
    """Record that a work is not in the catalog (a person said so); the lookup will not try again."""
    row = conn.execute("SELECT candidates FROM works WHERE id = ?", (work_id,)).fetchone()
    apply(conn, work_id, Decision("not_found", None, json.loads(row["candidates"]) if row else []), confirmed=True)


def set_alone(conn: sqlite3.Connection, work_id: int, alone: bool) -> None:
    """Split a title off the other folders matched to the same game, or let it join them again."""
    with conn:
        conn.execute("UPDATE works SET alone = ? WHERE id = ?", (int(alone), work_id))


def search_again(conn: sqlite3.Connection, work_id: int, term: str) -> None:
    """Look a work up again, with a person's search term (empty: the folder name); a person then picks."""
    with conn:
        conn.execute("UPDATE works SET status='pending', confirmed=0, search_title=? WHERE id=?",
                     (term.strip() or None, work_id))


def look_up(conn: sqlite3.Connection, work: sqlite3.Row, catalog: Catalog) -> Decision:
    """Search the catalog for one work and decide; a person's own search term always ends in review."""
    if work["search_title"]:
        found = catalog.search(conn, search_term(work["search_title"]))
        # Score against what the person typed, but let them choose: they searched because the first try failed.
        ranked = decide(work["search_title"], found).candidates
        return Decision("review" if ranked else "not_found", candidates=ranked)
    term = search_term(work["folder_title"])
    found = catalog.search(conn, term)

    def best() -> float:
        """Return the score of the best candidate found so far."""
        return max((c["score"] for c in decide(work["folder_title"], found).candidates), default=0.0)

    def add(more: list[dict[str, Any]]) -> None:
        """Add candidates that were not found yet."""
        known = {c["igdb_id"] for c in found}
        found.extend(c for c in more if c["igdb_id"] not in known)

    if best() < EXACT:
        # Search can miss a game with exactly this name; ask for the name too.
        add(catalog.named(conn, term))
    plain = without_editions(term)
    if best() < EDITION and plain and plain != term:
        # Search also misses names with edition words the entry does not have ("Grandia II Anniversary Edition").
        add(catalog.search(conn, plain))
    return decide(work["folder_title"], found)


def save_cover(covers: Path, image_id: str | None) -> Path | None:
    """Make sure a cover is on disk (download it once) and return its path; None if there is none or it failed."""
    if not image_id or not (IMAGE_ID.match(image_id) or COVER_ID.match(image_id)):
        return None
    path = covers / f"{image_id}.jpg"
    if not path.exists():
        try:
            # TMDB posters are named tmdb-<file>, IGDB covers by their plain image id.
            data = download_poster(image_id) if COVER_ID.match(image_id) else download_image(image_id)
        except (IgdbError, TmdbError) as e:
            log.warning("Cover %s: %s", image_id, e)
            return None
        covers.mkdir(parents=True, exist_ok=True)
        # Write next to it and rename, so a half-written file is never served.
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return path


def fill_companies(conn: sqlite3.Connection, catalog: Catalog, limit: int = COMPANY_BATCH) -> int:
    """Ask for the developers and publishers of matched games that were matched before they were kept.

    One request for up to `limit` games; return how many works were filled (0: none left).
    """
    rows = conn.execute("SELECT w.id, e.value FROM works w JOIN external_ids e ON e.work_id = w.id AND e.system = 'igdb'"
                        " WHERE w.category = 'games' AND w.status = 'matched' AND w.developers IS NULL"
                        " ORDER BY w.id LIMIT ?", (limit,)).fetchall()
    if not rows:
        return 0
    found = catalog.companies([int(r["value"]) for r in rows])
    with conn:
        for r in rows:
            developers, publishers = found.get(int(r["value"]), ([], []))
            conn.execute("UPDATE works SET developers = ?, publishers = ? WHERE id = ?",
                         (json.dumps(developers), json.dumps(publishers), r["id"]))
    return len(rows)


def enrich_pending(conn: sqlite3.Connection, catalog: Catalog, covers: Path | None, limit: int = BATCH) -> int:
    """Look up to `limit` works that wait for it; return how many were looked up (0: nothing left to do)."""
    sync_works(conn)
    works = conn.execute("SELECT * FROM works WHERE status = 'pending' AND category = 'games' ORDER BY id LIMIT ?",
                         (limit,)).fetchall()
    for work in works:
        decision = look_up(conn, work, catalog)
        apply(conn, work["id"], decision)
        if covers is not None and decision.chosen:
            save_cover(covers, decision.chosen.get("cover"))
        log.info("%s: %s%s", work["folder_title"], decision.status,
                 f" as {decision.chosen['name']!r}" if decision.chosen else "")
    return len(works)


def counts(conn: sqlite3.Connection, category: str = "games") -> dict[str, int]:
    """Return how many works of a category are matched, waiting for review, not found and still to look up."""
    found = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM works WHERE category = ? GROUP BY status", (category,))}
    return {s: found.get(s, 0) for s in ("matched", "review", "not_found", "pending")}


class Worker:
    """The background thread that keeps looking works up; poke() wakes it after a snapshot or a new search.

    round() does one batch (IGDB here; media_lookup.MediaWorker overrides it for TMDB); errors in PAUSE are an
    outside service that is down, logged as a warning.
    """

    PAUSE: tuple[type[Exception], ...] = (IgdbError,)
    NAME = "hoard-enrich"

    def __init__(self, db_path: str, covers: Path, catalog: Catalog | None) -> None:
        """Prepare the thread; start() runs it."""
        self.db_path, self.covers, self.catalog = db_path, covers, catalog
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name=self.NAME, daemon=True)

    def start(self) -> None:
        """Start looking works up."""
        self._thread.start()

    def poke(self) -> None:
        """Wake the thread now instead of at its next round."""
        self._wake.set()

    def stop(self) -> None:
        """Ask the thread to end and wait briefly for it (it finishes the work in hand)."""
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=10)

    def _rest(self, seconds: float) -> None:
        """Wait until poked, stopped or the time is up."""
        self._wake.wait(seconds)
        self._wake.clear()

    def round(self, conn: sqlite3.Connection) -> int:
        """Look up one batch of works; return how many (0: nothing left)."""
        if not self.catalog:
            return 0
        # When no work waits, the companies of games matched before they were kept are filled in.
        return enrich_pending(conn, self.catalog, self.covers) or fill_companies(conn, self.catalog)

    def _run(self) -> None:
        """Look works up in batches until none is left, then rest; a failure waits RETRY_SECONDS and tries again."""
        while not self._stop.is_set():
            try:
                with closing(db.connect(self.db_path)) as conn:
                    done = self.round(conn)
            except self.PAUSE as e:
                log.warning("Lookup paused: %s", e)
                self._rest(RETRY_SECONDS)
                continue
            except Exception:
                log.exception("Lookup failed")
                self._rest(RETRY_SECONDS)
                continue
            if not done:
                self._rest(IDLE_SECONDS)


def start_worker(db_path: str, covers: Path) -> Worker | None:
    """Start the lookup thread if IGDB credentials are set; otherwise return None (works wait as pending)."""
    creds = credentials()
    if creds is None:
        log.warning("IGDB_CLIENT_ID / IGDB_CLIENT_SECRET not set: games are not looked up")
        return None
    # uvicorn sets up only its own loggers; without a handler the lookup's progress would not be shown.
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    worker = Worker(db_path, covers, Igdb(*creds))
    worker.start()
    return worker
