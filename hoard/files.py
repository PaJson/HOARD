"""Browse and download the files behind a version (kind "files", a server path).

A version's path is the root. Everything below it is addressed by a relative path, so a
download of "the whole version" is just the shortest path. No path may leave the root.
"""
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from .deps import get_conn
from .web import templates

router = APIRouter()

MAX_ENTRIES = 2000


def version_root(conn: sqlite3.Connection, version_id: int) -> str:
    """Return the file or folder path behind a downloadable version, or raise 404."""
    row = conn.execute("SELECT kind, location FROM versions WHERE id = ?",
                       (version_id,)).fetchone()
    if row is None or row["kind"] != "files":
        raise HTTPException(404, "Not found")
    location = json.loads(row["location"] or "{}")
    if location.get("type") != "server_path" or not location.get("path"):
        raise HTTPException(404, "Not found")
    return location["path"]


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
    entries.sort(key=lambda x: (not x["is_dir"], x["label"].lower()))
    return entries


@router.get("/v/{version_id}/list", response_class=HTMLResponse, include_in_schema=False)
def list_version(request: Request, version_id: int, path: str = "",
                 conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """One folder level of a version, as rows for the item page."""
    target = resolve_inside(version_root(conn, version_id), path)
    ctx = {"version_id": version_id, "entries": [], "more": 0, "error": None}
    if not target.is_dir():
        raise HTTPException(404, "Not a folder")
    try:
        entries = list_dir(target, path.strip("/"))
    except OSError as e:
        # A share can be offline or slow: say so in the page instead of failing it.
        ctx["error"] = f"Cannot read this folder: {e.strerror or e}"
    else:
        ctx["entries"] = entries[:MAX_ENTRIES]
        ctx["more"] = max(0, len(entries) - MAX_ENTRIES)
    return templates.TemplateResponse(request, "_children.html", ctx)


@router.get("/dl/{version_id}/{path:path}", include_in_schema=False)
def download(version_id: int, path: str = "",
             conn: sqlite3.Connection = Depends(get_conn)) -> FileResponse:
    """A single file, with HTTP range support. Folders come with the zip step."""
    target = resolve_inside(version_root(conn, version_id), path)
    if target.is_dir():
        raise HTTPException(501, "Downloading a folder is not available yet")
    return FileResponse(target, filename=target.name, media_type="application/octet-stream")
