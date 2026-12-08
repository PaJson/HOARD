"""A library's own settings, and the title an entry shows: the folder's name or an outside catalog's.

A library is the name its sources share (sources.label); table `libraries` keeps its settings, a library without a
row has the defaults. Its `titles` list says where titles come from, in order; the folder's name is the last resort.
"""
import json
import sqlite3
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from . import matching

FOLDER = "folder"
# Where a title may come from, by the name the pages use: the folder's own name, and the outside catalogs.
SOURCE_NAMES = {FOLDER: "Folder name", "igdb": "IGDB", "tmdb": "TMDB"}
# How many places the Admin page's title list offers (one per source a category can have, today two at most).
TITLE_SLOTS = 3
# When a catalog's original-language title (TMDB) is the one shown, else its international one (asked 2026-12-06:
# "latin" keeps Swedish and German originals but shows Parasite, not 기생충).
ORIGINAL = {"always": "Always", "latin": "When written in Latin letters", "never": "Never: the international title"}
DEFAULT_ORIGINAL = "latin"


@dataclass
class Library:
    """One library's settings: where its titles come from, which of a catalog's two titles shows, and both or one."""
    name: str
    titles: list[str] = field(default_factory=lambda: [FOLDER])
    show_other: bool = False
    original: str = DEFAULT_ORIGINAL

    @property
    def catalogs(self) -> list[str]:
        """Return the catalogs in its title list, in order, without the folder's name."""
        return [t for t in self.titles if t != FOLDER]


def _row(row: sqlite3.Row) -> Library:
    """Turn a libraries row into a Library; an unreadable list is the default."""
    try:
        titles = [str(t) for t in json.loads(row["titles"]) if str(t) in SOURCE_NAMES]
    except (ValueError, TypeError):
        titles = []
    original = row["original"] if row["original"] in ORIGINAL else DEFAULT_ORIGINAL
    return Library(row["name"], titles or [FOLDER], bool(row["show_other"]), original)


def load(conn: sqlite3.Connection) -> dict[str, Library]:
    """Return every library that has settings, by name (the others have the defaults: see get())."""
    return {r["name"]: _row(r) for r in conn.execute("SELECT * FROM libraries")}


def get(libraries: Mapping[str, Library], name: str) -> Library:
    """Return a library's settings, or the defaults for one without a row."""
    return libraries.get(name) or Library(name)


def save(conn: sqlite3.Connection, library: Library) -> None:
    """Store a library's settings. The list ends at the folder's name, which it always holds."""
    titles: list[str] = []
    for t in library.titles:
        if t in SOURCE_NAMES and t not in titles:
            titles.append(t)
        if t == FOLDER:
            break
    if FOLDER not in titles:
        titles.append(FOLDER)
    with conn:
        conn.execute("INSERT INTO libraries (name, titles, show_other, original) VALUES (?, ?, ?, ?) ON CONFLICT"
                     " (name) DO UPDATE SET titles = excluded.titles, show_other = excluded.show_other,"
                     " original = excluded.original",
                     (library.name, json.dumps(titles), int(library.show_other),
                      library.original if library.original in ORIGINAL else DEFAULT_ORIGINAL))


def order(conn: sqlite3.Connection, names: Iterable[str] | None = None) -> list[str]:
    """Return library names in the admin's order: the placed ones by position, then the others by name.

    `names` are the libraries to order; by default every library that has a source.
    """
    if names is None:
        names = [r["label"] for r in conn.execute("SELECT DISTINCT label FROM sources")]
    placed = {r["name"]: r["position"] for r in conn.execute("SELECT name, position FROM libraries")
              if r["position"] is not None}
    return sorted(set(names), key=lambda n: (n not in placed, placed.get(n, 0), n.casefold(), n))


