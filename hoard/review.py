"""The review page, where a person settles the lookups that were not sure, and the cached covers.

Games come from IGDB (by title), movies and shows from TMDB (only those found by name); one section per category.
Forms post plain URL-encoded bodies, read here without a form library. The page and its actions need the admin
password (admin_auth); the covers are open, as the game pages show them.
"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from modules.titles import group_key

from . import db, enrich, media_lookup
from .admin_auth import ADMIN
from .categories import CATEGORIES, ID_NAMES, ID_PAGES, ordered
from .deps import get_conn
from .grouping import copy_key
from .igdb import IMAGE_ID, credentials
from .matching import decide, search_term
from .tmdb import COVER_ID, Tmdb, token
from .web import templates

router = APIRouter()
# Candidates shown per work; the rest are rarely the right one.
SHOWN = 6
# The categories a person reviews, with the catalog that looks them up; a movie or show only when found by name.
REVIEWED = {"games": "IGDB", "movies": "TMDB", "tv": "TMDB"}


async def form(request: Request) -> dict[str, str]:
    """Return the fields of a posted form (the first value of each)."""
    return {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}


def back_to(fields: dict[str, str], default: str = "/review") -> RedirectResponse:
    """Redirect to the page the form came from (only an address on this site), else the default."""
    target = fields.get("back", "")
    ok = target.startswith("/") and not target.startswith("//") and "\\" not in target
    return RedirectResponse(target if ok else default, status_code=303)


def first_items(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """Return the first current item of every work, by (category, work group key), to link a work to its page.

    A game's work is its title group; a movie's or show's its id or, without one, its title ("title:alien (1979)").
    """
    found: dict[tuple[str, str], int] = {}
    for r in conn.execute("SELECT id, category, title, external_ids FROM items WHERE missing_since IS NULL"
                          " AND category IN ('games', 'movies', 'tv') ORDER BY id"):
        if r["category"] == "games":
            key = group_key(r["title"])
        else:
            key = media_lookup.work_key(copy_key({}, r["category"], r["title"], r["external_ids"]))
        found.setdefault((r["category"], key), r["id"])
    return found


def folder_contents(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Return the release names of every current game title group, the game itself first.

    Shown on the review cards: a release name often tells the year or the edition (Black_And_White-FLT).
    """
    found: dict[str, list[str]] = {}
    for r in conn.execute("SELECT i.title, r.label FROM releases r JOIN items i ON i.id = r.item_id"
                          " WHERE i.category = 'games' AND i.missing_since IS NULL"
                          " ORDER BY r.role != 'main', r.label COLLATE NOCASE"):
        labels = found.setdefault(group_key(r["title"]), [])
        if r["label"] not in labels:
            labels.append(r["label"])
    return found


