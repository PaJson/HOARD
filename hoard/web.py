"""Server-rendered pages."""
import hashlib
import json
import sqlite3
import unicodedata
import zlib
from functools import cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from modules import app_info

from .deps import get_conn

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

ROLE_SECTIONS = [
    ("main", "Game"),
    ("patch", "Patches"),
    ("update", "Updates"),
    ("dlc", "DLC"),
    ("crack", "Cracks"),
    ("requirement", "Requirements"),
    ("installer", "Online installers"),
    ("extra", "Extras"),
    ("doc", "Documents"),
]


def filesize(num: float | None) -> str:
    """Format a byte count like 3.00 GiB; '-' when it is unknown."""
    if num is None:
        return "-"
    num = float(num)
    for unit in ("B", "KiB", "MiB"):
        if num < 1024:
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.2f} {unit}"
        num /= 1024
    return f"{num:.2f} GiB"


def badge_color(text: str | None, source_color: str | None = None) -> str:
    """The source's own colour if it has one, otherwise a stable colour from the text."""
    if source_color:
        return source_color
    return f"hsl({zlib.crc32((text or '').encode()) % 360} 55% 38%)"


def letter_of(title: str) -> str:
    """Return the alphabet-bar group of a title: its first letter without accents, else '#'."""
    first = unicodedata.normalize("NFD", title.strip()[:1])[:1].upper()
    return first if "A" <= first <= "Z" else "#"


@cache
def static_url(name: str) -> str:
    """Return the URL of a static file with a short content hash, so a changed file is never served stale.

    The browser would otherwise keep an old style.css or app.js after a deploy; the hash changes the URL.
    """
    digest = hashlib.sha1((Path(__file__).parent / "static" / name).read_bytes()).hexdigest()[:10]
    return f"/static/{name}?v={digest}"


def plural(count: int, noun: str) -> str:
    """Return '1 folder' or '5 folders': the count and the noun, with an s unless the count is 1."""
    return f"{count} {noun}" + ("" if count == 1 else "s")


templates.env.filters["filesize"] = filesize
templates.env.filters["plural"] = plural
templates.env.globals.update(badge_color=badge_color, app_info=app_info, static_url=static_url)

