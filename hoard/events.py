"""Update events: what changed between two snapshots of a source, for the bell, the Updates page and clients.

A client (a desktop program) has its own token, asks for every event after the last id it saw, and marks events
read, so the page's bell and every client agree. Missing items are events too, but only for clients and a later
admin view: the bell counts new games and new releases.
"""
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple, Self

import segno
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup
from pydantic import BaseModel, Field, model_validator

from . import db
from .admin_auth import ADMIN
from .auth import hash_token
from .categories import CATEGORIES, item_url
from .deps import get_conn
from .matching import readable_title
from .review import form
from .web import shown_title, templates

router = APIRouter()
# The events that are news for a person; "missing" is bookkeeping.
NOTIFY_TYPES = ("new_item", "new_release")
# Events per page and per API answer (a client asks again with the last id for more).
PAGE = 200
# What a new release is called on the Updates page and in notifications: by its tag (an extra's kind), else by
# its role. A tag not listed here is shown as it is, capitalized.
ROLE_NAMES = {"main": "New release", "dlc": "DLC", "update": "Update", "extra": "Extra",
              # A show's seasons, told apart by the episode counts (snapshot.SEASON_EPISODES), not by a role.
              "season": "New season", "episode": "New episodes"}
# Tag names come from the database (table `tags`, edited on the Rules page); the app fills this at start and
# whenever the admin names a tag.
TAG_NAMES: dict[str, str] = {}


def kind_name(role: str | None, tag: str | None) -> str:
    """Return what a release of this role and tag is called: Update, DLC, Patch, Trainer, New release..."""
    if tag:
        return TAG_NAMES.get(tag) or tag.capitalize()
    return ROLE_NAMES.get(role or "", "New release")


class Change(NamedTuple):
    """One change a snapshot made, before it is stored as an event."""
    type: str
    item_id: int | None
    category: str
    title: str
    release: str | None = None
    role: str | None = None
    tag: str | None = None


