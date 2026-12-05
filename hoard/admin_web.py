"""The Admin page (sources, clients, catalogs, events, notifications) and signing in and out as admin.

It shows, tests and asks for rescans; tokens are made on the command line (python -m hoard.admin), where they are
shown once.
"""
import asyncio
import hmac
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import admin_auth, db, enrich, events, notify, tmdb
from .admin_auth import ADMIN
from .categories import CATEGORIES
from .deps import get_conn
from .igdb import credentials
from .web import badge_color, templates

router = APIRouter()
# A wrong password waits this long, so guessing is slow.
WRONG_DELAY = 1.0


def utc(stamp: str) -> str:
    """Show a stored time (2026-12-03T21:21:25Z) as '2026-12-03 21:21 UTC'."""
    return f"{stamp[:10]} {stamp[11:16]} UTC" if len(stamp) >= 16 else stamp


templates.env.filters["utc"] = utc


# A place whose last scan is this far behind the newest scan of its kind missed a round (a share that was down).
BEHIND = timedelta(hours=1)


# An agent asks about rescans every half minute (the folder agent's POLL_SECONDS); one silent this long is not asking.
QUIET = timedelta(minutes=2)


def libraries(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """Describe every library with its places (one source each): where, counts, last scan, lag, a waiting rescan.

    A library is the sources with one name: a folder library spread over two disks is two places under one name.
    """
    rows = conn.execute(
        "SELECT s.*, SUM(i.id IS NOT NULL AND i.missing_since IS NULL) AS current,"
        " SUM(i.missing_since IS NOT NULL) AS missing,"
        " (SELECT requested_at FROM rescans WHERE source_id = s.id) AS rescan"
        " FROM sources s LEFT JOIN items i ON i.source_id = s.id"
        " GROUP BY s.id ORDER BY s.label COLLATE NOCASE, s.id").fetchall()
    newest: dict[str, str] = {}
    for r in rows:
        if r["last_snapshot_at"]:
            newest[r["kind"]] = max(newest.get(r["kind"], ""), r["last_snapshot_at"])
    found: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC) if now is None else now
    for r in rows:
        lib = found.setdefault(r["label"], {"name": r["label"], "color": badge_color(r["label"], r["badge_color"]),
                                            "places": []})
        last = r["last_snapshot_at"]
        lib["places"].append({
            "id": r["id"], "kind": r["kind"], "where": r["root_path"] or r["kind"], "current": r["current"] or 0,
            "missing": r["missing"] or 0, "snapshot": last,
            "behind": bool(last) and _when(newest[r["kind"]]) - _when(last) > BEHIND,
            "rescan": r["rescan"], "heartbeat": r["last_heartbeat_at"],
            # An agent that has not checked in lately will not see the request until it does (if it ever does).
            "quiet": bool(r["rescan"]) and (not r["last_heartbeat_at"]
                                            or now - _when(r["last_heartbeat_at"]) > QUIET)})
    return list(found.values())


# The outside catalogs: name, whether a person reviews unsure matches, and the .env settings that switch it on.
CATALOGS = {
    "igdb": ("IGDB", True, "IGDB_CLIENT_ID and IGDB_CLIENT_SECRET"),
    "tmdb": ("TMDB", False, "TMDB_TOKEN (the API Read Access Token from themoviedb.org/settings/api)"),
}