def card(work: sqlite3.Row, items: dict[tuple[str, str], int],
         contents: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Describe one work for the review page: its item, what was searched, why it is unsure and the candidates."""
    candidates = json.loads(work["candidates"])
    cat = CATEGORIES[work["category"]]
    # The reason is worked out again from the stored candidates, as the lookup decided.
    if work["status"] != "review":
        reason = ""
    elif work["search_title"]:
        reason = "Searched under another name: pick the right one."
    elif cat.key == "games":
        reason = decide(work["folder_title"], candidates).reason
    else:
        reason = media_lookup.decide(work["folder_title"], candidates).reason
    item_id = items.get((cat.key, work["group_key"]))
    # A movie or show found by the id in its folder name: the id, and its page at the catalog to check it.
    system, _, value = work["group_key"].partition(":")
    ident = None
    if cat.key != "games" and system != "title":
        page = ID_PAGES.get((cat.key, system))
        ident = {"name": ID_NAMES.get(system, system), "value": value, "url": page.format(value) if page else None}
    return {"id": work["id"], "folder_title": work["folder_title"], "item_id": item_id,
            "url": f"{cat.url}/{item_id}" if item_id else None, "noun": cat.noun,
            "catalog": REVIEWED.get(cat.key, cat.lookup.upper()),
            "term": search_term(work["search_title"] or work["folder_title"]), "status": work["status"],
            "confirmed": bool(work["confirmed"]), "title": work["title"], "year": work["release_year"],
            "candidates": candidates[:SHOWN], "reason": reason, "ident": ident,
            "contents": (contents or {}).get(work["group_key"], [])}


@router.get("/review", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def review(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the lookups a person must settle: unsure matches first, then titles the catalog did not find."""
    enrich.sync_works(conn)
    items = first_items(conn)
    contents = folder_contents(conn)
    # Only works whose item still exists; a title that left every library keeps its work but is not listed.
    rows = [w for w in conn.execute(f"SELECT * FROM works WHERE {enrich.WAITING} ORDER BY folder_title COLLATE NOCASE")
            if (w["category"], w["group_key"]) in items]
    # One folded section per category; Games always (it is what IGDB serves), the others when they have something.
    groups = [{"cat": cat, "catalog": REVIEWED[cat.key], "counts": enrich.counts(conn, cat.key),
               "configured": (credentials() if cat.key == "games" else token()) is not None,
               "unsure": [card(w, items, contents) for w in mine if w["status"] == "review"],
               "missing": [card(w, items, contents) for w in mine if w["status"] == "not_found"]}
              for cat in ordered(conn) if cat.key in REVIEWED
              for mine in [[w for w in rows if w["category"] == cat.key]] if cat.key == "games" or mine]
    return templates.TemplateResponse(request, "review.html", {
        "groups": groups, "configured": credentials() is not None,
    })


@router.get("/review/{work_id}", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def review_one(request: Request, work_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render one work's lookup, to change a match from the game's page."""
    work = conn.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
    if work is None:
        raise HTTPException(404, "Not found")
    system = "igdb" if work["category"] == "games" else "tmdb"
    chosen = conn.execute("SELECT value FROM external_ids WHERE work_id = ? AND system = ?",
                          (work_id, system)).fetchone()
    configured = (credentials() if system == "igdb" else token()) is not None
    return templates.TemplateResponse(request, "review_one.html", {
        "w": card(work, first_items(conn), folder_contents(conn)), "configured": configured,
        "picked": int(chosen["value"]) if chosen else None})


def _work(conn: sqlite3.Connection, work_id: int) -> str:
    """Return the work's category; fail with 404 unless the work exists."""
    row = conn.execute("SELECT category FROM works WHERE id = ?", (work_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Not found")
    return row["category"]


def decided(request: Request, fields: dict[str, str], work_id: int) -> Response:
    """Answer a pick or a "not on IGDB": the decided card in place for the list page's htmx, else a redirect.

    In place, the list keeps its scroll position and the next card is right there; without scripts the form
    still works through the redirect.
    """
    if request.headers.get("HX-Request") != "true":
        return back_to(fields)
    with closing(db.connect(request.app.state.db_path)) as conn:
        work = conn.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
        shown = card(work, first_items(conn))
    return templates.TemplateResponse(request, "_review_done.html", {"w": work, "card": shown})


@router.post("/review/{work_id}/pick", include_in_schema=False, dependencies=ADMIN)
async def review_pick(request: Request, work_id: int) -> Response:
    """Confirm one candidate as the game (igdb_id) or the movie or show (tmdb_id), and save its cover.

    A movie or show is filled from TMDB's details when TMDB_TOKEN is set (one request), else from the candidate.
    """
    fields = await form(request)
    with closing(db.connect(request.app.state.db_path)) as conn:
        if _work(conn, work_id) == "games":
            ok = fields.get("igdb_id", "").isdigit() and enrich.pick(conn, work_id, int(fields["igdb_id"]))
        else:
            access = token()
            ok = fields.get("tmdb_id", "").isdigit() and media_lookup.pick(
                conn, Tmdb(access) if access else None, work_id, int(fields["tmdb_id"]))
        if not ok:
            raise HTTPException(400, "Not one of this title's candidates")
        cover = conn.execute("SELECT cover FROM works WHERE id = ?", (work_id,)).fetchone()["cover"]
    enrich.save_cover(request.app.state.covers, cover)
    return decided(request, fields, work_id)


@router.post("/review/{work_id}/none", include_in_schema=False, dependencies=ADMIN)
async def review_none(request: Request, work_id: int) -> Response:
    """Record that the game is not in the catalog, so it is not asked about again."""
    fields = await form(request)
    with closing(db.connect(request.app.state.db_path)) as conn:
        if _work(conn, work_id) == "games":
            enrich.reject(conn, work_id)
        else:
            media_lookup.reject(conn, work_id)
    return decided(request, fields, work_id)


@router.post("/review/{work_id}/split", include_in_schema=False, dependencies=ADMIN)
async def review_split(request: Request, work_id: int) -> RedirectResponse:
    """Split a game's folder off the others matched to the same IGDB game (alone=1), or join it again (alone=0)."""
    fields = await form(request)
    with closing(db.connect(request.app.state.db_path)) as conn:
        if _work(conn, work_id) != "games":
            raise HTTPException(400, "Only games are joined by their match")
        enrich.set_alone(conn, work_id, fields.get("alone") == "1")
    return back_to(fields)


@router.post("/review/{work_id}/search", include_in_schema=False, dependencies=ADMIN)
async def review_search(request: Request, work_id: int) -> RedirectResponse:
    """Look the game up again under another name; the new candidates come back to the review list."""
    fields = await form(request)
    with closing(db.connect(request.app.state.db_path)) as conn:
        category = _work(conn, work_id)
        enrich.search_again(conn, work_id, fields.get("q", "")[:200])
    worker = request.app.state.worker if category == "games" else request.app.state.media_worker
    if worker is not None:
        worker.poke()
    return back_to(fields)


@router.get("/covers/{image_id}.jpg", include_in_schema=False)
def cover(request: Request, image_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> FileResponse:
    """Serve a cover from disk; a candidate's cover is downloaded the first time it is shown.

    Only covers named by a work (its own or a candidate's) are fetched, so this is no open proxy.
    """
    if not (IMAGE_ID.match(image_id) or COVER_ID.match(image_id)):
        raise HTTPException(404, "Not found")
    covers: Path = request.app.state.covers
    path = covers / f"{image_id}.jpg"
    if not path.exists():
        named = conn.execute("SELECT 1 FROM works WHERE cover = ? OR instr(candidates, ?) > 0 LIMIT 1",
                             (image_id, json.dumps({"cover": image_id})[1:-1])).fetchone()
        if named is None or enrich.save_cover(covers, image_id) is None:
            raise HTTPException(404, "Not found")
    # A cover never changes under its id, so the browser may keep it.
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000"})
