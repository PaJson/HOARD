"""Server-rendered pages."""
import json
import sqlite3
import zlib
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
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
    ("extra", "Extras"),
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


templates.env.filters["filesize"] = filesize
templates.env.globals.update(badge_color=badge_color, app_info=app_info)


@router.get("/", include_in_schema=False)
def home() -> RedirectResponse:
    """Redirect the front page to the games list."""
    return RedirectResponse("/games")


# Roles shown as tags and filters (the game itself is not a tag): role -> (tag, filter label)
EXTRA_ROLES = {"patch": ("PATCH", "Patches"), "update": ("UPD", "Updates"),
               "dlc": ("DLC", "DLC"), "extra": ("EXTRA", "Extras")}

# Sort orders for the grid: key -> (label, SQL). "Added" is when the newest version appeared
# on its disk (creation date, else file date), or when HOARD first saw the game.
ADDED_SQL = ("COALESCE((SELECT MAX(COALESCE(v.created_at, v.modified_at)) FROM versions v"
             " WHERE v.item_id = i.id), i.first_seen)")
SORTS = {
    "title": ("Title", "i.title COLLATE NOCASE"),
    "added": ("Newly added", "added DESC, i.title COLLATE NOCASE"),
}

# Sections with more rows than this start collapsed on the item page.
COLLAPSE_OVER = 6

# A game's origins live in fields.origins; the single subcategory column is the first one.
ORIGIN_SQL = "SELECT value FROM json_each(i.fields, '$.origins')"


@router.get("/games", response_class=HTMLResponse, include_in_schema=False)
def games(request: Request, source: int | None = None, sub: str | None = None,
          has: str | None = None, sort: str = "title", q: str = "",
          conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the games grid with source tabs, origin and role filters, search and sorting."""
    sort = sort if sort in SORTS else "title"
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
        f" {ADDED_SQL} AS added"
        f" FROM items i JOIN sources s ON s.id = i.source_id WHERE {' AND '.join(where)}"
        f" ORDER BY {SORTS[sort][1]}", params).fetchall()
    items = []
    for r in rows:
        roles = set((r["roles"] or "").split(","))
        origins = json.loads(r["fields"]).get("origins") or [r["subcategory"] or r["badge_text"]]
        items.append({**dict(r),
                      "badges": [o for o in origins if o],
                      "tags": [tag for role, (tag, _l) in EXTRA_ROLES.items() if role in roles],
                      "no_game": "main" not in roles})

    def link(**changes: str | int | None) -> str:
        """URL of this page with some filters changed; empty ones are left out."""
        params = {"source": source, "sub": sub, "has": has, "q": q.strip() or None,
                  "sort": None if sort == "title" else sort, **changes}
        query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
        return "/games" + (f"?{query}" if query else "")

    return templates.TemplateResponse(request, "games.html", {
        "items": items, "tabs": tabs, "total": total, "subs": subs,
        "source": source, "sub": sub, "has": has, "has_options": has_options, "q": q,
        "link": link, "sort": sort, "sorts": {k: v[0] for k, v in SORTS.items()},
    })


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

    added = conn.execute(f"SELECT {ADDED_SQL} FROM items i WHERE i.id = ?", (item_id,)).fetchone()[0]

    return templates.TemplateResponse(request, "item.html", {
        "item": item, "fields": json.loads(item["fields"]), "sections": sections,
        "added": (added or "")[:10],
        "links": links, "missing": item["missing_since"],
    })
