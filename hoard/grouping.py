"""Find the copies of one game: the same name, or the same IGDB game, in several libraries or sources is one game.

A copy is an item. Items whose titles are the same once case and extra spaces are ignored are one title group.
Title groups whose works were matched to the same IGDB game are one game too ("Baldurs Gate EE" and
"Baldur's Gate- Enhanced Edition"). Nothing is stored: the pages work this out when they are built.
"""
import sqlite3

from modules.titles import group_key

# A game is named by its IGDB id when it has one, else by its title group; the first part keeps them apart.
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


def copy_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    """Return the ids of every copy of a game, lowest first; the item itself is included even if it is missing."""
    row = conn.execute("SELECT title FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return []
    keys = game_keys(conn)
    game = game_of(keys, row["title"])
    return [r["id"] for r in conn.execute(
        "SELECT id, title FROM items WHERE category = 'games' AND (missing_since IS NULL OR id = ?)"
        " ORDER BY id", (item_id,)) if game_of(keys, r["title"]) == game]
