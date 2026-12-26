"""The download log: who downloaded what, when and how it ended, kept for the admin's Downloads page.

One row per download that starts (a file, a folder as a zip, or a section's zip); a resumed download (a range
request that does not start at the beginning) goes on in its row. Rows older than HOARD_DOWNLOADS_KEEP_DAYS are deleted.
"""
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import admin_auth, db
from .admin_auth import ADMIN
from .deps import get_conn
from .events import day
from .review import form
from .transfers import FollowedResponse, Transfers
from .web import templates

router = APIRouter()

KEEP_DAYS = 365
PAGE = 200
# The settings row that holds the newest download the admin has cleared from the badge (its id).
CLEARED_KEY = "downloads_cleared"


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
           path: str | None = None, size: int | None = None, now: datetime | None = None) -> int | None:
    """Write one download to the log, delete the rows past the keep time and return the new row's id.

    A failure to write never stops the download itself: it returns None.
    """
    now = now or datetime.now(UTC)
    try:
        with conn:
            row_id = conn.execute("INSERT INTO downloads (created_at, ip, who, kind, title, release, path, size_bytes)"
                                  " VALUES (?,?,?,?,?,?,?,?)",
                                  (db.utcnow_iso(now), client_ip(request), admin_auth.who(request), kind, title,
                                   release, path, size)).lastrowid
            if keep_days() > 0:
                conn.execute("DELETE FROM downloads WHERE created_at < ?",
                             (db.utcnow_iso(now - timedelta(days=keep_days())),))
    except sqlite3.Error:
        return None
    return row_id


def follow(conn: sqlite3.Connection, request: Request, response: Response, kind: str, title: str,
           release: str | None, path: str | None, size: int) -> Response:
    """Log a download that starts and return its response, wrapped so its progress and end are recorded.

    A later part or a resume (a range from further on) goes on in the row of the same address, person and computer.
    """
    running: Transfers = request.app.state.transfers
    key = (admin_auth.who(request), client_ip(request), request.url.path)
    if starts_at_the_beginning(request):
        row_id = record(conn, request, kind, title, release, path, size)
        transfer = running.start(row_id, key, size) if row_id is not None else None
    else:
        transfer = running.resumed(key, size)
    return FollowedResponse(response, running, transfer) if transfer is not None else response


def span(seconds: float) -> str:
    """Return a length of time in its two largest units: '45 s', '12 min 5 s', '2 h 3 min'."""
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s"
    if whole < 3600:
        return f"{whole // 60} min {whole % 60} s"
    return f"{whole // 3600} h {whole % 3600 // 60} min"


templates.env.filters["span"] = span


def shown(r: sqlite3.Row) -> dict[str, Any]:
    """Return one row of the log as the page shows it, with how it ended.

    The average speed is left out under a second: such a file only went into the network's buffers.
    """
    start, end, size, sent, seconds = (r["created_at"], r["finished_at"], r["size_bytes"], r["sent_bytes"],
                                       r["seconds"])
    whole = end is not None and sent >= (size or 0)
    return {
        "id": r["id"], "time": start[11:19], "who": r["who"] or "?", "ip": r["ip"], "kind": r["kind"],
        "title": r["title"], "release": r["release"], "path": r["path"], "size": size,
        # The end's date is only worth its room when it is not the day the row is listed under.
        "end": None if end is None else end[11:19] if end[:10] == start[:10] else f"{end[:10]} {end[11:19]}",
        "state": "unknown" if end is None else "done" if whole else "stopped",
        "sent": sent, "percent": sent * 100 // size if end is not None and size else None,
        "seconds": seconds, "speed": sent / seconds if seconds and seconds >= 1 else None}


def running_now(request: Request, conn: sqlite3.Connection) -> dict[str, Any]:
    """Return what the In progress section needs: the running downloads, newest first, and the list's version."""
    transfers: Transfers = request.app.state.transfers
    # The version is read first: a download that ends in between then makes the page reload once more, never too few.
    version, progress = transfers.version, transfers.progress()
    marks = ",".join("?" * len(progress))
    rows = conn.execute(f"SELECT * FROM downloads WHERE id IN ({marks}) ORDER BY id DESC", tuple(progress)).fetchall()
    # Running since before today: the date is needed, as this section has no day heading.
    today = db.utcnow_iso()[:10]
    return {"version": version, "running": [
        shown(r) | {"p": progress[r["id"]],
                    "since": r["created_at"][11:19] if r["created_at"][:10] == today
                    else f"{r['created_at'][:10]} {r['created_at'][11:19]}"} for r in rows]}


