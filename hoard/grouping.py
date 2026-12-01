"""Find the copies of one game: the same name in several libraries or sources is one game.

A copy is an item. Two items are copies of each other when their titles are the same once case and
extra spaces are ignored. Nothing is stored: the pages work this out when they are built.
"""
import sqlite3

from modules.titles import group_key


def copy_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    """Return the ids of every copy of a game, lowest first; the item itself is included even if it is missing."""
    row = conn.execute("SELECT title FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return []
    key = group_key(row["title"])
    return [r["id"] for r in conn.execute(
        "SELECT id, title FROM items WHERE category = 'games' AND (missing_since IS NULL OR id = ?)"
        " ORDER BY id", (item_id,)) if group_key(r["title"]) == key]
