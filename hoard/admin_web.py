"""The Admin page (libraries, clients, catalogs, events, notifications) and signing in and out as admin.

It edits the folder agent's places, shows, tests and asks for rescans; tokens are made on the command line
(python -m hoard.admin), where they are shown once.
"""
import asyncio
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import admin_auth, db, enrich, events, folder_pick, layouts, notify, places, tmdb, trees
from . import categories as category_order
from . import libraries as library_settings
from .admin import delete_source
from .admin_auth import ADMIN
from .categories import CATEGORIES, item_url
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


# An agent asks about rescans every half minute (the folder agent's POLL_SECONDS); one silent this long is not asking.
# A place due this long ago and not taken is overdue for the same reason.
QUIET = timedelta(minutes=2)
# A scan taken this long ago with no snapshot since has most likely failed (the folder agent gives up on a share
# that does not answer for 2 minutes; the place is tried again when its interval is up).
SLOW_SCAN = timedelta(minutes=10)


def libraries(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """Describe every library with its places (one source each): where, counts, last scan, schedule, a scan asked or running.

    A library is the sources with one name: a folder library spread over two disks is two places under one name.
    """
    rows = conn.execute(
        "SELECT s.*, SUM(i.id IS NOT NULL AND i.missing_since IS NULL) AS current,"
        " SUM(i.missing_since IS NOT NULL) AS missing,"
        " (SELECT requested_at FROM rescans WHERE source_id = s.id) AS rescan,"
        " (SELECT taken_at FROM rescans WHERE source_id = s.id) AS taken"
        " FROM sources s LEFT JOIN items i ON i.source_id = s.id"
        " GROUP BY s.id ORDER BY s.label COLLATE NOCASE, s.id").fetchall()
    found: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC) if now is None else now
    settings = library_settings.load(conn)
    known = layouts.load(conn)
    of_library = places.library_categories(conn)
    for r in rows:
        lib = found.get(r["label"])
        if lib is None:
            own = library_settings.get(settings, r["label"])
            lib = found[r["label"]] = {
                "name": r["label"], "color": badge_color(r["label"], r["badge_color"]), "places": [],
                "category": of_library.get(r["label"], ""),
                "titles": own.titles, "show_other": own.show_other, "original": own.original, "categories": set(),
                "title_text": ", then ".join(library_settings.SOURCE_NAMES[t] for t in own.titles)}
        if (layout := known.get(r["layout"] or "")) is not None:
            lib["categories"].add(layout.category)
        last = r["last_snapshot_at"]
        # Only folder places have a schedule here; a store agent keeps its own.
        folder = r["kind"] == "folder"
        every = places.every_of(r["scan_every"]) if folder else None
        due = places.due_at(last, r["taken"], every) if every is not None else None
        lib["places"].append({
            "id": r["id"], "kind": r["kind"], "where": r["root_path"] or r["kind"], "current": r["current"] or 0,
            "layout": r["layout"], "origin": r["origin"], "bundle": json.loads(r["bundle"]),
            "missing": r["missing"] or 0, "snapshot": last,
            "every": every, "own_every": r["scan_every"] is not None,
            "next": db.utcnow_iso(due) if due is not None and due > places.NEVER else None,
            # Due a while ago and not taken: the agent is not asking (a taken one shows as scanning instead).
            "overdue": due is not None and not r["taken"] and not r["rescan"] and now - due > QUIET,
            "rescan": r["rescan"] if not r["taken"] else None, "heartbeat": r["last_heartbeat_at"],
            # Taken by the agent: being scanned until the snapshot comes; a long silence after that means it failed.
            "scanning": r["taken"], "slow": bool(r["taken"]) and now - db.parse_utc(r["taken"]) > SLOW_SCAN,
            # An agent that has not checked in lately will not see the request until it does (if it ever does).
            "quiet": bool(r["rescan"]) and not r["taken"] and (not r["last_heartbeat_at"]
                                                               or now - db.parse_utc(r["last_heartbeat_at"]) > QUIET)})
    names = library_settings.order(conn, found)
    return [found[n] for n in names]


