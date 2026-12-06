"""The rule list in the database: start it from the template, change it, preview a change and apply it.

Every change goes through a preview: the releases whose role, tag or origin it would change are listed before it is
applied. Applying stores the new list and decides every release again at once, without a rescan (a release keeps the
agent's own origin in `sent_origin` for this). A changed decision is no news: no events.
"""
import sqlite3
from dataclasses import dataclass, replace
from typing import Any

from . import rule_set
from .classify import SCOPES, Rule, Rules, classify
from .db import utcnow_iso
from .schemas import ReleaseIn

ACTIONS = ("add", "edit", "delete", "move", "off", "on", "import", "reset", "empty", "take")
ROLE_WORDS = {"main": "the game itself", "dlc": "DLC", "update": "an update", "extra": "an extra"}


def read_rules(conn: sqlite3.Connection) -> Rules:
    """Return the rule list stored in the database."""
    rules = tuple(Rule(r["id"], r["scope"], r["pattern"], r["role"], r["tag"], r["match"], bool(r["confirm"]),
                       r["advice"], bool(r["enabled"]), r["template_key"], bool(r["entries"]))
                  for r in conn.execute("SELECT * FROM rules ORDER BY position, id"))
    return Rules(rules)


def tag_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Return what each tag is called on the pages."""
    return {r["tag"]: r["label"] for r in conn.execute("SELECT tag, label FROM tags")}


def _store(conn: sqlite3.Connection, rules: list[Rule]) -> None:
    """Make the table hold exactly these rules in this order (inside the caller's transaction).

    A rule with id 0 is new; a stored rule not in the list is deleted.
    """
    keep = {r.id for r in rules if r.id}
    stored = {row[0] for row in conn.execute("SELECT id FROM rules")}
    conn.executemany("DELETE FROM rules WHERE id = ?", [(i,) for i in stored - keep])
    now = utcnow_iso()
    for position, r in enumerate(rules, 1):
        values = (position, r.scope, r.match, r.pattern, r.role, r.outcome()[1], int(r.confirm), r.advice,
                  int(r.enabled), r.template_key, int(r.entries))
        if r.id in stored:
            conn.execute("UPDATE rules SET position=?, scope=?, match=?, pattern=?, role=?, tag=?, confirm=?,"
                         " advice=?, enabled=?, template_key=?, entries=? WHERE id=?", values + (r.id,))
        else:
            conn.execute("INSERT INTO rules (position, scope, match, pattern, role, tag, confirm, advice, enabled,"
                         " template_key, entries, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", values + (now,))


def _see_template(conn: sqlite3.Connection, template: rule_set.RuleSet) -> None:
    """Note the whole template as seen (nothing to suggest) and its version as the one the list started from."""
    conn.execute("DELETE FROM template_seen")
    conn.executemany("INSERT INTO template_seen (key, content) VALUES (?, ?)",
                     [(r.template_key, rule_set.content(r)) for r in template.rules])
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('rules_template', ?)", (str(template.version),))


def _add_tags(conn: sqlite3.Connection, tags: dict[str, str], replace_names: bool) -> None:
    """Add tag names; with `replace_names` also replace the names of tags already known."""
    verb = "INSERT OR REPLACE" if replace_names else "INSERT OR IGNORE"
    conn.executemany(f"{verb} INTO tags (tag, label) VALUES (?, ?)", list(tags.items()))


def seed(conn: sqlite3.Connection) -> bool:
    """Start the rule list from the template once (a new or wiped database); say whether it did.

    Tag names the template adds later are added on every start; names the admin changed are kept.
    """
    template = rule_set.load_template()
    with conn:
        _add_tags(conn, template.tags, replace_names=False)
        if conn.execute("SELECT 1 FROM settings WHERE key = 'rules_template'").fetchone():
            return False
        _store(conn, list(template.rules))
        _see_template(conn, template)
    return True


def set_tag(conn: sqlite3.Connection, tag: str, label: str) -> None:
    """Name a tag (a new one, or another name for a known one); ValueError when the tag or name is not valid."""
    found = rule_set.parse(f"[tags]\n{rule_set.toml_string(tag)} = {rule_set.toml_string(label)}\n")
    with conn:
        _add_tags(conn, found.tags, replace_names=True)


# --- Template suggestions ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Suggestion:
    """A template rule the admin has not seen: new, changed since they saw it, or gone from the template."""
    kind: str
    key: str
    rule: Rule
    current: Rule | None


def suggestions(conn: sqlite3.Connection, rules: Rules) -> list[Suggestion]:
    """Return what the bundled template offers that the admin has neither taken nor ignored."""
    seen = {r["key"]: r["content"] for r in conn.execute("SELECT key, content FROM template_seen")}
    mine = {r.template_key: r for r in rules.rules if r.template_key}
    template = rule_set.load_template()
    found = []
    for t in template.rules:
        key = t.template_key or ""
        now = rule_set.content(t)
        current = mine.get(key)
        if seen.get(key) == now or current is not None and rule_set.content(current) == now:
            continue
        found.append(Suggestion("changed" if key in seen else "new", key, t, current))
    keys = {t.template_key for t in template.rules}
    found += [Suggestion("gone", key, r, r) for key, r in mine.items() if key not in keys and key in seen]
    return found


def ignore(conn: sqlite3.Connection, key: str) -> None:
    """Ignore a suggestion: a new or changed rule is marked seen, a rule gone from the template becomes the admin's."""
    template = {t.template_key: t for t in rule_set.load_template().rules}
    with conn:
        if key in template:
            conn.execute("INSERT OR REPLACE INTO template_seen (key, content) VALUES (?, ?)",
                         (key, rule_set.content(template[key])))
        else:
            conn.execute("DELETE FROM template_seen WHERE key = ?", (key,))
            conn.execute("UPDATE rules SET template_key = NULL WHERE template_key = ?", (key,))


def _taken(rules: list[Rule], key: str) -> list[Rule]:
    """Return the list with a suggestion taken: the template's rule in place, or after the template rule before it.

    A rule gone from the template is deleted.
    """
    template = list(rule_set.load_template().rules)
    keys = [t.template_key for t in template]
    if key not in keys:
        return [r for r in rules if r.template_key != key]
    new = template[keys.index(key)]
    for i, r in enumerate(rules):
        if r.template_key == key:
            return rules[:i] + [replace(new, id=r.id, enabled=r.enabled)] + rules[i + 1:]
    # Not in the list: after the nearest template rule of its scope before it that is, else first in its scope.
    before = set(keys[:keys.index(key)])
    after = [i + 1 for i, r in enumerate(rules) if r.scope == new.scope and r.template_key in before]
    return _insert(rules, new, max(after) if after else _scope_end(rules, new.scope, first=True))


# --- Changes -------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Change:
    """One change to the rule list, as the Rules page's forms send it (checked)."""
    action: str
    rule: Rule | None = None
    rule_id: int = 0
    to: int = 0
    text: str = ""
    key: str = ""
    fields: tuple[tuple[str, str], ...] = ()

    def form(self) -> dict[str, str]:
        """Return the change as form fields, for the preview's Apply button."""
        return dict(self.fields)


def _number(form: dict[str, str], name: str) -> int:
    """Return a whole number from a form field (0 when it is not one)."""
    value = form.get(name, "").strip()
    return int(value) if value.isdigit() else 0


def parse_change(form: dict[str, str], rules: Rules) -> Change:
    """Read and check a change from form fields; ValueError says what is wrong."""
    action = form.get("action", "")
    if action not in ACTIONS:
        raise ValueError("Unknown change.")
    keep = ("action", "id", "to", "place", "scope", "match", "pattern", "role", "tag", "confirm", "advice", "entries",
            "text", "key")
    fields = tuple((k, form[k]) for k in keep if k in form)
    rule_id = _number(form, "id")
    if action in ("edit", "delete", "move", "off", "on") and rule_id not in rules.by_id:
        raise ValueError("That rule no longer exists.")
    if action in ("add", "edit"):
        data: dict[str, Any] = {k: form.get(k, "") for k in ("scope", "match", "pattern", "role", "tag", "advice")}
        data["confirm"] = form.get("confirm", "") in ("1", "on", "true")
        if data["role"] != "extra":
            # Only an extra has a tag: a rule changed to Game or DLC drops the one it had, instead of being refused.
            data["tag"] = ""
        data["entries"] = data["scope"] == "at" and form.get("entries", "") in ("1", "on", "true")
        # A new rule goes first in its list unless asked otherwise: usually it is an exception to the others.
        to = 0 if action == "edit" or form.get("place") == "last" else 1
        return Change(action, rule_set.make_rule(data), rule_id, to=to, fields=fields)
    if action == "move":
        return Change(action, rule_id=rule_id, to=max(1, _number(form, "to")), fields=fields)
    if action == "import":
        rule_set.parse(form.get("text", ""))
        return Change(action, text=form.get("text", ""), fields=fields)
    if action == "take":
        # Several keys split by | take them all (no key holds a |: it is the first alternative of a pattern).
        if not all(_offered(key, rules) is not None for key in form.get("key", "").split("|")):
            raise ValueError("The template offers no such rule.")
        return Change(action, key=form.get("key", ""), fields=fields)
    return Change(action, rule_id=rule_id, fields=fields)


def _offered(key: str, rules: Rules) -> tuple[Rule, bool] | None:
    """Return the rule a suggestion's key names and whether the template still has it (else the admin's copy)."""
    template = {t.template_key: t for t in rule_set.load_template().rules}
    if key in template:
        return template[key], True
    mine = next((r for r in rules.rules if r.template_key == key), None)
    return (mine, False) if mine is not None else None


def _scope_end(rules: list[Rule], scope: str, first: bool = False) -> int:
    """Return where a rule of a scope goes in the list: after the last rule of its scope (or before the first).

    Without one, at the end. Keeping each scope's rules together keeps the stored order easy to read.
    """
    places = [i for i, r in enumerate(rules) if r.scope == scope]
    if not places:
        return len(rules)
    return places[0] if first else places[-1] + 1


def _insert(rules: list[Rule], rule: Rule, at: int) -> list[Rule]:
    """Return the list with a rule inserted at an index."""
    return rules[:at] + [rule] + rules[at:]


def _moved(rules: list[Rule], rule_id: int, to: int) -> list[Rule]:
    """Return the list with a rule moved to place `to` (1 = first) among the rules of its own scope.

    Rules of other scopes never compete with it, so they keep their places.
    """
    rule = next(r for r in rules if r.id == rule_id)
    slots = [i for i, r in enumerate(rules) if r.scope == rule.scope]
    order = [rules[i] for i in slots if rules[i].id != rule_id]
    order.insert(min(to, len(order) + 1) - 1, rule)
    out = list(rules)
    for i, r in zip(slots, order, strict=True):
        out[i] = r
    return out


def changed(rules: Rules, change: Change) -> list[Rule]:
    """Return the rule list as it would be after the change (nothing is stored); new rules have id 0."""
    out = list(rules.rules)
    action = change.action
    if action == "add" and change.rule is not None:
        out = _insert(out, change.rule, _scope_end(out, change.rule.scope))
        if change.to:
            out = _moved(out, 0, change.to)
    elif action == "edit" and change.rule is not None:
        old = rules.by_id[change.rule_id]
        out = [replace(change.rule, id=old.id, enabled=old.enabled, template_key=old.template_key)
               if r.id == old.id else r for r in out]
    elif action == "delete":
        out = [r for r in out if r.id != change.rule_id]
    elif action == "move":
        out = _moved(out, change.rule_id, change.to)
    elif action in ("off", "on"):
        out = [replace(r, enabled=action == "on") if r.id == change.rule_id else r for r in out]
    elif action == "import":
        out = list(rule_set.parse(change.text).rules)
    elif action == "reset":
        out = list(rule_set.load_template().rules)
    elif action == "empty":
        out = []
    elif action == "take":
        for key in change.key.split("|"):
            out = _taken(out, key)
    return out


def rule_text(rule: Rule) -> str:
    """Say what a rule does in words: a release name with the word “update” becomes an update."""
    what = f"a {SCOPES[rule.scope]} with the word" if rule.match == "word" else f"a {SCOPES[rule.scope]} matching"
    tag = f" tagged {rule.tag}" if rule.tag and rule.role == "extra" else ""
    return f"{what} “{rule.pattern}” becomes {ROLE_WORDS[rule.role]}{tag}"


def describe(change: Change, rules: Rules) -> str:
    """Say in words what a change does, for the preview."""
    if change.action == "add" and change.rule is not None:
        where = "first in its list" if change.to else "at the end of its list"
        return f"Add a rule {where}: {rule_text(change.rule)}."
    if change.action == "edit" and change.rule is not None:
        return f"Change rule #{change.rule_id}: {rule_text(change.rule)}."
    if change.action in ("delete", "move", "off", "on"):
        rule = rules.by_id[change.rule_id]
        verb = {"delete": "Delete", "move": f"Move to place {change.to} of its list:", "off": "Switch off",
                "on": "Switch on"}[change.action]
        return f"{verb} rule #{rule.id} ({rule_text(rule)})."
    if change.action == "import":
        found = rule_set.parse(change.text)
        return f"Replace every rule with the {len(found.rules)} rules of the imported file."
    if change.action == "reset":
        found = rule_set.load_template()
        return f"Replace every rule with the template's {len(found.rules)} rules (template version {found.version})."
    if change.action == "empty":
        return "Delete every rule: every release becomes the game itself, also the entries of an extras folder."
    keys = change.key.split("|")
    if len(keys) > 1:
        return f"Take all {len(keys)} of the template's suggestions, as listed under “The template offers”."
    rule, in_template = _offered(change.key, rules) or (None, False)
    if rule is None:
        return "Take a rule the template no longer offers."
    if not in_template:
        return f"Delete rule #{rule.id}, which the template no longer has ({rule_text(rule)})."
    return f"Take the template's rule: {rule_text(rule)}."


def _rule_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return every release a rule decided (not the agent), with what decided it and its game's title."""
    return conn.execute(
        "SELECT r.id, r.label, r.folder, r.sent_origin, r.role, r.tag, r.origin, r.rule, r.rule_id, i.id AS item,"
        " i.title, i.category FROM releases r JOIN items i ON i.id = r.item_id WHERE r.decided_by = 'rule'"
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


def apply_change(conn: sqlite3.Connection, change: Change, rules: Rules) -> Rules:
    """Store a change to the rule list (one transaction) and return the rules as they are now."""
    with conn:
        _store(conn, changed(rules, change))
        if change.action == "reset":
            template = rule_set.load_template()
            _see_template(conn, template)
            _add_tags(conn, template.tags, replace_names=True)
        elif change.action == "import":
            _add_tags(conn, rule_set.parse(change.text).tags, replace_names=True)
        elif change.action == "take":
            for key in change.key.split("|"):
                offered = _offered(key, rules)
                if offered is not None and offered[1]:
                    # Seen as it is now, so it is offered again only when the template changes it.
                    conn.execute("INSERT OR REPLACE INTO template_seen (key, content) VALUES (?, ?)",
                                 (key, rule_set.content(offered[0])))
                else:
                    conn.execute("DELETE FROM template_seen WHERE key = ?", (key,))
    return read_rules(conn)


def reclassify(conn: sqlite3.Connection, rules: Rules) -> int:
    """Decide every release a rule decided again with these rules; return how many changed role, tag or origin.

    The rule's text and id are updated too (a rule's number changes when the list is replaced), but only a changed
    role, tag or origin counts. No events: what the agent saw did not change.
    """
    moved = 0
    updates = []
    for row in _rule_rows(conn):
        d = _decide(row, rules)
        if (d.role, d.tag, d.origin, d.rule, d.rule_id) != (row["role"], row["tag"], row["origin"], row["rule"],
                                                             row["rule_id"]):
            updates.append((d.role, d.tag, d.origin, d.rule, d.rule_id, row["id"]))
            moved += (d.role, d.tag, d.origin) != (row["role"], row["tag"], row["origin"])
    with conn:
        conn.executemany("UPDATE releases SET role = ?, tag = ?, origin = ?, rule = ?, rule_id = ? WHERE id = ?",
                         updates)
    return moved