# Categories that have a page: category -> (name on the start page, address).
CATEGORY_PAGES = {"games": ("Games", "/games")}


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the start page: one tile per category that has a page, with how much it holds."""
    counts = {r["category"]: (r["n"], r["t"]) for r in conn.execute(
        "SELECT category, COUNT(*) AS n, COUNT(DISTINCT LOWER(title)) AS t FROM items"
        " WHERE missing_since IS NULL GROUP BY category")}
    categories = [{"name": name, "url": url, "folders": counts.get(key, (0, 0))[0],
                   "titles": counts.get(key, (0, 0))[1]} for key, (name, url) in CATEGORY_PAGES.items()]
    return templates.TemplateResponse(request, "home.html", {"categories": categories})


# Roles shown as tags and filters (the game itself is not a tag): role -> (tag, filter label)
EXTRA_ROLES = {"patch": ("PATCH", "Patches"), "update": ("UPD", "Updates"),
               "dlc": ("DLC", "DLC"), "crack": ("CRACK", "Cracks"), "extra": ("EXTRA", "Extras"),
               "doc": ("DOC", "Documents"), "requirement": ("REQ", "Requirements"),
               "installer": ("ONLINE", "Online installers")}

# A version's date is when it appeared on its disk (creation date, else file date).
# "Added" is when the game itself first appeared: its oldest copy of the game (or, if it has none,
# its oldest version of any kind), else when HOARD first saw it. A later update does not change it.
# "Updated" is when the newest version of any kind appeared.
VERSION_DATE = "COALESCE(v.created_at, v.modified_at)"
ADDED_SQL = (f"COALESCE((SELECT MIN({VERSION_DATE}) FROM versions v WHERE v.item_id = i.id AND v.role = 'main'),"
             f" (SELECT MIN({VERSION_DATE}) FROM versions v WHERE v.item_id = i.id), i.first_seen)")
UPDATED_SQL = (f"COALESCE((SELECT MAX({VERSION_DATE}) FROM versions v WHERE v.item_id = i.id), i.first_seen)")

# Sort orders for the grid: key -> (label, SQL).
SORTS = {
    "title": ("Title", "i.title COLLATE NOCASE"),
    "added": ("Newly added", "added DESC, i.title COLLATE NOCASE"),
    "updated": ("Recently updated", "updated DESC, i.title COLLATE NOCASE"),
}

# The games page shows a poster grid or a list; the choice is kept in a cookie.
VIEWS = ("grid", "list")
VIEW_COOKIE = "hoard_view"
ALPHABET = ["#", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ"]

# Sections with more rows than this start collapsed on the item page.
COLLAPSE_OVER = 6

# A game's origins live in fields.origins; the single subcategory column is the first one.
ORIGIN_SQL = "SELECT value FROM json_each(i.fields, '$.origins')"


@router.get("/games", response_class=HTMLResponse, include_in_schema=False)
def games(request: Request, source: int | None = None, sub: str | None = None,
          has: str | None = None, sort: str = "title", q: str = "", view: str | None = None,
          conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the games grid or list with source tabs, origin and role filters, search and sorting."""
    sort = sort if sort in SORTS else "title"
    # An explicit ?view= is remembered in a cookie; without it the cookie decides.
    chosen = view if view in VIEWS else None
    remembered = request.cookies.get(VIEW_COOKIE)
    view = chosen or (remembered if remembered in VIEWS else "grid")
    base = "i.category = 'games' AND i.missing_since IS NULL"

    tabs = conn.execute(
        f"SELECT s.id, s.label, COUNT(i.id) AS n FROM sources s"
        f" LEFT JOIN items i ON i.source_id = s.id AND {base}"
        " GROUP BY s.id ORDER BY s.label COLLATE NOCASE"
    ).fetchall()
    total = sum(t["n"] for t in tabs)

    where, params = [base], []
    if source is not None:
        where.append("i.source_id = ?")
        params.append(source)
    if q.strip():
        where.append("i.title LIKE ?")
        params.append(f"%{q.strip()}%")

    clause = " AND ".join(where)
    subs = [r[0] for r in conn.execute(
        f"SELECT DISTINCT s FROM (SELECT i.subcategory AS s FROM items i WHERE {clause}"
        f" UNION SELECT je.value FROM items i, json_each(i.fields, '$.origins') je"
        f" WHERE {clause}) WHERE s IS NOT NULL ORDER BY s COLLATE NOCASE", params + params)]
    present = {r[0] for r in conn.execute(
        "SELECT DISTINCT v.role FROM versions v JOIN items i ON i.id = v.item_id"
        f" WHERE {' AND '.join(where)}", params)}
    has_options = [(role, label) for role, (_tag, label) in EXTRA_ROLES.items()
                   if role in present]

    if sub:
        where.append(f"(i.subcategory = ? OR ? IN ({ORIGIN_SQL}))")
        params += [sub, sub]
    if has in EXTRA_ROLES:
        where.append("EXISTS (SELECT 1 FROM versions v WHERE v.item_id = i.id AND v.role = ?)")
        params.append(has)
    else:
        has = None

    rows = conn.execute(
        "SELECT i.id, i.title, i.subcategory, i.fields, s.label AS source_label,"
        " s.badge_text, s.badge_color,"
        " (SELECT COUNT(*) FROM versions v WHERE v.item_id = i.id) AS version_count,"
        " (SELECT GROUP_CONCAT(DISTINCT v.role) FROM versions v WHERE v.item_id = i.id) AS roles,"
        " (SELECT SUM(v.size_bytes) FROM versions v WHERE v.item_id = i.id) AS total_size,"
        f" {ADDED_SQL} AS added, {UPDATED_SQL} AS updated"
        f" FROM items i JOIN sources s ON s.id = i.source_id WHERE {' AND '.join(where)}"
        f" ORDER BY {SORTS[sort][1]}", params).fetchall()
    items = []
    seen_letters: set[str] = set()
    for r in rows:
        roles = set((r["roles"] or "").split(","))
        origins = json.loads(r["fields"]).get("origins") or [r["subcategory"] or r["badge_text"]]
        letter = letter_of(r["title"])
        # The first game of each letter gets the anchor the alphabet bar jumps to.
        anchor = letter not in seen_letters
        seen_letters.add(letter)
        items.append({**dict(r),
                      "badges": [o for o in origins if o],
                      "tags": [tag for role, (tag, _l) in EXTRA_ROLES.items() if role in roles],
                      "no_game": "main" not in roles,
                      "day": (r["added"] or "")[:10],
                      "updated_day": (r["updated"] or "")[:10],
                      "anchor": letter if anchor else None})
    # The bar only makes sense in title order.
    letters = [(c, c in seen_letters) for c in ALPHABET] if sort == "title" and items else []

    def link(**changes: str | int | None) -> str:
        """URL of this page with some filters changed; empty ones are left out."""
        params = {"source": source, "sub": sub, "has": has, "q": q.strip() or None,
                  "sort": None if sort == "title" else sort, **changes}
        query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
        return "/games" + (f"?{query}" if query else "")

    response = templates.TemplateResponse(request, "games.html", {
        "items": items, "tabs": tabs, "total": total, "subs": subs,
        "source": source, "sub": sub, "has": has, "has_options": has_options, "q": q,
        "link": link, "sort": sort, "sorts": {k: v[0] for k, v in SORTS.items()},
        "view": view, "views": VIEWS, "letters": letters,
        "titles": len({it["title"].lower() for it in items}),
    })
    if chosen:
        response.set_cookie(VIEW_COOKIE, chosen, max_age=365 * 24 * 3600, samesite="lax",
                            httponly=True)
    return response


