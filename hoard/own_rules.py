"""The admin's own rules and switched-off defaults: read them, check a change, preview it and apply it.

Every change goes through a preview: the releases whose role, tag or origin it would change are listed before it is
applied. Applying stores the change and decides every release again at once, without a rescan (a release keeps the
agent's own origin in `sent_origin` for this). A changed decision is no news: no events.
"""
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from modules.folder_names import ALIASES, DEFAULT_KINDS, XTRA_NAMES, XTRA_TAGS
from modules.release_words import STRONG_WORDS, WEAK_WORDS

from .classify import ROLES, SCOPES, OwnRule, Rules, classify
from .db import utcnow_iso
from .schemas import ReleaseIn

# A tag is a short word, as on the Extras rows: patch, trainer, save-games.
TAG = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")
MAX_PATTERN = 200
ACTIONS = ("add", "delete", "up", "down", "off", "on")


def read_rules(conn: sqlite3.Connection, layouts: dict[str, str] | None = None) -> Rules:
    """Return the rules stored in the database, with the libraries' layouts from the config."""
    own = tuple(OwnRule(r["id"], r["scope"], r["pattern"], r["role"], r["tag"]) for r in conn.execute(
        "SELECT id, scope, pattern, role, tag FROM rules ORDER BY position, id"))
    off = frozenset(r[0] for r in conn.execute("SELECT key FROM rules_off"))
    return Rules(own, off, dict(layouts or {}))


def switchable(key: str) -> bool:
    """Say whether a key names a built-in rule (at:Patches, xtra:hacks, word:fix)."""
    kind, _, name = key.partition(":")
    # @Xtra itself is not switchable: its entries are read by their own names.
    names = {"at": {*DEFAULT_KINDS, *ALIASES} - set(XTRA_NAMES), "xtra": set(XTRA_TAGS),
             "word": {*STRONG_WORDS, *WEAK_WORDS}}
    return name in names.get(kind, set())


@dataclass(frozen=True)
class Change:
    """One change to the rules, as the Rules page's forms send it."""
    action: str
    scope: str = ""
    pattern: str = ""
    role: str = ""
    tag: str | None = None
    rule_id: int = 0
    key: str = ""

    def fields(self) -> dict[str, str]:
        """Return the change as form fields, for the preview's Apply button."""
        return {"action": self.action, "scope": self.scope, "pattern": self.pattern, "role": self.role,
                "tag": self.tag or "", "id": str(self.rule_id or ""), "key": self.key}


def parse_change(form: dict[str, str], rules: Rules) -> Change:
    """Read and check a change from form fields; ValueError says what is wrong."""
    action = form.get("action", "")
    if action not in ACTIONS:
        raise ValueError("Unknown change.")
    if action == "add":
        scope, pattern, role = form.get("scope", ""), form.get("pattern", "").strip(), form.get("role", "")
        tag = form.get("tag", "").strip().lower() or None
        if scope not in SCOPES:
            raise ValueError("Pick what the rule looks at.")
        if not pattern or len(pattern) > MAX_PATTERN:
            raise ValueError(f"The pattern must hold 1 to {MAX_PATTERN} characters.")
        if role not in ROLES:
            raise ValueError("Pick what the matching releases become.")
        if tag is not None and (role != "extra" or not TAG.fullmatch(tag)):
            raise ValueError("A tag is only for an extra: a short word of letters, digits and hyphens (trainer).")
        return Change("add", scope, pattern, role, tag)
    if action in ("delete", "up", "down"):
        rule_id = int(form["id"]) if form.get("id", "").isdigit() else 0
        if all(r.id != rule_id for r in rules.own):
            raise ValueError("That rule no longer exists.")
        return Change(action, rule_id=rule_id)
    key = form.get("key", "")
    if not switchable(key):
        raise ValueError("There is no such built-in rule.")
    return Change(action, key=key)


def changed(rules: Rules, change: Change) -> Rules:
    """Return the rules as they would be after the change (nothing is stored)."""
    own = list(rules.own)
    if change.action == "add":
        # A new rule goes last among the admin's own; its id is only known once it is stored.
        own.append(OwnRule(0, change.scope, change.pattern, change.role, change.tag))
    elif change.action == "delete":
        own = [r for r in own if r.id != change.rule_id]
    elif change.action in ("up", "down"):
        i = next(i for i, r in enumerate(own) if r.id == change.rule_id)
        j = i - 1 if change.action == "up" else i + 1
        if 0 <= j < len(own):
            own[i], own[j] = own[j], own[i]
    off = set(rules.off)
    if change.action == "off":
        off.add(change.key)
    elif change.action == "on":
        off.discard(change.key)
    return Rules(tuple(own), frozenset(off), rules.layouts)


