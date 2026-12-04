"""Apply an agent's snapshot to the catalog."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import events
from .db import utcnow_iso
from .schemas import ItemIn, SnapshotIn, SnapshotResult

MISSING_GRACE = timedelta(days=30)
# An item's episodes per season number ("0" is Specials), sent by agents that know them (the folder agent's shows).
SEASON_EPISODES = "season_episodes"


def _iso(moment: datetime | None) -> str | None:
    """A timestamp from an agent as UTC text. A time without a zone is taken as UTC."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return utcnow_iso(moment.astimezone(UTC))


def _episodes(fields: dict[str, Any]) -> dict[str, int] | None:
    """Return an item's episodes per season, or None when it has none (or not in the expected shape)."""
    counts = fields.get(SEASON_EPISODES)
    if not isinstance(counts, dict):
        return None
    return {str(k): v for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)}


def _season_changes(item: ItemIn, item_id: int, before: dict[str, int] | None,
                    after: dict[str, int]) -> list[events.Change]:
    """Return a new season or a season's new episodes as events; nothing when the last scan had no counts.

    Counts only grow news: an episode deleted or a season folder renamed is not reported.
    """
    if before is None:
        return []  # the first scan that brings the counts is only their baseline
    changes = []
    for number, count in after.items():
        was = before.get(number, 0)
        if count <= was:
            continue
        name = "Specials" if number == "0" else f"Season {number}"
        episodes = f"{count} episode{'' if count == 1 else 's'}"
        if was == 0:
            changes.append(events.Change("new_version", item_id, item.category, item.title,
                                         f"{name} · {episodes}", "season"))
        else:
            changes.append(events.Change("new_version", item_id, item.category, item.title,
                                         f"{name} · {episodes}, {count - was} new", "episode"))
    return changes


def apply_snapshot(conn: sqlite3.Connection, source_id: int, snap: SnapshotIn,
                   now: datetime | None = None) -> SnapshotResult:
    """Replace one source's items, matched by key.

    One transaction, so a failure leaves the catalog untouched. Items absent from it are marked missing and purged
    after 30 days. Changes since the last snapshot are events; a source's first snapshot is only the baseline, and
    so are new items of a category the source never had (a movies library added to the folder agent).
    """
    now = now or datetime.now(UTC)
    stamp = utcnow_iso(now)
    added = updated = 0

    with conn:
        baseline = conn.execute("SELECT last_snapshot_at FROM sources WHERE id = ?",
                                (source_id,)).fetchone()[0] is None
        rows = {r["key"]: r for r in conn.execute(
            "SELECT id, key, category, title, fields, missing_since FROM items WHERE source_id = ?", (source_id,))}
        existing = {k: r["id"] for k, r in rows.items()}
        known_categories = {r["category"] for r in rows.values()}
        changes: list[events.Change] = []
        for item in snap.items:
            values = (
                item.category, item.subcategory, item.title, item.description,
                json.dumps(item.external_ids), json.dumps(item.links),
                json.dumps(item.fields), stamp,
            )
            item_id = existing.get(item.key)
            if item_id is None:
                cur = conn.execute(
                    "INSERT INTO items (category, subcategory, title, description, external_ids,"
                    " links, fields, last_seen, source_id, key, first_seen)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    values + (source_id, item.key, stamp),
                )
                item_id = cur.lastrowid
                added += 1
                if item.category in known_categories:
                    changes.append(events.Change("new_item", item_id, item.category, item.title))
            else:
                # A version is the same one when its role, heading and label are (a folder name, an installer).
                before = {(r["role"], r["heading"], r["label"]) for r in conn.execute(
                    "SELECT role, heading, label FROM versions WHERE item_id = ?", (item_id,))}
                # An item that counts its episodes per season reports its seasons through those counts instead.
                after = _episodes(item.fields)
                changes.extend(events.Change("new_version", item_id, item.category, item.title, v.label, v.role)
                               for v in item.versions if (v.role, v.heading, v.label) not in before
                               and not (after is not None and v.role == "main"))
                if after is not None:
                    changes.extend(_season_changes(item, item_id, _episodes(json.loads(rows[item.key]["fields"])),
                                                   after))
                conn.execute(
                    "UPDATE items SET category=?, subcategory=?, title=?, description=?,"
                    " external_ids=?, links=?, fields=?, last_seen=?, missing_since=NULL"
                    " WHERE id=?",
                    values + (item_id,),
                )
                conn.execute("DELETE FROM versions WHERE item_id = ?", (item_id,))
                updated += 1
            conn.executemany(
                "INSERT INTO versions (item_id, label, kind, role, location, size_bytes,"
                " file_count, created_at, modified_at, heading) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (item_id, v.label, v.kind, v.role,
                     json.dumps(v.location) if v.location is not None else None,
                     v.size_bytes, v.file_count, _iso(v.created_at), _iso(v.modified_at), v.heading)
                    for v in item.versions
                ],
            )

        seen = {i.key for i in snap.items}
        gone = [(stamp, existing[k]) for k in existing if k not in seen]
        conn.executemany(
            "UPDATE items SET missing_since = COALESCE(missing_since, ?) WHERE id = ?", gone
        )
        marked = len(gone)
        changes.extend(events.Change("missing", r["id"], r["category"], r["title"])
                       for k, r in rows.items() if k not in seen and r["missing_since"] is None)
        if not baseline:
            events.record(conn, source_id, changes, stamp)

        cutoff = utcnow_iso(now - MISSING_GRACE)
        purged = conn.execute(
            "DELETE FROM items WHERE source_id = ? AND missing_since IS NOT NULL"
            " AND missing_since < ?",
            (source_id, cutoff),
        ).rowcount

        conn.execute("UPDATE sources SET last_snapshot_at = ? WHERE id = ?", (stamp, source_id))

    return SnapshotResult(added=added, updated=updated, marked_missing=marked, purged=purged)