@router.get("/games/{item_id}", response_class=HTMLResponse, include_in_schema=False)
def game(request: Request, item_id: int,
         conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render one game with its versions grouped by role."""
    item = conn.execute(
        "SELECT i.*, s.label AS source_label, s.badge_color FROM items i"
        " JOIN sources s ON s.id = i.source_id WHERE i.id = ? AND i.category = 'games'",
        (item_id,)).fetchone()
    if item is None:
        raise HTTPException(404, "Game not found")

    rows = conn.execute(
        "SELECT * FROM versions WHERE item_id = ? ORDER BY label COLLATE NOCASE",
        (item_id,)).fetchall()
    sections = []
    for role, title in ROLE_SECTIONS:
        group = []
        for r in rows:
            if r["role"] != role:
                continue
            location = json.loads(r["location"]) if r["location"] else {}
            # Only a files version with a server path can be opened or downloaded.
            browsable = r["kind"] == "files" and location.get("type") == "server_path"
            group.append({"id": r["id"], "label": r["label"], "kind": r["kind"],
                          "size": r["size_bytes"], "files": r["file_count"], "rel": "",
                          "date": (r["created_at"] or r["modified_at"] or "")[:10],
                          "path": location.get("path"),
                          "filename": Path(location["path"]).name if location.get("path") else None,
                          "is_dir": browsable and location.get("is_dir", r["file_count"] != 1),
                          "browsable": browsable})
        if group:
            sections.append({
                "title": title, "role": role, "versions": group,
                "zippable": any(v["browsable"] for v in group),
                "size": sum(v["size"] or 0 for v in group),
                # Long sections start collapsed; the game itself is always open.
                "open": role == "main" or len(group) <= COLLAPSE_OVER,
            })

    # Only plain web links: the stored value comes from an agent, so never trust its scheme.
    links = [u for u in json.loads(item["links"]) if u.lower().startswith(("http://", "https://"))]

    added, updated = conn.execute(
        f"SELECT {ADDED_SQL}, {UPDATED_SQL} FROM items i WHERE i.id = ?", (item_id,)).fetchone()

    return templates.TemplateResponse(request, "item.html", {
        "item": item, "fields": json.loads(item["fields"]), "sections": sections,
        "added": (added or "")[:10],
        # Only worth showing when something arrived after the game itself.
        "updated": (updated or "")[:10] if (updated or "")[:10] != (added or "")[:10] else "",
        "links": links, "missing": item["missing_since"],
    })