def describe(change: Change, rules: Rules) -> str:
    """Say in words what a change does, for the preview."""
    if change.action == "add":
        becomes = {"main": "the game itself", "dlc": "DLC", "update": "an update", "extra": "an extra"}[change.role]
        tag = f" tagged {change.tag}" if change.tag else ""
        return f"Add a rule: a {SCOPES[change.scope]} matching “{change.pattern}” becomes {becomes}{tag}."
    if change.action in ("delete", "up", "down"):
        rule = next(r for r in rules.own if r.id == change.rule_id)
        verb = {"delete": "Delete", "up": "Move up", "down": "Move down"}[change.action]
        return f"{verb} your rule #{rule.id} ({SCOPES[rule.scope]} “{rule.pattern}”)."
    kind, _, name = change.key.partition(":")
    what = {"at": f"the @ name @{name}", "xtra": f"the @Xtra name “{name}”", "word": f"the release word “{name}”"}
    return f"{'Switch off' if change.action == 'off' else 'Switch on'} the built-in rule for {what[kind]}."


def _rule_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return every release a rule decided (not the agent), with what decided it and its game's title."""
    return conn.execute(
        "SELECT r.id, r.label, r.folder, r.sent_origin, r.role, r.tag, r.origin, r.rule, i.id AS item, i.title,"
        " i.category FROM releases r JOIN items i ON i.id = r.item_id WHERE r.decided_by = 'rule'"
        " ORDER BY i.title COLLATE NOCASE, r.label COLLATE NOCASE").fetchall()


def _decide(row: sqlite3.Row, rules: Rules) -> Any:
    """Decide one stored release again with the given rules."""
    release = ReleaseIn(label=row["label"], delivery="files", folder=row["folder"], origin=row["sent_origin"])
    return classify(release, row["title"], rules)


def preview(conn: sqlite3.Connection, rules: Rules) -> list[dict[str, Any]]:
    """Return the releases whose role, tag or origin would differ under these rules: game, release, before, after."""
    moves = []
    for row in _rule_rows(conn):
        d = _decide(row, rules)
        if (d.role, d.tag, d.origin) != (row["role"], row["tag"], row["origin"]):
            moves.append({"row": row, "after": d})
    return moves


def apply_change(conn: sqlite3.Connection, change: Change) -> None:
    """Store a change to the admin's rules (one transaction)."""
    with conn:
        if change.action == "add":
            last = conn.execute("SELECT COALESCE(MAX(position), 0) FROM rules").fetchone()[0]
            conn.execute("INSERT INTO rules (position, scope, pattern, role, tag, created_at) VALUES (?,?,?,?,?,?)",
                         (last + 1, change.scope, change.pattern, change.role, change.tag, utcnow_iso()))
        elif change.action == "delete":
            conn.execute("DELETE FROM rules WHERE id = ?", (change.rule_id,))
        elif change.action in ("up", "down"):
            # Number the rules again in their new order, so positions stay 1, 2, 3...
            ids = [r[0] for r in conn.execute("SELECT id FROM rules ORDER BY position, id")]
            i = ids.index(change.rule_id)
            j = i - 1 if change.action == "up" else i + 1
            if 0 <= j < len(ids):
                ids[i], ids[j] = ids[j], ids[i]
            conn.executemany("UPDATE rules SET position = ? WHERE id = ?", [(n, rid) for n, rid in enumerate(ids, 1)])
        elif change.action == "off":
            conn.execute("INSERT OR IGNORE INTO rules_off (key) VALUES (?)", (change.key,))
        else:
            conn.execute("DELETE FROM rules_off WHERE key = ?", (change.key,))


def reclassify(conn: sqlite3.Connection, rules: Rules) -> int:
    """Decide every release a rule decided again with these rules; return how many changed role, tag or origin.

    The rule text is updated too (a rule's number appears once it is stored), but only a changed role, tag or
    origin counts. No events: what the agent saw did not change.
    """
    moved = 0
    updates = []
    for row in _rule_rows(conn):
        d = _decide(row, rules)
        if (d.role, d.tag, d.origin, d.rule) != (row["role"], row["tag"], row["origin"], row["rule"]):
            updates.append((d.role, d.tag, d.origin, d.rule, row["id"]))
            moved += (d.role, d.tag, d.origin) != (row["role"], row["tag"], row["origin"])
    with conn:
        conn.executemany("UPDATE releases SET role = ?, tag = ?, origin = ?, rule = ? WHERE id = ?", updates)
    return moved
