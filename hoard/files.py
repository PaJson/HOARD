"""Browse and download the files behind a release (delivery "files", a server path).

A release's path is the root. Everything below it is addressed by a relative path, so a
download of "the whole release" is just the shortest path. No path may leave the root.
"""
import json
import os
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse

from . import download_log, zipstream
from .categories import CATEGORIES
from .deps import get_conn
from .grouping import copy_ids
from .web import natural_key, shown_title, templates

router = APIRouter()

MAX_ENTRIES = 2000


def release_root(conn: sqlite3.Connection, release_id: int) -> str:
    """Return the file or folder path behind a downloadable release, or raise 404."""
    row = conn.execute("SELECT delivery, location FROM releases WHERE id = ?",
                       (release_id,)).fetchone()
    if row is None or row["delivery"] != "files":
        raise HTTPException(404, "Not found")
    location = json.loads(row["location"] or "{}")
    if location.get("type") != "server_path" or not location.get("path"):
        raise HTTPException(404, "Not found")
    return location["path"]


def release_only(conn: sqlite3.Connection, release_id: int) -> list[str] | None:
    """Return the names a release is limited to (`location.only`: one GOG installer set in a shared folder), or None."""
    row = conn.execute("SELECT location FROM releases WHERE id = ?", (release_id,)).fetchone()
    only = json.loads(row["location"] or "{}").get("only") if row else None
    return list(only) if only else None


def check_only(only: list[str] | None, rel: str) -> None:
    """Refuse (404) a path outside the files a limited release owns; any path is fine for an unlimited one."""
    if only is None:
        return
    first = next((p for p in rel.split("/") if p), None)
    if first is not None and first not in only:
        raise HTTPException(404, "Not found")


def limited_roots(base: Path, only: list[str], top: str) -> list[tuple[str, Path]]:
    """Return the zip roots of a limited release: each owned file that exists, under one top folder named `top`."""
    return [(f"{top}/{n}", base / n) for n in only if (base / n).is_file() and not (base / n).is_symlink()]


def safe_name(text: str) -> str:
    """Make a release label usable as a folder and zip name."""
    return "".join("_" if c in '<>:"/\\|?*' else c for c in text).strip(" .") or "release"


def resolve_inside(root: str, rel: str) -> Path:
    """The real path of `rel` below `root`, or 404 if it does not exist or escapes the root.

    The root and the target are both fully resolved (symlinks followed) before comparing,
    so "..", absolute paths and symlinks pointing outside are all refused.
    """
    try:
        base = Path(root).resolve(strict=True)
        target = base.joinpath(*[p for p in rel.split("/") if p]).resolve(strict=True)
    except (OSError, ValueError):
        raise HTTPException(404, "Not found") from None
    if target != base and base not in target.parents:
        raise HTTPException(404, "Not found")
    return target


def list_dir(directory: Path, rel: str) -> list[dict[str, Any]]:
    """Folders first, then files, by name. Symlinks are skipped."""
    entries = []
    with os.scandir(directory) as it:
        for e in it:
            if e.is_symlink():
                continue
            is_dir = e.is_dir(follow_symlinks=False)
            entries.append({
                "label": e.name, "rel": f"{rel}/{e.name}".strip("/"), "is_dir": is_dir,
                "size": None if is_dir else e.stat(follow_symlinks=False).st_size,
                "files": None, "path": None, "browsable": True,
            })
    entries.sort(key=lambda x: (not x["is_dir"], natural_key(x["label"])))
    return entries


