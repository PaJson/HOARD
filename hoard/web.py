"""Server-rendered pages: the start page, and a list and a detail page per category (games, movies, TV shows)."""
import hashlib
import json
import re
import sqlite3
import unicodedata
import zlib
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from modules import app_info
from modules.titles import group_key

from . import admin_auth, db, enrich, events, libraries, matching, media_lookup
from .categories import CATEGORIES, ID_NAMES, ID_PAGES, Category, ordered
from .deps import get_conn
from .grouping import GameKey, copy_ids, copy_key, title_keys
from .tmdb import ATTRIBUTION as TMDB_NOTICE

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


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


# The letter bar: '#' for titles that start with anything else and A to Z are always there (dimmed when no title
# starts with them); the Swedish letters Å, Ä and Ö follow Z only when some title starts with them.
BASE_LETTERS = ["#", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
ALPHABET = [*BASE_LETTERS, *"ÅÄÖ"]

# Letters of their own that do not come apart into a base letter and an accent, or that must not: Danish and
# Norwegian Æ and Ø go with Ä and Ö, as Swedish sorting has it.
OWN_LETTERS = {"Å": "Å", "Ä": "Ä", "Ö": "Ö", "Æ": "Ä", "Ø": "Ö"}


def letter_of(title: str) -> str:
    """Return the alphabet-bar group of a title: Å, Ä or Ö, else its first letter without accents (Ü is U), else '#'."""
    first = title.strip()[:1].upper()
    if first in OWN_LETTERS:
        return OWN_LETTERS[first]
    first = unicodedata.normalize("NFD", first)[:1]
    return first if "A" <= first <= "Z" else "#"


def title_order(title: str) -> tuple[int, str]:
    """Return a title's sort key: its letter-bar group first, then the title without case or accents.

    Sorting by the group keeps the list in the bar's order (Å, Ä and Ö after Z, '#' first), so every title sits
    under the letter the bar shows for it.
    """
    plain = "".join(c for c in unicodedata.normalize("NFKD", title) if not unicodedata.combining(c)).casefold()
    return ALPHABET.index(letter_of(title)), plain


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


def is_admin(request: Request) -> bool:
    """Tell whether this request is the admin's (signed in with HOARD_ADMIN_PASSWORD)."""
    return admin_auth.is_admin(request)


def is_member(request: Request) -> bool:
    """Tell whether this request is signed in (admin or user password)."""
    return admin_auth.is_member(request)


def review_count(request: Request) -> int:
    """Return how many lookups wait for a person (shown next to Review in the top bar)."""
    with closing(db.connect(request.app.state.db_path)) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM works WHERE {enrich.WAITING}").fetchone()[0]


def shown_categories(conn: sqlite3.Connection) -> list[Category]:
    """Return the categories with pages that hold something, in the admin's order; Games always, it came first."""
    present = {r[0] for r in conn.execute("SELECT DISTINCT category FROM items WHERE missing_since IS NULL")}
    return [c for c in ordered(conn) if c.key == "games" or c.key in present]


def nav_categories(request: Request) -> list[Category]:
    """Return the categories for the top bar."""
    with closing(db.connect(request.app.state.db_path)) as conn:
        return shown_categories(conn)


templates.env.filters["filesize"] = filesize
templates.env.filters["plural"] = plural
templates.env.globals.update(badge_color=badge_color, app_info=app_info, static_url=static_url,
                             review_count=review_count, nav_categories=nav_categories, tmdb_notice=TMDB_NOTICE,
                             is_admin=is_admin, is_member=is_member)


# How many hits per category the start page's search shows; a link opens that category's list with the rest.
SEARCH_SHOWN = 12


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request, q: str = "", conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the start page: one tile per category that has a page, with how much it holds, and a search of them all.

    With ?q= the tiles give way to the hits of every category. Someone who is not signed in gets the top bar with the
    sign-in link and nothing else.
    """
    if not admin_auth.is_member(request):
        return templates.TemplateResponse(request, "home.html", {"categories": [], "q": "", "results": None})
    if q.strip():
        return templates.TemplateResponse(request, "home.html", search_all(conn, q))
    # Copies per title: folders that hold the game itself (not only its extras), in any library or on any disk.
    copies: dict[str, dict[GameKey, int]] = {}
    keys = {c: title_keys(conn, c) for c in CATEGORIES}
    for r in conn.execute("SELECT category, title, external_ids, EXISTS (SELECT 1 FROM releases r"
                          " WHERE r.item_id = i.id AND r.role = 'main') AS has_game"
                          " FROM items i WHERE missing_since IS NULL"):
        per_title = copies.setdefault(r["category"], {})
        key = copy_key(keys.get(r["category"], {}), r["category"], r["title"], r["external_ids"])
        per_title[key] = per_title.get(key, 0) + r["has_game"]
    categories = [{"cat": c, "entries": len(copies.get(c.key, {})),
                   "copies": sum(1 for n in copies.get(c.key, {}).values() if n > 1)}
                  for c in shown_categories(conn)]
    return templates.TemplateResponse(request, "home.html", {"categories": categories, "q": "", "results": None})


def search_all(conn: sqlite3.Connection, q: str) -> dict[str, Any]:
    """Search every category's list as its own search field would (folder names and catalog titles), for the start page.

    Each category with hits gives its first SEARCH_SHOWN entries in title order, its count, and the address of its
    list with the same search; an entry's link carries the search too, so Previous / Next walk the hits.
    """
    results = []
    for cat in shown_categories(conn):
        found = listing(conn, cat, ListQuery(q=q, order=""))
        if found["entries"]:
            query = list_query(found)
            results.append({"cat": cat, "entries": found["entries"][:SEARCH_SHOWN], "n": len(found["entries"]),
                            "query": query, "more": cat.url + query})
    return {"categories": [], "q": q, "results": results,
            # The catalogs whose covers and titles the hits show are credited under them (IGDB, then TMDB).
            "credits": list(dict.fromkeys(r["cat"].lookup for r in results if r["cat"].lookup in ("igdb", "tmdb")))}


# The "Has" filter's own choices, worked out on the merged entries: titles whose game itself is in more than one
# folder (several libraries, or two disks of one library: possible duplicates), and titles with folders in more
# than one place whatever they hold (an @Xtra next to the GOG copy counts too). The game page shows them all.
COPIES = "copies"
PLACES = "places"
PLACE_FILTERS = {COPIES: ("Several copies", "game_copies"), PLACES: ("Several places", "folders")}

# Roles shown as poster labels and Has filters (the game itself is not one): role -> (label, filter label)
EXTRA_ROLES = {"dlc": ("DLC", "DLC"), "update": ("UPD", "Updates"), "extra": ("EXTRA", "Extras")}

# A release's date is when it appeared on its disk (creation date, else file date).
# "Added" is when the game itself first appeared: its oldest copy of the game (or, if it has none,
# its oldest release of any kind), else when HOARD first saw it. A later update does not change it.
# "Updated" is when the newest release of any kind appeared.
RELEASE_DATE = "COALESCE(r.created_at, r.modified_at)"
ADDED_SQL = (f"COALESCE((SELECT MIN({RELEASE_DATE}) FROM releases r WHERE r.item_id = i.id AND r.role = 'main'),"
             f" (SELECT MIN({RELEASE_DATE}) FROM releases r WHERE r.item_id = i.id), i.first_seen)")
UPDATED_SQL = (f"COALESCE((SELECT MAX({RELEASE_DATE}) FROM releases r WHERE r.item_id = i.id), i.first_seen)")
# An item's origins: those of the game itself, else of anything it holds (a Scene folder with only an update).
# json_group_array keeps NULLs; origins() drops them.
ORIGINS_SQL = ("(SELECT json_group_array(DISTINCT r.origin) FROM releases r WHERE r.item_id = i.id"
               " AND r.role = 'main') AS main_origins,"
               " (SELECT json_group_array(DISTINCT r.origin) FROM releases r WHERE r.item_id = i.id) AS any_origins")

# Sort orders for the games list: key -> label. The sorting itself is done in games(), on the merged entries.
# "count" is what the category counts per entry (Category.count_noun): releases, versions or episodes.
SORTS = {"title": "Title", "origin": "Origin", "count": "Releases", "size": "Size",
         "added": "Newly added", "updated": "Recently updated", "year": "Release year"}
# The order a column starts in when it is chosen: text from A to Z, numbers and dates biggest first.
DEFAULT_ORDER = {"title": "asc", "origin": "asc", "count": "desc", "size": "desc", "added": "desc",
                 "updated": "desc", "year": "desc"}
SORT_KEYS = {
    "title": lambda e: title_order(e["title"]),
    "origin": lambda e: e["badges"][0].casefold() if e["badges"] else "",
    "count": lambda e: e["count"],
    "size": lambda e: e["total_size"] or 0,
    "added": lambda e: e["added"],
    "updated": lambda e: e["updated"],
    "year": lambda e: e["year"] or 0,
}

# The games page shows a poster grid or a list; the choice is kept in a cookie.
VIEWS = ("grid", "list")
VIEW_COOKIE = "hoard_layout"
# "on" in this cookie shows the origin badges on the posters (off without it, the default); the page script writes
# "on" or "off" when the switch is pressed.
BADGES_COOKIE = "hoard_badges"




def origins(row: sqlite3.Row) -> list[str]:
    """Return an item's origins from a row with ORIGINS_SQL's columns, by name."""
    found = [o for o in json.loads(row["main_origins"] or "[]") if o] or [
        o for o in json.loads(row["any_origins"] or "[]") if o]
    return sorted(found, key=str.casefold)


def entry_of(copies: list[sqlite3.Row], count_noun: str = "release") -> dict[str, Any]:
    """Merge the copies of one game (rows of the games query) into one entry of the list.

    Origins and tags are the union over the copies, sizes and download counts add up, and the dates are the
    earliest Added and the latest Updated. The entry links to its first copy; that page shows them all.
    """
    roles: set[str] = set()
    badges: list[str] = []
    for r in copies:
        roles |= set((r["roles"] or "").split(","))
        for origin in origins(r) or [r["badge_text"]]:
            if origin and origin not in badges:
                badges.append(origin)
    sizes = [r["total_size"] for r in copies if r["total_size"] is not None]
    added = min((r["added"] for r in copies if r["added"]), default="")
    updated = max((r["updated"] for r in copies if r["updated"]), default="")
    fields = [json.loads(r["fields"]) for r in copies]
    years = [f.get("year") for f in fields]
    # A show's seasons and episodes as its scan counted them; copies in several libraries: the most.
    seasons = max((f["seasons"] for f in fields if isinstance(f.get("seasons"), int)), default=None)
    episodes = max((f["episodes"] for f in fields if isinstance(f.get("episodes"), int)), default=0)
    # A movie's editions over all its folders (a plain one in one library, an Extended in another: two).
    editions = {str(e).casefold() for f in fields for e in f.get("editions", [])}
    return {"id": copies[0]["id"], "ids": [r["id"] for r in copies], "title": copies[0]["title"], "badges": badges,
            "year": next((y for y in years if isinstance(y, int)), None), "seasons": seasons,
            "editions": len(editions),
            "tags": [tag for role, (tag, _l) in EXTRA_ROLES.items() if role in roles],
            "no_game": "main" not in roles, "folders": len(copies),
            # A copy is a folder that holds the game itself, not only its extras, updates or DLC.
            "game_copies": sum(1 for r in copies if "main" in (r["roles"] or "").split(",")),
            # What the category counts (Category.count_noun): releases, versions (a movie's folders) or episodes.
            "count": (episodes if count_noun == "episode" else sum(r["main_count"] for r in copies)
                      if count_noun == "version" else sum(r["release_count"] for r in copies)),
            "total_size": sum(sizes) if sizes else None,
            "added": added, "updated": updated, "day": added[:10], "updated_day": updated[:10]}


def matched_works(conn: sqlite3.Connection, cat: Category, keys: dict[str, GameKey]) -> dict[GameKey, sqlite3.Row]:
    """Return what the catalog lookup knows of each entry (by its copy key): only matched works."""
    works: dict[GameKey, sqlite3.Row] = {}
    for r in conn.execute("SELECT group_key, title, original_title, cover, release_year, genres, alone FROM works"
                          " WHERE category = ? AND status = 'matched'", (cat.key,)):
        if cat.key == "games":
            works.setdefault(keys.get(r["group_key"], ("title", r["group_key"])), r)
        else:
            # A movie's or show's work is named by its id: "tmdb:65" is the copy key ("tmdb", "65"); one found by
            # name ("title:alien (1979)") belongs to the TMDB entry it was matched to.
            system, _, value = r["group_key"].partition(":")
            works.setdefault(keys.get(value, (system, value)) if system == "title" else (system, value), r)
    return works


def title_of(cat: Category, copies: list[tuple[str, str, str]], work: sqlite3.Row | None,
             libs: dict[str, libraries.Library], view: str | None) -> libraries.Title:
    """Return the title of an entry from its copies ((library, folder name, added) each) and its matched work.

    The copy with the oldest game comes first: its library is asked first (libraries.choose). A split-off game keeps
    its folder's name: the catalog's title is the one it was split from.
    """
    ordered = sorted(copies, key=lambda c: c[2] or "￿")
    named = work and cat.lookup and work["title"] and not (cat.lookup == "igdb" and work["alone"])
    found = {cat.lookup: (work["title"], work["original_title"])} if work and named else {}
    return libraries.choose([libraries.Copy(lib, folder) for lib, folder, _a in ordered], found, libs, view)


def natural_key(text: str) -> list[str | int]:
    """Return a sort key that puts numbers in numeric order and ignores case: 'v1.1.93' sorts before 'v1.1.110'."""
    # re.split with a group alternates text and digits, so the odd places are always numbers and types never clash.
    return [int(part) if n % 2 else part for n, part in enumerate(re.split(r"(\d+)", text.casefold()))]


def shown_title(conn: sqlite3.Connection, item_id: int) -> str:
    """Return the title the pages show for an item in the All view (the catalog's name where a library asks for it).

    Used by the download log, so a download can be found by the name a person knows; the folder's name otherwise.
    """
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    cat = CATEGORIES.get(item["category"]) if item else None
    if item is None or cat is None:
        return item["title"] if item else "?"
    ids = copy_ids(conn, item_id)
    marks = ",".join("?" * len(ids))
    copies = conn.execute(f"SELECT i.id, i.title, s.label AS library, {ADDED_SQL} AS added FROM items i"
                          f" JOIN sources s ON s.id = i.source_id WHERE i.id IN ({marks}) ORDER BY i.id",
                          ids).fetchall()
    keys = title_keys(conn, cat.key)
    work = matched_works(conn, cat, keys).get(copy_key(keys, cat.key, item["title"], item["external_ids"]))
    return title_of(cat, [(c["library"], c["title"], c["added"] or "") for c in copies], work,
                    libraries.load(conn), None).text


class ListQuery:
    """The filters, search, sort order and layout of a list page, read from the address."""

    def __init__(self, library: str | None = None, origin: str | None = None, has: str | None = None,
                 genre: str | None = None, sort: str = "title", order: str = Query("", alias="dir"), q: str = "",
                 view: str | None = None) -> None:
        """Keep the query parameters as they came; browse() checks them."""
        self.library, self.origin, self.has, self.genre = library or None, origin, has, genre
        self.sort, self.order, self.q, self.view = sort, order, q, view


@router.get("/games", response_class=HTMLResponse, include_in_schema=False)
def games(request: Request, f: ListQuery = Depends(), conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the games list."""
    return browse(request, CATEGORIES["games"], f, conn)


@router.get("/movies", response_class=HTMLResponse, include_in_schema=False)
def movies(request: Request, f: ListQuery = Depends(), conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the movies list."""
    return browse(request, CATEGORIES["movies"], f, conn)


@router.get("/tv-shows", response_class=HTMLResponse, include_in_schema=False)
def shows(request: Request, f: ListQuery = Depends(), conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the TV shows list."""
    return browse(request, CATEGORIES["tv"], f, conn)


def matches(words: list[str], name: str) -> bool:
    """Say whether a name holds every searched word (casefolded), in any order, also as part of a longer word.

    "ga se ir ym" finds "SEGA - SAT - Ymir". All words must be in the same name, not spread over an entry's names.
    """
    folded = name.casefold()
    return all(w in folded for w in words)


def listing(conn: sqlite3.Connection, cat: Category, f: ListQuery) -> dict[str, Any]:
    """Build a list page's entries in their order, with what its tabs and toolbar offer.

    Copies of one entry (the same name or id in several libraries) are merged into it. A library is the sources
    with its name (a folder library spread over two disks is two sources, scanned on their own): one tab. The game
    page uses the same entries to link to the previous and next one.
    """
    library, origin, has, genre, q = f.library, f.origin, f.has, f.genre, f.q
    sort = f.sort if f.sort in SORTS else "title"
    order = f.order if f.order in ("asc", "desc") else DEFAULT_ORDER[sort]
    # The key is one of CATEGORIES' own constants, never text from the request.
    base = f"i.category = '{cat.key}' AND i.missing_since IS NULL"

    # Every current game folder, with what the list shows; folders with the same name are merged below.
    rows = conn.execute(
        "SELECT i.id, i.title, s.label AS library, i.fields, i.external_ids, i.category, s.badge_text,"
        " (SELECT COUNT(*) FROM releases r WHERE r.item_id = i.id) AS release_count,"
        " (SELECT COUNT(*) FROM releases r WHERE r.item_id = i.id AND r.role = 'main') AS main_count,"
        " (SELECT GROUP_CONCAT(DISTINCT r.role) FROM releases r WHERE r.item_id = i.id) AS roles,"
        " (SELECT SUM(r.size_bytes) FROM releases r WHERE r.item_id = i.id) AS total_size,"
        f" {ORIGINS_SQL}, {ADDED_SQL} AS added, {UPDATED_SQL} AS updated"
        f" FROM items i JOIN sources s ON s.id = i.source_id WHERE {base} ORDER BY i.id").fetchall()
    copies: dict[GameKey, list[sqlite3.Row]] = {}
    in_library: dict[str, set[GameKey]] = {}
    keys = title_keys(conn, cat.key)
    for r in rows:
        key = copy_key(keys, cat.key, r["title"], r["external_ids"])
        copies.setdefault(key, []).append(r)
        in_library.setdefault(r["library"], set()).add(key)
    # A tab per library that has something in this category (or is the one chosen).
    names = libraries.order(conn, set(in_library) | ({library} if library else set()))
    tabs = [{"label": name, "n": len(in_library.get(name, ()))} for name in names]
    total = len(copies)
    works = matched_works(conn, cat, keys)
    libs = libraries.load(conn)
    titles = {key: title_of(cat, [(r["library"], r["title"], r["added"]) for r in group], works.get(key), libs,
                            library) for key, group in copies.items()}

    where, params = [base], []
    if library is not None:
        where.append("i.source_id IN (SELECT id FROM sources WHERE label = ?)")
        params.append(library)
    if q.strip():
        # The folders' names and the catalog's titles all count, so "Witcher 3: Wild Hunt" finds "Witcher 3- Wild Hunt".
        words = q.casefold().split()
        hits = []
        for key, group in copies.items():
            work = works.get(key)
            names = [r["title"] for r in group] + ([work["title"] or "", work["original_title"] or ""] if work else [])
            if any(matches(words, n) for n in names):
                hits += [r["id"] for r in group]
        where.append("i.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(hits))

    clause = " AND ".join(where)
    origin_options = [r[0] for r in conn.execute(
        f"SELECT DISTINCT r.origin FROM releases r JOIN items i ON i.id = r.item_id WHERE {clause}"
        " AND r.origin IS NOT NULL ORDER BY r.origin COLLATE NOCASE", params)]
    present = {r[0] for r in conn.execute(
        "SELECT DISTINCT r.role FROM releases r JOIN items i ON i.id = r.item_id"
        f" WHERE {' AND '.join(where)}", params)}
    # The chosen one stays listed even when a search leaves none of it, so the next change does not drop it.
    has_options = [(role, label) for role, (_tag, label) in EXTRA_ROLES.items()
                   if role in present or role == has]

    if origin:
        where.append("EXISTS (SELECT 1 FROM releases r WHERE r.item_id = i.id AND r.origin = ?)")
        params.append(origin)
    if has in EXTRA_ROLES:
        where.append("EXISTS (SELECT 1 FROM releases r WHERE r.item_id = i.id AND r.role = ?)")
        params.append(has)
    elif has not in PLACE_FILTERS:
        has = None

    # A game is listed when any of its folders passes the filters; the entry then describes all of them.
    matched = {r[0] for r in conn.execute(f"SELECT i.id FROM items i WHERE {' AND '.join(where)}", params)}
    entries = []
    for key, group in copies.items():
        if any(r["id"] in matched for r in group):
            entries.append(entry_of(group, cat.count_noun))
            entries[-1].update(key=key, title=titles[key].text, also=titles[key].also)
    # Offered when some title here qualifies (or it is the one chosen); listed before the roles.
    for value, (label, field) in reversed(PLACE_FILTERS.items()):
        if has == value or any(e[field] > 1 for e in entries):
            has_options.insert(0, (value, label))
    if has in PLACE_FILTERS:
        field = PLACE_FILTERS[has][1]
        entries = [e for e in entries if e[field] > 1]
    # What the catalog lookup knows: cover, release year and genres (only for matched works).
    for entry in entries:
        w = works.get(entry["key"])
        # Without a catalog match the year the agent read from the folder name is used (movies, shows).
        entry["cover"], entry["year"] = (w["cover"], w["release_year"]) if w else (None, entry["year"])
        entry["genres"] = json.loads(w["genres"]) if w else []
    genres = sorted({g for e in entries for g in e["genres"]}, key=str.casefold)
    if genre:
        entries = [e for e in entries if genre in e["genres"]]
    # Sort by title first, then by the chosen column: the stable sort keeps the title order among equal values.
    entries.sort(key=SORT_KEYS["title"])
    entries.sort(key=SORT_KEYS[sort], reverse=order == "desc")
    if sort == "year":
        # Unknown years last, also when the newest come first.
        entries.sort(key=lambda e: e["year"] is None)

    return {"entries": entries, "tabs": tabs, "total": total, "origins": origin_options, "library": library,
            "origin": origin, "has": has, "has_options": has_options, "q": q, "genre": genre, "genres": genres,
            "sort": sort, "order": order}


def list_query(found: dict[str, Any]) -> str:
    """Return the address query that gives a list its filters and order back ("" for the plain list)."""
    sort, order = found["sort"], found["order"]
    params = {"library": found["library"], "origin": found["origin"], "has": found["has"], "genre": found["genre"],
              "q": found["q"].strip() or None, "sort": None if sort == "title" else sort,
              "dir": None if order == DEFAULT_ORDER[sort] else order}
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return f"?{query}" if query else ""


def browse(request: Request, cat: Category, f: ListQuery, conn: sqlite3.Connection) -> HTMLResponse:
    """Render a category's grid or list: one entry per game or movie, with library tabs, filters, search and sorting."""
    found = listing(conn, cat, f)
    entries, sort, order = found["entries"], found["sort"], found["order"]
    library, origin, has, genre, q = found["library"], found["origin"], found["has"], found["genre"], found["q"]
    # An explicit ?view= is remembered in a cookie; without it the cookie decides.
    chosen = f.view if f.view in VIEWS else None
    remembered = request.cookies.get(VIEW_COOKIE)
    view = chosen or (remembered if remembered in VIEWS else "grid")

    seen_letters: set[str] = set()
    for entry in entries:
        letter = letter_of(entry["title"])
        # The first game of each letter gets the anchor the alphabet bar jumps to.
        entry["anchor"] = letter if letter not in seen_letters else None
        seen_letters.add(letter)
    # The bar only makes sense in title order, from A to Z.
    letters = ([(c, c in seen_letters) for c in ALPHABET if c in BASE_LETTERS or c in seen_letters]
               if sort == "title" and order == "asc" and entries else [])

    def link(**changes: str | int | None) -> str:
        """URL of this page with some filters changed; empty ones are left out."""
        params = {"library": library, "origin": origin, "has": has, "genre": genre, "q": q.strip() or None,
                  "sort": None if sort == "title" else sort,
                  "dir": None if order == DEFAULT_ORDER[sort] else order, **changes}
        query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
        return cat.url + (f"?{query}" if query else "")

    def sort_link(key: str) -> dict[str, str | bool]:
        """Describe a column header: its link sorts by that column, or reverses the order if it is the active one."""
        active = key == sort
        flipped = "asc" if order == "desc" else "desc"
        return {"href": link(sort=key, dir=flipped if active else None), "active": active,
                "arrow": "\u25b2" if order == "asc" else "\u25bc"}

    response = templates.TemplateResponse(request, "games.html", {
        "cat": cat, "items": entries, "tabs": found["tabs"], "total": found["total"], "origins": found["origins"],
        "library": library, "origin": origin, "has": has, "has_options": found["has_options"], "q": q,
        "genre": genre, "genres": found["genres"], "list_query": list_query(found),
        "link": link, "sort": sort, "sorts": SORTS, "order": order, "sort_link": sort_link,
        "reversed": order != DEFAULT_ORDER[sort], "count_label": f"{cat.count_noun.capitalize()}s",
        "view": view, "views": VIEWS, "letters": letters, "badges": request.cookies.get(BADGES_COOKIE) == "on",
        "n_games": len(entries), "n_copies": sum(1 for e in entries if e["game_copies"] > 1),
    })
    if chosen:
        # Not HttpOnly on purpose: the page script writes the same cookie when it switches the layout.
        response.set_cookie(VIEW_COOKIE, chosen, max_age=365 * 24 * 3600, samesite="lax")
    return response


@router.get("/games/{item_id}", response_class=HTMLResponse, include_in_schema=False)
def game(request: Request, item_id: int, f: ListQuery = Depends(),
         conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render one game; the list's filters and order in the address give its previous and next game."""
    return item_page(request, CATEGORIES["games"], item_id, conn, f)


@router.get("/movies/{item_id}", response_class=HTMLResponse, include_in_schema=False)
def movie(request: Request, item_id: int, f: ListQuery = Depends(),
          conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render one movie, with its previous and next movie in the list it came from."""
    return item_page(request, CATEGORIES["movies"], item_id, conn, f)


@router.get("/tv-shows/{item_id}", response_class=HTMLResponse, include_in_schema=False)
def show(request: Request, item_id: int, f: ListQuery = Depends(),
         conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render one TV show, with its previous and next show in the list it came from."""
    return item_page(request, CATEGORIES["tv"], item_id, conn, f)


def company_names(names: list[str], shown: int = 3) -> str:
    """Join company names, the first few only: 'A, B, C and 2 more'."""
    if len(names) <= shown:
        return ", ".join(names)
    return f"{', '.join(names[:shown])} and {len(names) - shown} more"


def catalog_line(cat: Category, title: str, work: sqlite3.Row | None, links: dict[str, str],
                 admin: bool = False, heading: libraries.Title | None = None) -> list[dict[str, Any]]:
    """Return the parts of the catalog row under the heading: year, genres, the catalog's links and its state.

    `title` is the folder's name. Whichever of it and the catalog's title the heading does not show is named here,
    unless it is the heading in other words (the year in brackets, case and punctuation do not count). A part with
    `url` is a link, `here` marks a link inside HOARD, `fact` one of the facts about the work (the page's first row).
    """
    system = cat.lookup.upper()
    # Searched by name (every game; a movie or show without an id): a match may be wrong, so the admin can change it.
    by_name = work is not None and (cat.lookup == "igdb" or str(work["group_key"]).startswith("title:"))
    parts: list[dict[str, Any]] = []
    if work and work["status"] == "matched":
        if work["release_year"]:
            parts.append({"text": str(work["release_year"]), "fact": True})
        if genres := json.loads(work["genres"] or "[]"):
            parts.append({"text": ", ".join(genres), "fact": True})
        developers = json.loads(work["developers"] or "[]")
        publishers = json.loads(work["publishers"] or "[]")
        if developers:
            parts.append({"text": f"{cat.maker_label}: {company_names(developers)}", "fact": True})
        # The publisher is named when it is someone else (a studio that publishes its own game says it once).
        if others := [p for p in publishers if p not in developers]:
            parts.append({"text": f"{cat.publisher_label}: {company_names(others)}", "fact": True})
        if heading and heading.catalog:
            # The heading is the catalog's: the folder's own name is the one to mention.
            if matching.normalize(matching.search_term(title)) != matching.normalize(heading.text):
                parts.append({"text": f"Folder: “{title}”"})
        elif matching.normalize(matching.search_term(title)) != matching.normalize(work["title"]):
            parts.append({"text": f"{system}: “{work['title']}”"})
        if work["url"]:
            parts.append({"text": system, "url": work["url"]})
    elif work and not by_name and work["status"] == "not_found" and admin:
        parts.append({"text": f"{system}: not found under this id"})
    elif work and by_name and admin:
        parts.append({"text": {"review": f"{system}: not sure which {cat.noun} this is",
                               "not_found": f"{system}: not in the catalog" if work["confirmed"]
                               else f"{system}: not found", }.get(work["status"], f"{system}: not looked up yet")})
    # The ids' own pages; the lookup's link above already covers its catalog.
    parts += [{"text": name, "url": url} for name, url in sorted(links.items())
              if not (name == system and any(p.get("url") for p in parts))]
    # How sure the match is and the way to change it are for the admin, who can act on them.
    if work and by_name and admin:
        if work["status"] == "matched" and not work["confirmed"]:
            parts.append({"text": "matched by name"})
        parts.append({"text": "Change" if work["status"] == "matched" else "Choose", "url": f"/review/{work['id']}",
                      "here": True})
    return parts


def joined_folders(conn: sqlite3.Connection, copies: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Return the folder names a game page is made of, each with its libraries, work and first item.

    Only for the admin's list under the heading, so a wrong join can be changed or split from either side: empty
    for one folder name, unless that one was split off and can join again.
    """
    found: dict[str, dict[str, Any]] = {}
    for c in copies:
        entry = found.get(group_key(c["title"]))
        if entry is None:
            work = enrich.work_for(conn, "games", c["title"])
            if work is None:
                continue
            entry = found[group_key(c["title"])] = {"title": c["title"], "libraries": [], "work_id": work["id"],
                                                    "item_id": c["id"], "alone": bool(work["alone"])}
        if c["source_label"] not in entry["libraries"]:
            entry["libraries"].append(c["source_label"])
    folders = sorted(found.values(), key=lambda e: e["title"].casefold())
    return folders if len(folders) > 1 or any(e["alone"] for e in folders) else []


def neighbours(conn: sqlite3.Connection, cat: Category, item_id: int, f: ListQuery) -> dict[str, Any]:
    """Return the list an item page came from: its address, and the entries before and after this item.

    The list is built again from the filters and order in the page's address, so the links follow what the list
    showed. An item the list does not hold (a filter that leaves it out) has no neighbours.
    """
    found = listing(conn, cat, f)
    query = list_query(found)
    entries = found["entries"]
    at = next((n for n, e in enumerate(entries) if item_id in e["ids"]), None)

    def link(n: int) -> dict[str, str] | None:
        """Describe the entry at position n as a link, or None past either end."""
        if at is None or not 0 <= n < len(entries):
            return None
        return {"href": f"{cat.url}/{entries[n]['id']}{query}", "title": entries[n]["title"]}

    return {"back": cat.url + query, "prev": link((at or 0) - 1), "next": link((at or 0) + 1),
            "position": (at + 1, len(entries)) if at is not None else None}


def item_page(request: Request, cat: Category, item_id: int, conn: sqlite3.Connection,
              f: ListQuery) -> HTMLResponse:
    """Render one game, movie or show: every copy of it, with the releases of each role in one section.

    Where a section has releases from more than one origin (or @ folder) they are listed under a sub-heading for
    each; extras are sorted by their tag, which each row shows.
    """
    admin = is_admin(request)
    item = conn.execute(
        "SELECT i.*, s.label AS source_label, s.badge_color FROM items i"
        " JOIN sources s ON s.id = i.source_id WHERE i.id = ? AND i.category = ?",
        (item_id, cat.key)).fetchone()
    if item is None:
        raise HTTPException(404, f"{cat.noun.capitalize()} not found")

    ids = copy_ids(conn, item_id)
    marks = ",".join("?" * len(ids))
    copies = conn.execute(
        f"SELECT i.*, s.label AS source_label, {ORIGINS_SQL} FROM items i JOIN sources s ON s.id = i.source_id"
        f" WHERE i.id IN ({marks}) ORDER BY i.id", ids).fetchall()
    rows = conn.execute(f"SELECT * FROM releases WHERE item_id IN ({marks})", ids).fetchall()
    sections = []
    for role, title in cat.sections:
        group = []
        for r in rows:
            if r["role"] != role:
                continue
            location = json.loads(r["location"]) if r["location"] else {}
            # Only a files release with a server path can be opened or downloaded.
            browsable = r["delivery"] == "files" and location.get("type") == "server_path"
            heading = r["origin"] or r["folder"] or ""
            if not r["origin"] and r["folder"] and r["decided_by"] == "rule":
                # @DLC in the DLC section (no origin from the library) would only repeat the section's name: a rule
                # put the release here because of that folder.
                heading = ""
            group.append({"id": r["id"], "label": r["label"], "delivery": r["delivery"],
                          "tag": events.kind_name(r["role"], r["tag"]) if r["tag"] else "",
                          "heading": heading, "size": r["size_bytes"], "files": r["file_count"], "rel": "",
                          "date": (r["created_at"] or r["modified_at"] or "")[:10],
                          # Where the files are on the server tells a visitor nothing; the admin needs it, and
                          # which rule decided the section.
                          "path": location.get("path") if admin else None,
                          "rule": (r["rule"] or f"said by the {r['decided_by']}") if admin else None,
                          "is_dir": browsable and location.get("is_dir", r["file_count"] != 1),
                          "browsable": browsable})
        if group:
            group.sort(key=lambda v: (v["heading"].casefold(), v["tag"].casefold(), natural_key(v["label"])))
            names = sorted({v["heading"] for v in group}, key=str.casefold)
            sections.append({
                "title": title, "role": role, "releases": group,
                # Sub-headings only where there is more than one origin to tell apart.
                "headings": [{"name": n, "releases": [v for v in group if v["heading"] == n],
                              "size": sum(v["size"] or 0 for v in group if v["heading"] == n)}
                             for n in names] if len(names) > 1 else [],
                "zippable": any(v["browsable"] for v in group),
                "size": sum(v["size"] or 0 for v in group),
                # Every section starts collapsed, so a page shows what an item holds at a glance.
                "open": False,
            })

    found: list[str] = []
    links: list[str] = []
    # The outside catalogs' pages, from the ids the agents sent (a movie's {tmdb-65}).
    catalog_links: dict[str, str] = {}
    fields: dict[str, Any] = {}
    for c in copies:
        for system, value in json.loads(c["external_ids"]).items():
            page = ID_PAGES.get((cat.key, system))
            name = ID_NAMES.get(system) or str(system)
            if page and name not in catalog_links:
                catalog_links[name] = page.format(quote(str(value), safe=""))
        fields = {**json.loads(c["fields"]), **fields}
        for origin in origins(c):
            if origin not in found:
                found.append(origin)
        # Only plain web links: the stored value comes from an agent, so never trust its scheme.
        links += [u for u in json.loads(c["links"])
                  if u.lower().startswith(("http://", "https://")) and u not in links]
    sources = list(dict.fromkeys(c["source_label"] for c in copies))

    dates = conn.execute(f"SELECT i.id, {ADDED_SQL} AS added, {UPDATED_SQL} AS updated FROM items i"
                         f" WHERE i.id IN ({marks})", ids).fetchall()
    added = min((d["added"] for d in dates if d["added"]), default="")[:10]
    updated = max((d["updated"] for d in dates if d["updated"]), default="")[:10]

    if cat.lookup == "igdb":
        work = enrich.work_for(conn, cat.key, item["title"])
    else:
        work = media_lookup.work_of(conn, cat.key, item) if cat.lookup else None
    # The same title as the list it came from shows: the library's tab (?library=) follows its own title list.
    keys = title_keys(conn, cat.key)
    added_of = {d["id"]: d["added"] for d in dates}
    title = title_of(cat, [(c["source_label"], c["title"], added_of.get(c["id"]) or "") for c in copies],
                     matched_works(conn, cat, keys).get(copy_key(keys, cat.key, item["title"], item["external_ids"])),
                     libraries.load(conn), f.library)
    return templates.TemplateResponse(request, "item.html", {
        "cat": cat, "fields": fields, "item": item, "origins": found, "sections": sections, "sources": sources,
        "nav": neighbours(conn, cat, item_id, f), "title": title,
        "work": work, "catalog": catalog_line(cat, item["title"], work, catalog_links, admin, title),
        # An agent's own description wins over the catalog's.
        "description": next((c["description"] for c in copies if c["description"]), None)
        or (work["description"] if work else None),
        "folders": len(copies), "added": added,
        "joined": joined_folders(conn, copies) if admin and cat.key == "games" else [],
        # The same DLC / UPD / EXTRA labels as on the list's posters: which other kinds of release the title holds.
        "tags": [EXTRA_ROLES[s["role"]][0] for s in sections if s["role"] in EXTRA_ROLES],
        # Only worth showing when something arrived after the game itself.
        "updated": updated if updated != added else "",
        "links": links, "missing": item["missing_since"],
    })