def groups(conn: sqlite3.Connection, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group the libraries (in their order) by category, the categories in the admin's order; the rest come last.

    A library without a layout to tell its category (a store agent's, later) goes in a group of its own, "Other".
    """
    made = []
    for cat in category_order.ordered(conn):
        mine = [lib for lib in found if lib["category"] == cat.key]
        if mine:
            made.append({"key": cat.key, "name": cat.name, "libraries": mine})
    rest = [lib for lib in found if lib["category"] not in CATEGORIES]
    return made + ([{"key": "", "name": "Other", "libraries": rest}] if rest else [])


# The outside catalogs: name, whether a person reviews unsure matches, and the .env settings that switch it on.
CATALOGS = {
    "igdb": ("IGDB", True, "IGDB_CLIENT_ID and IGDB_CLIENT_SECRET"),
    "tmdb": ("TMDB", True, "TMDB_TOKEN (the API Read Access Token from themoviedb.org/settings/api)"),
}


def catalogs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return each outside catalog, whether it is on, and the lookup counts of each category it serves."""
    on = {"igdb": credentials() is not None, "tmdb": tmdb.token() is not None}
    found = []
    for key, (name, review, off) in CATALOGS.items():
        served = [{"name": c.name, "key": c.key, **enrich.counts(conn, c.key)} for c in CATEGORIES.values()
                  if c.lookup == key]
        if served:
            found.append({"name": name, "on": on[key], "review": review, "off": off, "categories": served})
    return found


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


# What the page says after a change to a place.
DONE = {
    "added": "Place added. The agent scans it within half a minute; that first scan reports no news.",
    "saved": "Saved.",
    "rescan": "Saved. The agent scans the place again within half a minute; that scan reports no news, as the "
              "place now looks different to the comparison.",
    "deleted": "Place deleted with its items.",
    "forgot": "The missing items were forgotten.",
    "reread": "Saved and applied at once to the place's last scan; that reports no news.",
    "library": "Library saved: its titles follow the new settings at once; nothing was scanned again.",
    "renamed": "Library renamed and saved: its tab has the new name; nothing was scanned again and nothing is news.",
    "joined": "Library renamed to the name of another one: its places joined that library's tab and its settings.",
}
# Added to what the page says when the folder could not be looked at in time (saved anyway).
UNCHECKED = ("added", "rescan")
SLOW_NOTE = (" The folder did not answer in time, so it was not checked: if the share was only asleep the scan "
             "finds it, else the place keeps no scan time and the folder agent's log says why.")


def _place_form(conn: sqlite3.Connection, edit: int | None, fields: dict[str, str] | None) -> dict[str, str]:
    """Return the form's values: what was posted (shown again with its errors), the place being edited, or empty."""
    if fields is not None:
        return fields
    place = places.read(conn, edit) if edit is not None else None
    if place is None:
        return {"layout": layouts.DEFAULT}
    return {"id": str(edit), "library": place.library, "path": place.path, "layout": place.layout,
            "origin": place.origin, "bundle": ", ".join(place.bundle),
            "every": "" if place.every is None else str(place.every)}


def library_form(lib: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return what a library's settings form offers: its title list, padded to the slots, and the choices per slot.

    The choices are the folder's name and the catalogs of the categories its places hold (IGDB for games).
    """
    if lib is None:
        return None
    offered = [library_settings.FOLDER] + [c.lookup for c in CATEGORIES.values()
                                           if c.key in lib["categories"] and c.lookup]
    choices = [(key, library_settings.SOURCE_NAMES[key]) for key in dict.fromkeys(offered)]
    slots = (lib["titles"] + [""] * library_settings.TITLE_SLOTS)[:library_settings.TITLE_SLOTS]
    return {**lib, "choices": choices, "slots": slots, "media": bool(lib["categories"] & {"movies", "tv"}),
            "originals": library_settings.ORIGINAL}


def polling(found: list[dict[str, Any]]) -> bool:
    """Say whether the Libraries table should fetch itself again: a rescan is asked or running, and not stuck."""
    return any((p["rescan"] and not p["quiet"]) or (p["scanning"] and not p["slow"])
               for lib in found for p in lib["places"])


def missing(conn: sqlite3.Connection, source_id: int | None) -> dict[str, Any] | None:
    """Return a source and its missing items (title, key, since when, the item's page), or None if it has none."""
    place = conn.execute("SELECT id, label, kind, root_path FROM sources WHERE id = ?",
                         (source_id,)).fetchone() if source_id is not None else None
    if place is None:
        return None
    found = [{"title": r["title"], "key": r["key"], "missing_since": r["missing_since"],
              "url": item_url(r["category"], r["id"])}
             for r in conn.execute("SELECT id, key, category, title, missing_since FROM items WHERE source_id = ?"
                                   " AND missing_since IS NOT NULL ORDER BY title COLLATE NOCASE", (source_id,))]
    return {"place": place, "found": found} if found else None


def render(request: Request, conn: sqlite3.Connection, edit: int | None = None, delete: int | None = None,
           done: str = "", fields: dict[str, str] | None = None, errors: list[str] | None = None,
           library: str = "", preview: dict[str, Any] | None = None, gone: int | None = None) -> HTMLResponse:
    """Render the Admin page, with the place form filled in for an edit or after a refused change.

    `library` names a library whose settings form is shown (with `errors` after a refused save); `preview` is what
    the place form's settings would make of the place's last scan (trees.preview); `gone` a source whose missing
    items are listed with a button that forgets them.
    """
    covers = request.app.state.covers
    doomed = conn.execute("SELECT s.id, s.label, s.root_path, COUNT(i.id) AS items FROM sources s"
                          " LEFT JOIN items i ON i.source_id = s.id WHERE s.id = ? GROUP BY s.id",
                          (delete,)).fetchone() if delete is not None else None
    found = libraries(conn)
    return templates.TemplateResponse(request, "admin.html", {
        "libraries": found,
        "groups": groups(conn, found),
        "polling": polling(found),
        "gone": missing(conn, gone),
        "names": sorted({r[0] for r in conn.execute("SELECT label FROM sources")}, key=str.casefold),
        "default_every": places.default_every(),
        "agents": places.folder_agents(conn),
        "layouts": layouts.load(conn),
        "form": _place_form(conn, edit, fields),
        "errors": errors or [],
        "done": DONE.get(done.removesuffix("-slow"), "") + (SLOW_NOTE if done.endswith("-slow") else ""),
        "doomed": doomed,
        "preview": preview,
        "library": library_form(next((lib for lib in found if lib["name"] == library), None)),
        "clients": conn.execute("SELECT id, label, created_at FROM clients ORDER BY id").fetchall(),
        "catalogs": catalogs(conn),
        "cached": conn.execute("SELECT COUNT(*) FROM api_cache").fetchone()[0],
        "covers": sum(1 for _ in covers.glob("*.jpg")) if covers.is_dir() else 0,
        "events": dict(conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(read = 0 AND type IN ('new_item', 'new_release')), 0) AS unread,"
            " COALESCE(SUM(type = 'missing'), 0) AS missing FROM events").fetchone()),
        "notify": notifications(),
        "test": request.app.state.notify_test,
    }, status_code=400 if errors else 200)


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def admin(request: Request, edit: int | None = None, delete: int | None = None, done: str = "", library: str = "",
          missing: int | None = None, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Admin page; ?edit=ID fills the place form, ?delete=ID asks first.

    ?library=NAME shows a library's settings (name, titles), ?missing=ID lists a place's missing items.
    """
    return render(request, conn, edit, delete, done, library=library, gone=missing)


@router.get("/admin/libraries", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def libraries_body(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Libraries table's body alone, which the page fetches again while a rescan is asked or running."""
    found = libraries(conn)
    return templates.TemplateResponse(request, "_libraries.html", {"groups": groups(conn, found),
                                                                    "polling": polling(found)})


@router.post("/admin/missing/forget", include_in_schema=False, dependencies=ADMIN)
async def forget_missing(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> RedirectResponse:
    """Forget a place's missing items now instead of 30 days after they went missing (as a snapshot would).

    Their releases go with them, events keep their title without the link; works stay, as they belong to titles.
    """
    from .review import form

    source = (await form(request)).get("source", "")
    with conn:
        conn.execute("DELETE FROM items WHERE source_id = ? AND missing_since IS NOT NULL",
                     (int(source) if source.isdigit() else -1,))
    return RedirectResponse("/admin?done=forgot#libraries", status_code=303)


@router.post("/admin/places/preview", include_in_schema=False, dependencies=ADMIN)
async def preview_place(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Show what the edited place's settings would make of its last scan, with the form still filled in; saves nothing.

    A new folder cannot be previewed: the server only has the old folder's tree until the agent scans the new one.
    """
    from .review import form

    fields = await form(request)
    place, errors = places.from_form(fields, layouts.load(conn))
    source_id = int(fields["id"]) if fields.get("id", "").isdigit() else None
    before = places.read(conn, source_id) if source_id is not None else None
    if before is None:
        errors.append("Only a place that is already there can be previewed.")
    if errors:
        return render(request, conn, fields=fields, errors=errors)
    assert before is not None and source_id is not None  # an error above otherwise
    if before.path != place.path:
        found = {"ok": False, "why": "The folder changes: the agent scans the new folder after you save, so there is "
                                     "no scan of it to preview yet."}
    else:
        found = await asyncio.to_thread(trees.preview, conn, source_id, place, request.app.state.rules)
    return render(request, conn, fields=fields, preview=found)


@router.post("/admin/libraries/move", include_in_schema=False, dependencies=ADMIN)
async def library_move(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Move a library one step up or down among the libraries of its category (the Admin table and the tabs follow)."""
    from .review import form

    fields = await form(request)
    name = fields.get("name", "")
    of_library = places.library_categories(conn)
    within = [n for n, cat in of_library.items() if cat == of_library.get(name)] if name in of_library else None
    library_settings.move(conn, name, fields.get("dir") == "up", within)
    return RedirectResponse("/admin#libraries", status_code=303)


@router.post("/admin/categories/move", include_in_schema=False, dependencies=ADMIN)
async def category_move(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Move a whole category (its libraries with it) one step up or down: the start page and the menu follow."""
    from .review import form

    fields = await form(request)
    category_order.move(conn, fields.get("key", ""), fields.get("dir") == "up",
                        set(places.library_categories(conn).values()))
    return RedirectResponse("/admin#libraries", status_code=303)


@router.post("/admin/libraries/settings", include_in_schema=False, dependencies=ADMIN)
async def library_settings_save(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Save a library's settings: its name (every source with it at once) and where its titles come from.

    Items are keyed by folder name, so a new name only changes the tab. A name another library has joins the two,
    which keep that library's settings. Titles follow the settings at once: nothing is scanned or stored again.
    """
    from .review import form

    fields = await form(request)
    old, new = fields.get("old", ""), " ".join(fields.get("new", "").split())
    errors = []
    if not conn.execute("SELECT 1 FROM sources WHERE label = ?", (old,)).fetchone():
        errors.append(f"There is no library {old!r}.")
    if not new:
        errors.append("Give the library a name.")
    elif len(new) > places.NAME_MAX:
        errors.append(f"A name may be at most {places.NAME_MAX} characters.")
    of_library = places.library_categories(conn)
    if new != old and old in of_library and new in of_library and of_library[old] != of_library[new]:
        errors.append(f"{new} holds {CATEGORIES[of_library[new]].name} and {old} holds {CATEGORIES[of_library[old]].name}:"
                      " a library holds one category, so they cannot join.")
    if errors:
        return render(request, conn, errors=errors, library=old)
    titles = [fields.get(f"title{n}", "") for n in range(1, library_settings.TITLE_SLOTS + 1)]
    joined = library_settings.rename(conn, old, new)
    if not joined:
        library_settings.save(conn, library_settings.Library(
            new, [t for t in titles if t], fields.get("show_other") == "on",
            fields.get("original", library_settings.DEFAULT_ORIGINAL)))
    done = "joined" if joined else "renamed" if new != old else "library"
    return RedirectResponse(f"/admin?done={done}#libraries", status_code=303)


@router.post("/admin/places", include_in_schema=False, dependencies=ADMIN)
async def change_place(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Add, edit or delete one of the folder agent's places, then go back to the Admin page.

    A refused change shows the form again with what is wrong. Deleting takes the place's items, releases and events.
    """
    from .review import form

    fields = await form(request)
    action = fields.get("action", "")
    source_id = int(fields["id"]) if fields.get("id", "").isdigit() else None
    if action == "delete" and source_id is not None:
        if places.read(conn, source_id) is not None:
            delete_source(conn, source_id)
        return RedirectResponse("/admin?done=deleted#libraries", status_code=303)
    place, errors = places.from_form(fields, layouts.load(conn))
    agents = places.folder_agents(conn)
    agent = next((a["id"] for a in agents if str(a["id"]) == fields.get("agent")), agents[0]["id"] if agents else None)
    if action == "edit" and source_id is not None:
        row = conn.execute("SELECT agent_id FROM sources WHERE id = ? AND kind = 'folder'", (source_id,)).fetchone()
        if row is None:
            errors.append("No such place.")
        agent = row["agent_id"] if row is not None else agent
    elif action != "add":
        errors.append("Unknown change.")
    if agent is None:
        errors.append("There is no folder agent yet: the server makes one when it starts in Docker "
                      "(python -m hoard.admin ensure-agent).")
    elif place.path and places.path_taken(conn, agent, place.path, source_id if action == "edit" else None):
        errors.append(f"{place.path} is already a place.")
    if not errors and place.library and (clash := places.category_clash(
            conn, place.library, place.layout, layouts.load(conn), source_id if action == "edit" else None)):
        errors.append(clash)
    slow = False
    before = places.read(conn, source_id) if action == "edit" and source_id is not None else None
    if not errors and (before is None or before.path != place.path):
        # Only a new folder is looked at: saving a place on a sleeping share must not wait for it.
        found = await asyncio.to_thread(folder_pick.look, place.path)
        slow = found.state == "slow"
        if found.state not in ("ok", "slow"):
            errors.append(folder_pick.trouble(found, place.path))
    if errors:
        return render(request, conn, fields=fields, errors=errors)
    assert agent is not None  # an error above otherwise
    if action == "add":
        places.add(conn, agent, place)
        done = "added"
    else:
        assert source_id is not None  # checked above
        done = "saved"
        if places.update(conn, source_id, place):
            # The kept tree shows the folder with the new settings at once (no walk, the scan time stays); without
            # one (a new folder) the agent scans it, as a baseline.
            done = "reread" if trees.reread(conn, source_id, request.app.state.rules) else "rescan"
            if done == "rescan":
                places.ask_baseline(conn, source_id)
    if slow and done in UNCHECKED:
        done += "-slow"
    return RedirectResponse(f"/admin?done={done}#libraries", status_code=303)


@router.get("/admin/pick", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def pick(request: Request, path: str = "", conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the folder picker at a folder (htmx swaps it in below the place form): its sub-folders to go down to.

    Without a path it starts at the only root, or lists the roots; it never shows a folder outside them.
    """
    roots = folder_pick.roots()
    root = folder_pick.root_of(path)
    outside = f"{path} is outside the folders HOARD can show here." if path.strip() and root is None else ""
    if root is None and len(roots) == 1:
        root = roots[0]
        path = root
    taken = {r["root_path"]: r["label"] for r in conn.execute(
        "SELECT root_path, label FROM sources WHERE kind = 'folder' AND root_path IS NOT NULL")}
    context: dict[str, Any] = {"roots": roots, "outside": outside, "current": None, "taken": taken}
    if root is not None:
        current = os.path.normpath(path)
        found = folder_pick.look(current)
        # The way down from the root, each step a folder to go back up to.
        crumbs, walked = [(root, root)], root
        for part in os.path.relpath(current, root).split(os.sep):
            if part not in ("", "."):
                walked = os.path.join(walked, part)
                crumbs.append((part, walked))
        context.update(current=current, found=found, crumbs=crumbs, trouble=folder_pick.trouble(found, current),
                       folders=[(name, os.path.join(current, name)) for name in found.folders])
    return templates.TemplateResponse(request, "_pick.html", context)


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
        for i in ids:
            places.ask_scan(conn, i)
    return RedirectResponse("/admin", status_code=303)


# --- Signing in -----------------------------------------------------------------------------------------------------

def _next(target: str) -> str:
    """Return where to go after signing in: an address on this site, else the start page."""
    ok = target.startswith("/") and not target.startswith("//") and "\\" not in target
    return target if ok else "/"


def _passwords_set() -> bool:
    """Tell whether any password is set, so signing in is possible at all."""
    return admin_auth.password() is not None or bool(admin_auth.user_passwords())


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request, next: str = "/", admin: int = 0) -> HTMLResponse:
    """Render the sign-in form."""
    return templates.TemplateResponse(request, "login.html", {
        "next": _next(next), "on": _passwords_set(), "wrong": False, "need_admin": bool(admin)})


@router.post("/login", include_in_schema=False)
async def login(request: Request) -> Response:
    """Check the password; on success set the cookie and go on, else show the form again after a short wait."""
    from .review import form

    fields = await form(request)
    found = admin_auth.sign_in(fields.get("password", ""))
    wants_admin = fields.get("admin") == "1"
    # The admin form only takes the admin password; a user password there changes nothing.
    if found is not None and not (wants_admin and found[0] != admin_auth.ADMIN_ROLE):
        response = RedirectResponse(_next(fields.get("next", "/")), status_code=303)
        # HttpOnly: scripts cannot read it; Lax: other sites cannot post forms with it.
        response.set_cookie(admin_auth.COOKIE, admin_auth.cookie_value(found[1], found[0], found[2]),
                            max_age=admin_auth.DAYS * 86400, httponly=True, samesite="lax")
        return response
    await asyncio.sleep(WRONG_DELAY)
    return templates.TemplateResponse(request, "login.html", {
        "next": _next(fields.get("next", "/")), "on": _passwords_set(), "wrong": True,
        "need_admin": wants_admin}, status_code=401)


@router.post("/logout", include_in_schema=False)
def logout() -> RedirectResponse:
    """Forget the sign-in cookie and go to the start page."""
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(admin_auth.COOKIE)
    return response