def cleared_up_to(conn: sqlite3.Connection) -> int:
    """Return the id of the newest download cleared from the badge, 0 when it was never cleared."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (CLEARED_KEY,)).fetchone()
    return int(row["value"]) if row else 0


def set_cleared(conn: sqlite3.Connection, up_to: int) -> None:
    """Remember the newest download cleared from the badge, never past the newest in the log; the caller commits.

    SQLite gives the ids of deleted newest rows out again, so a mark past the log would hide coming downloads.
    """
    newest = conn.execute("SELECT COALESCE(MAX(id), 0) AS id FROM downloads").fetchone()["id"]
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (CLEARED_KEY, str(min(up_to, newest))))


def new_downloads(request: Request) -> int:
    """Return how many downloads started since the badge was cleared, for the count in the top bar."""
    with closing(db.connect(request.app.state.db_path)) as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM downloads WHERE id > ?", (cleared_up_to(conn),)).fetchone()["n"]


templates.env.globals["new_downloads"] = new_downloads


@router.post("/admin/downloads/clear-badge", include_in_schema=False, dependencies=ADMIN)
async def clear_badge(request: Request) -> RedirectResponse:
    """Reset the badge, keeping the log; a download that started after the page was shown (past `up_to`) still counts."""
    fields = await form(request)
    if fields.get("up_to", "").isdigit():
        with closing(db.connect(request.app.state.db_path)) as conn, conn:
            set_cleared(conn, max(int(fields["up_to"]), cleared_up_to(conn)))
    return RedirectResponse("/admin/downloads", status_code=303)


@router.post("/admin/downloads/clear", include_in_schema=False, dependencies=ADMIN)
def clear(request: Request) -> RedirectResponse:
    """Delete the whole download log now instead of waiting for the keep time; running downloads stay in it."""
    running = tuple(request.app.state.transfers.progress())
    with closing(db.connect(request.app.state.db_path)) as conn, conn:
        conn.execute(f"DELETE FROM downloads WHERE id NOT IN ({','.join('?' * len(running))})", running)
        set_cleared(conn, cleared_up_to(conn))
    return RedirectResponse("/admin/downloads", status_code=303)


@router.get("/admin/downloads/running", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def running(request: Request, version: int, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the In progress section, which asks for itself again; the whole page reloads when the list changed."""
    now = running_now(request, conn)
    headers = {"HX-Refresh": "true"} if now["version"] != version else None
    return templates.TemplateResponse(request, "_downloads_running.html", now, headers=headers)


@router.get("/admin/downloads", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def downloads(request: Request, before: int | None = None,
              conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the downloads, newest first and grouped by day, each day folded (the newest day of page one open).

    The running ones are in a section of their own above the days, on the first page.
    """
    now = running_now(request, conn)
    live = tuple(r["id"] for r in now["running"])
    ended = f"id NOT IN ({','.join('?' * len(live))})"
    rows = conn.execute(f"SELECT * FROM downloads WHERE id < ? AND {ended} ORDER BY id DESC LIMIT ?",
                        (before or 2**62, *live, PAGE + 1)).fetchall()
    days: dict[str, list[dict[str, Any]]] = {}
    for r in rows[:PAGE]:
        days.setdefault(day(r["created_at"]), []).append(shown(r))
    # A day's size covers the whole day, also the part of it on another page (UTC days, as the rows are stored).
    day_sizes: dict[str, int] = {}
    for r in rows[:PAGE]:
        name = day(r["created_at"])
        if name not in day_sizes:
            with closing(conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM downloads"
                                      f" WHERE substr(created_at, 1, 10) = ? AND {ended}",
                                      (r["created_at"][:10], *live))) as one:
                day_sizes[name] = one.fetchone()[0]
    with closing(conn.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0), COALESCE(MAX(id), 0)"
                              " FROM downloads")) as total:
        count, grand, newest = total.fetchone()
    return templates.TemplateResponse(request, "downloads.html", now | {
        "days": days, "day_sizes": day_sizes, "grand": grand, "newest": newest,
        "first_page": before is None, "total": count, "keep": keep_days(),
        "older": rows[PAGE - 1]["id"] if len(rows) > PAGE else None})