def catalogs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return each outside catalog, whether it is on, and the lookup counts of each category it serves."""
    on = {"igdb": credentials() is not None, "tmdb": tmdb.token() is not None}
    found = []
    for key, (name, review, off) in CATALOGS.items():
        served = [{"name": c.name, **enrich.counts(conn, c.key)} for c in CATEGORIES.values() if c.lookup == key]
        if served:
            found.append({"name": name, "on": on[key], "review": review, "off": off, "categories": served})
    return found


def _when(stamp: str) -> datetime:
    """Read a stored UTC time (2026-12-03T21:21:25Z)."""
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def notifications() -> dict[str, Any]:
    """Describe the ntfy settings: on or off, the server's address, the topic to subscribe to; never the token."""
    found = notify.settings()
    if found is None:
        return {"on": False}
    ntfy = found.ntfy
    parts = urlsplit(ntfy.url)
    # What the skipped roles and tags are called on the Updates page; other tags (a typo, or a tag HOARD has no
    # name for) as they were written.
    known = events.ROLE_NAMES | events.TAG_NAMES
    skipped = [name for kind, name in known.items() if kind in found.skip]
    skipped += sorted(k for k in found.skip if k not in known)
    return {"on": True, "server": ntfy.url, "public": parts.hostname == "ntfy.sh", "topic": ntfy.topic,
            "token": ntfy.has_token, "minimal": found.minimal, "page": found.page, "skipped": skipped}


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def admin(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Admin page."""
    covers = request.app.state.covers
    return templates.TemplateResponse(request, "admin.html", {
        "libraries": libraries(conn),
        "clients": conn.execute("SELECT id, label, created_at FROM clients ORDER BY id").fetchall(),
        "catalogs": catalogs(conn),
        "cached": conn.execute("SELECT COUNT(*) FROM api_cache").fetchone()[0],
        "covers": sum(1 for _ in covers.glob("*.jpg")) if covers.is_dir() else 0,
        "events": dict(conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(read = 0 AND type IN ('new_item', 'new_release')), 0) AS unread,"
            " COALESCE(SUM(type = 'missing'), 0) AS missing FROM events").fetchone()),
        "notify": notifications(),
        "test": request.app.state.notify_test,
    })


@router.post("/admin/test-notify", include_in_schema=False, dependencies=ADMIN)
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


@router.post("/admin/rescan", include_in_schema=False, dependencies=ADMIN)
async def rescan(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> RedirectResponse:
    """Ask the agents to scan one place (form field source) or every place now, then go back to the Admin page.

    The agent learns of it from its next heartbeat (the folder agent asks every half minute); asking twice is once.
    """
    from .review import form

    wanted = (await form(request)).get("source", "")
    ids = [row[0] for row in conn.execute("SELECT id FROM sources")]
    if wanted != "all":
        ids = [i for i in ids if str(i) == wanted]
    with conn:
        conn.executemany("INSERT OR IGNORE INTO rescans (source_id, requested_at) VALUES (?, ?)",
                         [(i, db.utcnow_iso()) for i in ids])
    return RedirectResponse("/admin", status_code=303)


# --- Signing in -----------------------------------------------------------------------------------------------------

def _next(target: str) -> str:
    """Return where to go after signing in: an address on this site, else the start page."""
    ok = target.startswith("/") and not target.startswith("//") and "\\" not in target
    return target if ok else "/"


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request, next: str = "/") -> HTMLResponse:
    """Render the sign-in form."""
    return templates.TemplateResponse(request, "login.html", {
        "next": _next(next), "on": admin_auth.password() is not None, "wrong": False})


@router.post("/login", include_in_schema=False)
async def login(request: Request) -> Response:
    """Check the password; on success set the cookie and go on, else show the form again after a short wait."""
    from .review import form

    fields = await form(request)
    secret = admin_auth.password()
    given = fields.get("password", "")
    if secret is not None and hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8")):
        response = RedirectResponse(_next(fields.get("next", "/")), status_code=303)
        # HttpOnly: scripts cannot read it; Lax: other sites cannot post forms with it.
        response.set_cookie(admin_auth.COOKIE, admin_auth.cookie_value(secret), max_age=admin_auth.DAYS * 86400,
                            httponly=True, samesite="lax")
        return response
    await asyncio.sleep(WRONG_DELAY)
    return templates.TemplateResponse(request, "login.html", {
        "next": _next(fields.get("next", "/")), "on": secret is not None, "wrong": True}, status_code=401)


@router.post("/logout", include_in_schema=False)
def logout() -> RedirectResponse:
    """Forget the admin cookie and go to the start page."""
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(admin_auth.COOKIE)
    return response