def record(conn: sqlite3.Connection, source_id: int, changes: list[Change], stamp: str) -> None:
    """Store a snapshot's changes as unread events (inside the caller's transaction)."""
    conn.executemany(
        "INSERT INTO events (type, source_id, item_id, category, title, release, role, tag, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        [(c.type, source_id, c.item_id, c.category, c.title, c.release, c.role, c.tag, stamp) for c in changes])


def unread_count(conn: sqlite3.Connection) -> int:
    """Return how many news events are unread (the number on the bell)."""
    marks = ",".join("?" * len(NOTIFY_TYPES))
    return conn.execute(f"SELECT COUNT(*) FROM events WHERE read = 0 AND type IN ({marks})",
                        NOTIFY_TYPES).fetchone()[0]


def mark_read(conn: sqlite3.Connection, ids: list[int] | None = None, up_to: int | None = None) -> int:
    """Mark the given events, or every event up to an id, as read; return how many changed."""
    with conn:
        if up_to is not None:
            return conn.execute("UPDATE events SET read = 1 WHERE read = 0 AND id <= ?", (up_to,)).rowcount
        return sum(conn.execute("UPDATE events SET read = 1 WHERE read = 0 AND id = ?", (i,)).rowcount
                   for i in ids or [])


KEEP_DAYS = 365


def keep_days() -> int:
    """Return how many days read events are kept (HOARD_EVENTS_KEEP_DAYS, default 365); 0 or less means forever."""
    try:
        return int(os.environ.get("HOARD_EVENTS_KEEP_DAYS", "").strip() or KEEP_DAYS)
    except ValueError:
        return KEEP_DAYS


def purge_old(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """Delete events older than the keep time that are read (or never shown: missing items); return how many.

    An unread news event stays however old it is, so nothing unseen disappears; the caller commits.
    """
    days = keep_days()
    if days <= 0:
        return 0
    marks = ",".join("?" * len(NOTIFY_TYPES))
    cutoff = db.utcnow_iso((now or datetime.now(UTC)) - timedelta(days=days))
    return conn.execute(f"DELETE FROM events WHERE created_at < ? AND (read = 1 OR type NOT IN ({marks}))",
                        (cutoff, *NOTIFY_TYPES)).rowcount


def display_title(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    """Return the title to show for an event: the catalog's name, else the folder name written as a person would.

    The stored title stays the folder name (it outlives the item); the API sends that one too.
    """
    item = conn.execute("SELECT title FROM items WHERE id = ?", (row["item_id"],)).fetchone() if row["item_id"] else None
    shown = shown_title(conn, row["item_id"]) if item else row["title"]
    return readable_title(shown) if shown == row["title"] else shown


def event_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Describe one event as the API sends it."""
    url = item_url(row["category"], row["item_id"])
    return {"id": row["id"], "type": row["type"], "category": row["category"], "title": row["title"],
            "release": row["release"], "role": row["role"], "tag": row["tag"], "item_id": row["item_id"], "url": url,
            "source": {"id": row["source_id"], "label": row["label"]}, "time": row["created_at"],
            "read": bool(row["read"])}


def bell_count(request: Request) -> int:
    """Return the unread count for the bell in the top bar."""
    with closing(db.connect(request.app.state.db_path)) as conn:
        return unread_count(conn)


templates.env.globals["bell_count"] = bell_count


# --- The events API, for clients --------------------------------------------------------------------------------

def client_from_token(authorization: str = Header(default=""),
                      conn: sqlite3.Connection = Depends(get_conn)) -> int:
    """Return the id of the client whose bearer token this is; agents' tokens are refused."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Missing bearer token")
    row = conn.execute("SELECT id FROM clients WHERE token_hash = ?", (hash_token(token),)).fetchone()
    if row is None:
        raise HTTPException(401, "Invalid token")
    return row["id"]


class ReadIn(BaseModel):
    """Which events to mark read: a list of ids, or everything up to an id."""
    ids: list[int] | None = Field(default=None, max_length=1000)
    up_to: int | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        """Require exactly one of ids and up_to."""
        if (self.ids is None) == (self.up_to is None):
            raise ValueError("send either ids or up_to")
        return self


@router.get("/api/v1/events")
def get_events(since: int = 0, limit: int = PAGE, _client: int = Depends(client_from_token),
               conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
    """Return the events after an id, oldest first; ask again with last_id while more is true."""
    limit = max(1, min(limit, PAGE))
    rows = conn.execute("SELECT e.*, s.label FROM events e JOIN sources s ON s.id = e.source_id"
                        " WHERE e.id > ? ORDER BY e.id LIMIT ?", (since, limit + 1)).fetchall()
    page = [event_dict(r) for r in rows[:limit]]
    return {"events": page, "last_id": page[-1]["id"] if page else since, "more": len(rows) > limit,
            "unread": unread_count(conn)}


@router.post("/api/v1/events/read")
def post_read(body: ReadIn, _client: int = Depends(client_from_token),
              conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, int]:
    """Mark events read for the page and every client."""
    return {"marked": mark_read(conn, body.ids, body.up_to), "unread": unread_count(conn)}


# --- The Updates page --------------------------------------------------------------------------------------------

def label(row: sqlite3.Row) -> str:
    """Return what an event is called on the page: New game, New movie, Update, DLC, Patch..."""
    if row["type"] == "new_item":
        cat = CATEGORIES.get(row["category"])
        return f"New {cat.noun}" if cat else "New"
    return kind_name(row["role"], row["tag"])


def day(stamp: str) -> str:
    """Return the day of a stored UTC time as text like 'Thursday 3 December 2026'."""
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return f"{moment:%A} {moment.day} {moment:%B %Y}"


@router.get("/updates", response_class=HTMLResponse, include_in_schema=False)
def updates(request: Request, before: int | None = None,
            conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the news events, newest first and grouped by day, with the unread ones marked."""
    marks = ",".join("?" * len(NOTIFY_TYPES))
    rows = conn.execute(
        "SELECT e.*, s.label, s.badge_text, s.badge_color, i.missing_since IS NULL AND i.id IS NOT NULL AS live"
        " FROM events e JOIN sources s ON s.id = e.source_id LEFT JOIN items i ON i.id = e.item_id"
        f" WHERE e.type IN ({marks}) AND e.id < ? ORDER BY e.id DESC LIMIT ?",
        (*NOTIFY_TYPES, before or 2**62, PAGE + 1)).fetchall()
    days: dict[str, list[dict[str, Any]]] = {}
    for r in rows[:PAGE]:
        days.setdefault(day(r["created_at"]), []).append({
            "id": r["id"], "label": label(r), "type": r["type"], "role": r["role"], "title": display_title(conn, r),
            "release": r["release"], "source": r["label"], "read": bool(r["read"]),
            "url": item_url(r["category"], r["item_id"]) if r["live"] else None})
    # Imported here: notify imports this module. The topic is shown to every signed-in visitor on purpose (decided
    # 2026-12-08: they are the maintainer's own and family computers); the access token never is.
    from . import notify

    found = notify.settings()
    phone = None
    if found:
        link = notify.subscribe_link(found.ntfy)
        # Black on white with a quiet zone, whatever the page's theme; the text beside it says the same.
        qr = segno.make(link, error="l").svg_inline(scale=3, border=2, dark="#000", light="#fff",
                                                    title="QR code: subscribe in the ntfy app")
        phone = {"server": found.ntfy.url, "topic": found.ntfy.topic, "link": link, "qr": Markup(qr)}
    return templates.TemplateResponse(request, "updates.html", {
        "days": days, "unread": unread_count(conn), "newest": rows[0]["id"] if rows and before is None else None,
        "older": rows[PAGE - 1]["id"] if len(rows) > PAGE else None, "phone": phone})


@router.post("/updates/read", include_in_schema=False, dependencies=ADMIN)
async def updates_read(request: Request) -> RedirectResponse:
    """Mark every event up to the newest one shown as read (newer ones that arrived meanwhile stay unread).

    Admin only: the flag is shared by the bell, every user and the events API's clients.
    """
    fields = await form(request)
    if fields.get("up_to", "").isdigit():
        with closing(db.connect(request.app.state.db_path)) as conn:
            mark_read(conn, up_to=int(fields["up_to"]))
    return RedirectResponse("/updates", status_code=303)


@router.post("/updates/clear", include_in_schema=False, dependencies=ADMIN)
def updates_clear(request: Request) -> RedirectResponse:
    """Delete every event now, read or not, instead of waiting for the keep time.

    Admin only. Clients of the events API simply find no older events; ids keep growing, so none is repeated.
    """
    with closing(db.connect(request.app.state.db_path)) as conn, conn:
        conn.execute("DELETE FROM events")
    return RedirectResponse("/updates", status_code=303)