def move(conn: sqlite3.Connection, name: str, up: bool, within: Iterable[str] | None = None) -> bool:
    """Move a library one step up or down; False when it is not there or already at that end.

    `within` are the libraries it moves among (its category's: it passes none of the others). Every library gets a
    position first, so the order shown is the order stored.
    """
    names = order(conn)
    if name not in names:
        return False
    among = None if within is None else set(within) | {name}
    group = [n for n in names if among is None or n in among]
    at = group.index(name)
    to = at - 1 if up else at + 1
    if not 0 <= to < len(group):
        return False
    i, j = names.index(group[at]), names.index(group[to])
    names[i], names[j] = names[j], names[i]
    with conn:
        for position, each in enumerate(names):
            conn.execute("INSERT INTO libraries (name, position) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET"
                         " position = excluded.position", (each, position))
    return True


def rename(conn: sqlite3.Connection, old: str, new: str) -> bool:
    """Give a library (every source with its name, and its settings) a new name; True when it joined another.

    Joining another library keeps that library's settings.
    """
    joined = new != old and conn.execute("SELECT 1 FROM sources WHERE label = ?", (new,)).fetchone() is not None
    with conn:
        conn.execute("UPDATE sources SET label = ? WHERE label = ?", (new, old))
        follow_rename(conn, old, new)
    return joined


def follow_rename(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Move a library's settings to its new name once no source holds the old name any more.

    Joining a library that has settings keeps those and drops the old ones. Used by the rename and by a place whose
    library name is edited; the caller commits.
    """
    if old == new or conn.execute("SELECT 1 FROM sources WHERE label = ?", (old,)).fetchone():
        return
    if conn.execute("SELECT 1 FROM libraries WHERE name = ?", (new,)).fetchone():
        conn.execute("DELETE FROM libraries WHERE name = ?", (old,))
    else:
        conn.execute("UPDATE libraries SET name = ? WHERE name = ?", (new, old))


# A catalog's titles for one work: its own (TMDB: the international one) and the original-language one, if known.
CatalogTitles = tuple[str, str | None]


def is_latin(text: str) -> bool:
    """Say whether every letter of a text is a Latin one (accents and Å, Ø, ß included); digits and signs do not count."""
    return all("LATIN" in unicodedata.name(c, "") for c in text if c.isalpha())


def catalog_title(titles: CatalogTitles, library: Library) -> tuple[str, str | None]:
    """Return the title to show and the other one to show after it (None when there is none to show).

    A catalog that knows the original-language title (TMDB) gives it or its international one as the library's
    `original` says; the other follows only with `show_other`, and only when it is not the same title in other words.
    """
    title, original = titles
    if not original:
        return title, None
    use = library.original == "always" or (library.original == "latin" and is_latin(original))
    shown, other = (original, title) if use else (title, original)
    also = other if library.show_other and matching.normalize(original) != matching.normalize(title) else None
    return shown, also


@dataclass
class Copy:
    """What the title choice needs of one copy: its library and its folder's name (oldest copy first)."""
    library: str
    folder: str


@dataclass
class Title:
    """The title an entry shows, the catalog's other one after it (or None), and which catalog gave it (or None)."""
    text: str
    also: str | None = None
    catalog: str | None = None


def choose(copies: Iterable[Copy], works: Mapping[str, CatalogTitles], libraries: Mapping[str, Library],
           view: str | None = None) -> Title:
    """Return the title of an entry made of these copies (the one with the oldest game first).

    `works`: the titles of the entry's matched work per catalog. In a library's own tab (`view`) its list decides,
    with its own folder's name. Elsewhere a catalog wins if any copy's library names one (asked oldest copy first,
    each library's catalogs in order); else the oldest copy's folder name.
    """
    copies = list(copies)
    if view is not None:
        lib = get(libraries, view)
        own = next((c.folder for c in copies if c.library == view), copies[0].folder)
        for source in lib.titles:
            if source == FOLDER:
                break
            if source in works:
                return Title(*catalog_title(works[source], lib), catalog=source)
        return Title(own)
    for name in dict.fromkeys(c.library for c in copies):
        lib = get(libraries, name)
        for source in lib.catalogs:
            if source in works:
                return Title(*catalog_title(works[source], lib), catalog=source)
    return Title(copies[0].folder)
