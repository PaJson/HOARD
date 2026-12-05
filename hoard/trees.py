"""Take a folder place's tree from the folder agent, keep it, and turn it into the place's items (step 6b).

The agent sends what it sees (PUT /api/v1/sources/{id}/tree); the place's layout (hoard/layouts.py) makes items of it
and the snapshot code stores them as for any agent. The last tree is kept per place, so a changed layout, origin or
bundle is applied to it at once (reread), with no rescan and, like a first scan, no news.
"""
import gzip
import json
import sqlite3
import zlib
from typing import Any

from . import layouts, places
from .classify import Rules
from .schemas import SnapshotIn, SnapshotResult
from .snapshot import apply_snapshot

# The most a tree may unpack to: optiplex's biggest place (44,000 files) is about 6 MB of JSON.
MAX_TREE_BYTES = 512 * 1024**2


def parse(raw: bytes, gzipped: bool) -> dict[str, Any]:
    """Read a tree body ({"generated_at", "depth", "tree"}), gzipped or not; raise ValueError if it is not one."""
    if gzipped:
        unpack = zlib.decompressobj(wbits=31)
        try:
            raw = unpack.decompress(raw, MAX_TREE_BYTES)
        except zlib.error as e:
            raise ValueError(f"not gzip: {e}") from e
        if unpack.unconsumed_tail:
            raise ValueError(f"the tree unpacks to more than {MAX_TREE_BYTES // 1024**2} MiB")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("tree"), dict) or "generated_at" not in doc:
        raise ValueError('expected {"generated_at", "depth", "tree"}')
    depth = doc.get("depth")
    if depth is not None and (not isinstance(depth, int) or isinstance(depth, bool) or depth < 0):
        raise ValueError("depth must be a whole number or null")
    return doc


def snapshot_of(place: places.Place, doc: dict[str, Any]) -> SnapshotIn:
    """Make the snapshot a tree stands for under the place's settings; raise ValueError (TreeError) if it cannot."""
    items, notes = layouts.read_tree(place, doc["tree"], doc.get("depth"))
    return SnapshotIn.model_validate({"generated_at": doc["generated_at"], "items": items, "notes": notes})


def store(conn: sqlite3.Connection, source_id: int, doc: dict[str, Any]) -> None:
    """Keep a place's tree as its last one."""
    body = gzip.compress(json.dumps(doc["tree"], separators=(",", ":")).encode("utf-8"), compresslevel=6)
    with conn:
        conn.execute("INSERT OR REPLACE INTO trees (source_id, generated_at, depth, body) VALUES (?,?,?,?)",
                     (source_id, str(doc["generated_at"]), doc.get("depth"), body))


def load(conn: sqlite3.Connection, source_id: int) -> dict[str, Any] | None:
    """Return a place's last tree as the agent sent it, or None when there is none."""
    row = conn.execute("SELECT generated_at, depth, body FROM trees WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        return None
    return {"generated_at": row["generated_at"], "depth": row["depth"],
            "tree": json.loads(gzip.decompress(row["body"]))}


def apply_tree(conn: sqlite3.Connection, source_id: int, doc: dict[str, Any], rules: Rules) -> SnapshotResult:
    """Turn a new tree into the place's items, store them and keep the tree; raise ValueError if it cannot be read."""
    place = places.read(conn, source_id)
    if place is None:
        raise ValueError(f"source {source_id} is not a folder place")
    result = apply_snapshot(conn, source_id, snapshot_of(place, doc), rules=rules)
    store(conn, source_id, doc)
    return result


def reread(conn: sqlite3.Connection, source_id: int, rules: Rules) -> bool:
    """Apply the place's current settings to its last tree at once, as a baseline (no news); False if it cannot.

    It cannot without a tree, for a tree of another folder, or one not listed deep enough for the new layout: then
    the agent must scan again.
    """
    place, doc = places.read(conn, source_id), load(conn, source_id)
    if place is None or doc is None or not layouts.deep_enough(place.layout, doc["depth"]):
        return False
    try:
        snap = snapshot_of(place, doc)
    except ValueError:
        # An empty library under the new layout, or a tree it cannot read: leave it to the next scan.
        return False
    with conn:
        conn.execute("UPDATE sources SET last_snapshot_at = NULL WHERE id = ?", (source_id,))
    apply_snapshot(conn, source_id, snap, rules=rules)
    return True
