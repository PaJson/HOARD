"""Find the copies of one thing: the same game, movie or show in several libraries or sources is one entry.

A copy is an item. Games: the same title once case and extra spaces are ignored, or the same IGDB game
("Baldurs Gate EE" and "Baldur's Gate- Enhanced Edition"). Movies and shows: the id the folder carries (tmdb,
tvdb, imdb), else the title. Nothing is stored: the pages work this out when they are built.
"""
import json
import sqlite3

from modules.titles import group_key

from .categories import MEDIA_IDS

# A copy is named by an outside id when it has one, else by its title group; the first part keeps them apart.
GameKey = tuple[str, str]


def game_keys(conn: sqlite3.Connection) -> dict[str, GameKey]:
    """Return the game of every title group that was matched to an IGDB game (others are their own game)."""
    return {r["group_key"]: ("igdb", r["value"]) for r in conn.execute(
        "SELECT w.group_key, e.value FROM works w JOIN external_ids e ON e.work_id = w.id AND e.system = 'igdb'"
        " WHERE w.category = 'games' AND w.status = 'matched'")}


def game_of(keys: dict[str, GameKey], title: str) -> GameKey:
    """Return the game an item with this title belongs to, given game_keys()."""
    key = group_key(title)
    return keys.get(key, ("title", key))


def copy_key(keys: dict[str, GameKey], category: str, title: str, external_ids: str | None) -> GameKey:
    """Return what an item is a copy of: for games as game_of(), for other categories its first sure id.

    external_ids is the item's stored JSON. Two movies with the same name but different ids stay apart.
    """
    if category == "games":
        return game_of(keys, title)
    ids = json.loads(external_ids or "{}")
    system = next((s for s in MEDIA_IDS if ids.get(s)), None)
    return (system, str(ids[system])) if system else ("title", group_key(title))


def copy_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    """Return the ids of every copy of an item, lowest first; the item itself is included even if it is missing."""
    row = conn.execute("SELECT category, title, external_ids FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return []
    keys = game_keys(conn) if row["category"] == "games" else {}
    target = copy_key(keys, row["category"], row["title"], row["external_ids"])
    return [r["id"] for r in conn.execute(
        "SELECT id, title, external_ids FROM items WHERE category = ? AND (missing_since IS NULL OR id = ?)"
        " ORDER BY id", (row["category"], item_id))
        if copy_key(keys, row["category"], r["title"], r["external_ids"]) == target]
