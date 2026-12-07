"""The download log: who downloaded what and when, kept for the admin's Downloads page.

One row per download that starts (a file, a folder as a zip, or a section's zip); a resumed download (a range
request that does not start at the beginning) adds none. Rows older than HOARD_DOWNLOADS_KEEP_DAYS are deleted.
"""
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import admin_auth, db
from .admin_auth import ADMIN
from .deps import get_conn
from .events import day
from .web import templates

router = APIRouter()

KEEP_DAYS = 365
PAGE = 200


def keep_days() -> int:
    """Return how many days downloads are kept (HOARD_DOWNLOADS_KEEP_DAYS, default 365); 0 or less means forever."""
    try:
        return int(os.environ.get("HOARD_DOWNLOADS_KEEP_DAYS", "").strip() or KEEP_DAYS)
    except ValueError:
        return KEEP_DAYS


def client_ip(request: Request) -> str:
    """Return the visitor's address: the last X-Forwarded-For entry (nginx sets it), else the connection's.

    Only right while every request comes through the proxy, which replaces the header; HOARD listens on the
    local machine only by default.
    """
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "")


def starts_at_the_beginning(request: Request) -> bool:
    """Tell whether this is a whole download or the first part of one (no Range header, or one from byte 0)."""
    wanted = request.headers.get("range", "").strip().lower()
    return not wanted or wanted.startswith("bytes=0-")


def record(conn: sqlite3.Connection, request: Request, kind: str, title: str, release: str | None = None,
           path: str | None = None, size: int | None = None, now: datetime | None = None) -> None:
    """Write one download to the log and delete the rows past the keep time.

    A failure to write never stops the download itself.
    """
    if not starts_at_the_beginning(request):
        return
    now = now or datetime.now(UTC)
    try:
        with conn:
            conn.execute("INSERT INTO downloads (created_at, ip, who, kind, title, release, path, size_bytes)"
                         " VALUES (?,?,?,?,?,?,?,?)",
                         (db.utcnow_iso(now), client_ip(request), admin_auth.who(request), kind, title, release, path,
                          size))
            if keep_days() > 0:
                conn.execute("DELETE FROM downloads WHERE created_at < ?",
                             (db.utcnow_iso(now - timedelta(days=keep_days())),))
    except sqlite3.Error:
        return


@router.post("/admin/downloads/clear", include_in_schema=False, dependencies=ADMIN)
def clear(request: Request) -> RedirectResponse:
    """Delete the whole download log now instead of waiting for the keep time."""
    with closing(db.connect(request.app.state.db_path)) as conn, conn:
        conn.execute("DELETE FROM downloads")
    return RedirectResponse("/admin/downloads", status_code=303)


@router.get("/admin/downloads", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def downloads(request: Request, before: int | None = None,
              conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the downloads, newest first and grouped by day, each day folded (the newest day of page one open)."""
    rows = conn.execute("SELECT * FROM downloads WHERE id < ? ORDER BY id DESC LIMIT ?",
                        (before or 2**62, PAGE + 1)).fetchall()
    days: dict[str, list[dict[str, Any]]] = {}
    for r in rows[:PAGE]:
        days.setdefault(day(r["created_at"]), []).append({
            "time": r["created_at"][11:19], "who": r["who"] or "?", "ip": r["ip"], "kind": r["kind"],
            "title": r["title"], "release": r["release"], "path": r["path"], "size": r["size_bytes"]})
    # A day's size covers the whole day, also the part of it on another page (UTC days, as the rows are stored).
    day_sizes: dict[str, int] = {}
    for r in rows[:PAGE]:
        name = day(r["created_at"])
        if name not in day_sizes:
            with closing(conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM downloads WHERE substr(created_at, 1, 10) = ?",
                                      (r["created_at"][:10],))) as one:
                day_sizes[name] = one.fetchone()[0]
    with closing(conn.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM downloads")) as total:
        count, grand = total.fetchone()
    return templates.TemplateResponse(request, "downloads.html", {
        "days": days, "day_sizes": day_sizes, "grand": grand,
        "first_page": before is None, "total": count, "keep": keep_days(),
        "older": rows[PAGE - 1]["id"] if len(rows) > PAGE else None})
