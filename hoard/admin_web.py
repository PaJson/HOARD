"""The Admin page: the sources and clients, the catalog lookup, the events and the notification settings.

It only shows and tests; tokens are made on the command line (python -m hoard.admin), where they are shown once.
"""
import sqlite3
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import enrich, events, notify, tmdb
from .deps import get_conn
from .igdb import credentials
from .web import badge_color, templates

router = APIRouter()


def utc(stamp: str) -> str:
    """Show a stored time (2026-12-03T21:21:25Z) as '2026-12-03 21:21 UTC'."""
    return f"{stamp[:10]} {stamp[11:16]} UTC" if len(stamp) >= 16 else stamp


templates.env.filters["utc"] = utc


def sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Describe every source with its current and missing item counts and when it last reported."""
    rows = conn.execute(
        "SELECT s.*, SUM(i.id IS NOT NULL AND i.missing_since IS NULL) AS current,"
        " SUM(i.missing_since IS NOT NULL) AS missing FROM sources s LEFT JOIN items i ON i.source_id = s.id"
        " GROUP BY s.id ORDER BY s.id")
    return [{"id": r["id"], "label": r["label"], "kind": r["kind"], "badge": r["badge_text"],
             "color": badge_color(r["badge_text"] or r["label"], r["badge_color"]), "current": r["current"] or 0,
             "missing": r["missing"] or 0, "snapshot": r["last_snapshot_at"], "heartbeat": r["last_heartbeat_at"]}
            for r in rows]


def notifications() -> dict[str, Any]:
    """Describe the ntfy settings: on or off, the server's address, the topic to subscribe to; never the token."""
    found = notify.settings()
    if found is None:
        return {"on": False}
    ntfy = found.ntfy
    parts = urlsplit(ntfy.url)
    # What the skipped roles are called on the Updates page, in that page's order.
    skipped = [name for role, name in events.ROLE_NAMES.items() if role in found.skip]
    skipped += sorted(r for r in found.skip if r not in events.ROLE_NAMES)  # names HOARD does not know: typos
    return {"on": True, "server": ntfy.url, "public": parts.hostname == "ntfy.sh", "topic": ntfy.topic,
            "token": ntfy.has_token, "minimal": found.minimal, "page": found.page, "skipped": skipped}


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Admin page."""
    covers = request.app.state.covers
    return templates.TemplateResponse(request, "admin.html", {
        "sources": sources(conn),
        "clients": conn.execute("SELECT id, label, created_at FROM clients ORDER BY id").fetchall(),
        "lookup": enrich.counts(conn), "igdb": credentials() is not None,
        "tmdb": tmdb.token() is not None,
        "media": {"Movies": enrich.counts(conn, "movies"), "TV shows": enrich.counts(conn, "tv")},
        "cached": conn.execute("SELECT COUNT(*) FROM api_cache").fetchone()[0],
        "covers": sum(1 for _ in covers.glob("*.jpg")) if covers.is_dir() else 0,
        "events": dict(conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(read = 0 AND type IN ('new_item', 'new_version')), 0) AS unread,"
            " COALESCE(SUM(type = 'missing'), 0) AS missing FROM events").fetchone()),
        "notify": notifications(),
        "test": request.app.state.notify_test,
    })


@router.post("/admin/test-notify", include_in_schema=False)
def test_notify(request: Request) -> RedirectResponse:
    """Send a test notification and remember the outcome for the page (the error never holds the token)."""
    found = notify.settings()
    if found is None:
        outcome = (False, "Notifications are off: set HOARD_NTFY_URL and HOARD_NTFY_TOPIC in .env.")
    else:
        ntfy, page = found.ntfy, found.page
        try:
            ntfy.send("HOARD: test", "Notifications from HOARD reach this topic.", f"{page}/updates" if page else None)
            outcome = (True, "Test message sent.")
        except notify.NotifyError as e:
            outcome = (False, str(e))
    request.app.state.notify_test = {"ok": outcome[0], "text": outcome[1],
                                     "time": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")}
    return RedirectResponse("/admin", status_code=303)
