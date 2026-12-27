"""Apply an agent's snapshot to the catalog."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import events
from .classify import Decision, Rules, classify
from .db import utcnow_iso
from .rule_set import template_rules
from .schemas import ItemIn, SnapshotIn, SnapshotResult

MISSING_GRACE = timedelta(days=30)
# An item's episodes per season number ("0" is Specials), sent by agents that know them (the folder agent's shows).
SEASON_EPISODES = "season_episodes"
# Releases named in a new title's event; the rest are only counted.
NEW_ITEM_LABELS = 3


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
            changes.append(events.Change("new_release", item_id, item.category, item.title,
                                         f"{name} · {episodes}", "season"))
        else:
            changes.append(events.Change("new_release", item_id, item.category, item.title,
                                         f"{name} · {episodes}, {count - was} new", "episode"))
    return changes


def _new_item_text(item: ItemIn, decided: list[Decision]) -> str | None:
    """Return what a new title came with: a show's seasons and episodes, else the labels of its main releases.

    DLC, updates and extras are left out, and a long list of releases is cut, so the event stays one short line.
    """
    counts = _episodes(item.fields) or {}
    seasons = sum(1 for number, count in counts.items() if number != "0" and count)
    episodes = sum(counts.values())
    if episodes:
        parts = [f"{seasons} season{'' if seasons == 1 else 's'}"] if seasons else ["Specials"]
        parts.append(f"{episodes} episode{'' if episodes == 1 else 's'}")
        return " · ".join(parts)
    labels = list(dict.fromkeys(r.label for r, d in zip(item.releases, decided, strict=True) if d.role == "main"))
    if len(labels) > NEW_ITEM_LABELS:
        labels[NEW_ITEM_LABELS:] = [f"{len(labels) - NEW_ITEM_LABELS} more"]
    return " / ".join(labels) or None


def apply_snapshot(conn: sqlite3.Connection, source_id: int, snap: SnapshotIn,
                   now: datetime | None = None, rules: Rules | None = None, reread: bool = False) -> SnapshotResult:
    """Replace one source's items, matched by key, and decide what each release is (classify.py).

    One transaction, so a failure leaves the catalog untouched. Items absent are marked missing, purged after 30
    days. Changes are events; a source's first snapshot, new items of a category it never had, and a `reread` (the
    last scan read again with new settings: it keeps the scan time and any rescan in progress) are only a baseline.
    """
    now = now or datetime.now(UTC)
    # Without rules (a test or a tool) the template's apply, as in a new database.
    rules = rules or Rules(template_rules())
    stamp = utcnow_iso(now)
    added = updated = 0

    with conn:
        baseline = reread or conn.execute("SELECT last_snapshot_at FROM sources WHERE id = ?",
                                          (source_id,)).fetchone()[0] is None
        rows = {r["key"]: r for r in conn.execute(
            "SELECT id, key, category, title, fields, missing_since FROM items WHERE source_id = ?", (source_id,))}
        existing = {k: r["id"] for k, r in rows.items()}
        known_categories = {r["category"] for r in rows.values()}
        changes: list[events.Change] = []
        for item in snap.items:
            decided = [classify(r, item.title, rules) for r in item.releases]
            values = (
                item.category, item.title, item.description,
                json.dumps(item.external_ids), json.dumps(item.links),
                json.dumps(item.fields), stamp,
            )
            item_id = existing.get(item.key)
            if item_id is None:
                cur = conn.execute(
                    "INSERT INTO items (category, title, description, external_ids,"
                    " links, fields, last_seen, source_id, key, first_seen)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    values + (source_id, item.key, stamp),
                )
                item_id = cur.lastrowid
                added += 1
                if item.category in known_categories:
                    changes.append(events.Change("new_item", item_id, item.category, item.title,
                                                 _new_item_text(item, decided)))
            else:
                # A release is the same one when its folder, origin and label are (what the agent saw, not what the
                # rules made of it: a changed rule is no news).
                before = {(r["folder"], r["origin"], r["label"]) for r in conn.execute(
                    "SELECT folder, origin, label FROM releases WHERE item_id = ?", (item_id,))}
                # An item that counts its episodes per season reports its seasons through those counts instead.
                after = _episodes(item.fields)
                changes.extend(events.Change("new_release", item_id, item.category, item.title, r.label, d.role, d.tag)
                               for r, d in zip(item.releases, decided, strict=True)
                               if (r.folder, d.origin, r.label) not in before
                               and not (after is not None and d.role == "main"))
                if after is not None:
                    changes.extend(_season_changes(item, item_id, _episodes(json.loads(rows[item.key]["fields"])),
                                                   after))
                conn.execute(
                    "UPDATE items SET category=?, title=?, description=?,"
                    " external_ids=?, links=?, fields=?, last_seen=?, missing_since=NULL"
                    " WHERE id=?",
                    values + (item_id,),
                )
                conn.execute("DELETE FROM releases WHERE item_id = ?", (item_id,))
                updated += 1
            conn.executemany(
                "INSERT INTO releases (item_id, label, delivery, role, tag, origin, sent_origin, folder, decided_by, rule,"
                " rule_id, location, size_bytes, file_count, created_at, modified_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (item_id, r.label, r.delivery, d.role, d.tag, d.origin, r.origin, r.folder, d.decided_by, d.rule,
                     d.rule_id,
                     json.dumps(r.location) if r.location is not None else None,
                     r.size_bytes, r.file_count, _iso(r.created_at), _iso(r.modified_at))
                    for r, d in zip(item.releases, decided, strict=True)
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

        # Read events past the keep time go with it (HOARD_EVENTS_KEEP_DAYS, default 365).
        events.purge_old(conn, now)

        conn.execute("DELETE FROM notes WHERE source_id = ?", (source_id,))
        conn.executemany("INSERT INTO notes (source_id, path, kind, message) VALUES (?,?,?,?)",
                         [(source_id, n.path, n.kind, n.message) for n in snap.notes])

        if not reread:
            conn.execute("UPDATE sources SET last_snapshot_at = ? WHERE id = ?", (stamp, source_id))
            # A rescan the agent took is done now; one it has not taken yet is still to come, so it stays.
            conn.execute("DELETE FROM rescans WHERE source_id = ? AND taken_at IS NOT NULL", (source_id,))

    return SnapshotResult(added=added, updated=updated, marked_missing=marked, purged=purged)