@router.get("/r/{release_id}/list", response_class=HTMLResponse, include_in_schema=False)
def list_release(request: Request, release_id: int, path: str = "",
                 conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """One folder level of a release, as rows for the item page."""
    only = release_only(conn, release_id)
    check_only(only, path)
    target = resolve_inside(release_root(conn, release_id), path)
    ctx = {"release_id": release_id, "entries": [], "more": 0, "error": None}
    if not target.is_dir():
        raise HTTPException(404, "Not a folder")
    try:
        entries = list_dir(target, path.strip("/"))
        if only is not None and not path.strip("/"):
            entries = [e for e in entries if e["label"] in only]
    except OSError as e:
        # A share can be offline or slow: say so in the page instead of failing it.
        ctx["error"] = f"Cannot read this folder: {e.strerror or e}"
    else:
        ctx["entries"] = entries[:MAX_ENTRIES]
        ctx["more"] = max(0, len(entries) - MAX_ENTRIES)
    return templates.TemplateResponse(request, "_children.html", ctx)


def zip_response(roots: list[tuple[str, Path]], zip_name: str) -> StreamingResponse:
    """Stream the given (name, path) roots as one stored zip with an exact Content-Length."""
    try:
        entries = zipstream.collect(roots)
    except OSError as e:
        # A share can be offline or slow: refuse before sending anything.
        raise HTTPException(503, f"Cannot read the files: {e.strerror or e}") from None
    if not entries:
        raise HTTPException(404, "Nothing to put in a zip")
    # The ASCII name is for old clients; filename* carries the real UTF-8 name.
    ascii_name = zip_name.encode("ascii", "replace").decode().replace('"', "_").replace("?", "_")
    headers = {
        "Content-Length": str(zipstream.total_length(entries)),
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(zip_name)}",
    }
    return StreamingResponse(zipstream.stream(entries), media_type="application/zip", headers=headers)


@router.get("/dl/{release_id}/{path:path}", include_in_schema=False)
def download(request: Request, release_id: int, path: str = "",
             conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """A file with HTTP range support, or a folder as one streamed zip (no ranges: a drop restarts).

    Each download is written to the log (the admin's Downloads page) when it starts and followed to its end.
    """
    only = release_only(conn, release_id)
    check_only(only, path)
    target = resolve_inside(release_root(conn, release_id), path)
    row = conn.execute("SELECT r.label, i.id AS item_id, i.title FROM releases r JOIN items i ON i.id = r.item_id WHERE r.id = ?",
                       (release_id,)).fetchone()
    title, label = (shown_title(conn, row["item_id"]), row["label"]) if row else ("?", None)
    if target.is_dir():
        name = safe_name(label or target.name) if only is not None and not path.strip("/") else target.name
        roots = limited_roots(target, only, name) if only is not None and not path.strip("/") else [(name, target)]
        zipped = zip_response(roots, f"{name}.zip")
        return download_log.follow(conn, request, zipped, "folder zip", title, label, path.strip("/") or None,
                                   int(zipped.headers["Content-Length"]))
    sent = FileResponse(target, filename=target.name, media_type="application/octet-stream")
    return download_log.follow(conn, request, sent, "file", title, label, path.strip("/") or None,
                               target.stat().st_size)


@router.get("/zip/{item_id}/{role}", include_in_schema=False)
def download_section(request: Request, item_id: int, role: str,
                     conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Every downloadable release of one role of an item, from all its copies, in one zip: one top folder each."""
    item = conn.execute("SELECT title, category FROM items WHERE id = ?", (item_id,)).fetchone()
    cat = CATEGORIES.get(item["category"]) if item else None
    titles = dict(cat.sections) if cat else {}
    if item is None or role not in titles:
        raise HTTPException(404, "Not found")
    # Every copy (the same game or movie in several libraries) contributes its releases.
    ids = copy_ids(conn, item_id)
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id, label FROM releases WHERE item_id IN ({marks}) AND role = ? AND delivery = 'files'"
                        " ORDER BY label COLLATE NOCASE", (*ids, role)).fetchall()
    roots: list[tuple[str, Path]] = []
    taken: set[str] = set()
    for r in rows:
        try:
            base = resolve_inside(release_root(conn, r["id"]), "")
        except HTTPException:
            continue  # a release whose files are gone must not block the others
        only = release_only(conn, r["id"])
        # Two releases can share a folder name: number the later ones. A limited release is named by its label.
        own = safe_name(r["label"]) if only is not None else base.name
        name, n = own, 2
        while name.lower() in taken:
            name, n = f"{own} ({n})", n + 1
        taken.add(name.lower())
        roots += limited_roots(base, only, name) if only is not None else [(name, base)]
    if not roots:
        raise HTTPException(404, "Nothing to put in a zip")
    zipped = zip_response(roots, f"{item['title']} - {titles[role]}.zip")
    return download_log.follow(conn, request, zipped, "section zip", shown_title(conn, item_id), titles[role], None,
                               int(zipped.headers["Content-Length"]))
