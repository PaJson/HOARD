"""The admin's Rules and Folder check pages: the rules and their matches, changes to them, folders that break them.

Both read what the folder agents last reported (releases and notes) with the server's rules; nothing touches the
disk. The judging is shared with the agent's --check (modules/folder_check.py), so the page and the report agree.
A change to the rules is previewed first (hoard/own_rules.py), then applied to every release at once.
"""
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from modules.folder_check import (
    RULE_TITLES,
    Finding,
    judge_at_name,
    judge_entry,
    judge_outside,
    judge_release,
    judge_xtra_entry,
    spelling_findings,
    suggest_name,
)
from modules.folder_names import KIND_ROLE, XTRA_NAMES, xtra_key, xtra_tag
from modules.release_words import PRIORITY, word_hits
from modules.rule_tables import folder_rules, word_rules, xtra_rules

from . import own_rules
from .admin_auth import ADMIN
from .classify import ROLES, SCOPES, Rules
from .deps import get_conn
from .web import templates

router = APIRouter()

# How many games a rule row names as examples.
EXAMPLES = 3
# How many releases a preview lists (it always counts them all).
SHOWN = 300
# What a role is called on the game page (its section).
ROLE_LABEL = {"main": "Game", "dlc": "DLC", "update": "Update", "extra": "Extra"}
# What the agent's notes say when they carry no message of their own.
NOTE_TEXT = {"empty": "empty folder (no files inside)", "loose-file": "a file where only folders are expected (not scanned)"}
OWN_RULE = re.compile(r"yours #(\d+):")


def kind_label(kind: str, name: str = "") -> str:
    """Say what a kind becomes on the game page: Game, Update, DLC or Extra with its tag (Extra: patch)."""
    if kind == "ignore":
        return "switched off"
    role, tag = KIND_ROLE[kind]
    # An extra's own @ name can give the tag (@MOD is a mod), as classify does.
    return role_label(role, tag or (xtra_tag(name) if role == "extra" and name else None))


def role_label(role: str, tag: str | None) -> str:
    """Say what a stored role and tag are called: Update, or Extra: patch."""
    return f"{ROLE_LABEL[role]}: {tag}" if tag else ROLE_LABEL[role]


@dataclass
class Tally:
    """How many releases a rule decided, and a few games as examples (item id, title, release name)."""
    count: int = 0
    examples: list[tuple[int, str, str]] = field(default_factory=list)

    def add(self, row: sqlite3.Row) -> None:
        """Count one release; keep it as an example while there are few and its game is not one yet."""
        self.count += 1
        if len(self.examples) < EXAMPLES and all(e[0] != row["item"] for e in self.examples):
            self.examples.append((row["item"], row["title"], row["label"]))


def game_releases(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return the releases of the current games that a rule decided, with their game's id, title and source."""
    return conn.execute(
        "SELECT r.folder, r.label, r.rule, r.role, r.tag, r.location, i.id AS item, i.title, i.source_id"
        " FROM releases r JOIN items i ON i.id = r.item_id"
        " WHERE i.missing_since IS NULL AND i.category = 'games' AND r.decided_by = 'rule'"
        " ORDER BY i.title COLLATE NOCASE, r.label COLLATE NOCASE").fetchall()


def own_id(rule: str | None) -> int | None:
    """Return the number of the admin's rule that decided a release ('yours #3: ...' is 3), else None."""
    found = OWN_RULE.match(rule or "")
    return int(found.group(1)) if found else None


def _word_of(rule: str | None) -> str | None:
    """Return the release word a rule names ('word fix (weak)' is fix), or None for another rule."""
    if not rule or not rule.startswith("word "):
        return None
    return rule[5:].removesuffix(" (weak)")


def rules_report(rows: Iterable[sqlite3.Row], rules: Rules) -> dict[str, Any]:
    """Build the Rules page: the admin's rules and the built-in ones with their matches, and what to look at.

    What to look at: names nothing matched, weak guesses and conflicts. A release an own rule decided counts for
    that rule only.
    """
    own: dict[int, Tally] = {}
    at: dict[str, Tally] = {}
    unknown_at: dict[str, Tally] = {}
    xtra: dict[str, Tally] = {}
    unknown_xtra: dict[str, Tally] = {}
    unknown_names: dict[str, str] = {}
    words: dict[str, Tally] = {}
    no_word = Tally()
    weak: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for row in rows:
        rule_id = own_id(row["rule"])
        if rule_id is not None:
            own.setdefault(rule_id, Tally()).add(row)
            continue
        folder = row["folder"]
        if folder is not None:
            (at if folder in rules.kinds or folder in XTRA_NAMES else unknown_at).setdefault(folder, Tally()).add(row)
            if folder in XTRA_NAMES:
                key = xtra_key(row["label"])
                if key in rules.xtra:
                    xtra.setdefault(key, Tally()).add(row)
                else:
                    unknown_xtra.setdefault(key, Tally()).add(row)
                    unknown_names.setdefault(key, row["label"])
            continue
        word = _word_of(row["rule"])
        if word is None:
            no_word.add(row)
        else:
            words.setdefault(word, Tally()).add(row)
            if row["rule"].endswith("(weak)"):
                weak.append({"row": row, "word": word, "becomes": role_label(row["role"], row["tag"])})
        hits = word_hits(row["label"], row["title"], rules.words)
        if len(hits) > 1:
            order = [k for k in PRIORITY if k in hits]
            conflicts.append({"row": row, "words": [(hits[k][0], kind_label(k)) for k in order],
                              "won": kind_label(order[0])})

    def table(prefix: str, found: list[tuple[str, str, str]], tallies: dict[str, Tally]) -> list[dict[str, Any]]:
        """Pair each built-in rule (name, kind, note) with its tally, its kind as the page names it and its switch."""
        return [{"name": name, "kind": kind, "becomes": kind_label(kind, name), "note": note,
                 "key": f"{prefix}:{name}", "off": f"{prefix}:{name}" in rules.off,
                 "tally": tallies.get(name, Tally())} for name, kind, note in found]

    last = len(rules.own) - 1
    return {
        "own": [{"rule": r, "scope": SCOPES[r.scope], "becomes": role_label(r.role, r.tag), "first": i == 0,
                 "last": i == last, "tally": own.get(r.id, Tally())} for i, r in enumerate(rules.own)],
        "scopes": SCOPES, "roles": {role: ROLE_LABEL[role] for role in ROLES},
        # @Xtra itself cannot be switched off: its entries are read by name, whatever the switch says.
        "at": [r | {"key": ""} if r["name"] in XTRA_NAMES else r for r in table("at", folder_rules(), at)],
        "unknown_at": [{"name": n, "tally": t, "tip": suggest_name(n, rules.kinds)}
                       for n, t in sorted(unknown_at.items(), key=lambda kv: -kv[1].count)],
        "xtra": [{"name": name, "tag": tag, "key": f"xtra:{name}", "off": f"xtra:{name}" in rules.off,
                  "tally": xtra.get(name, Tally())} for name, tag, _ in xtra_rules()],
        "unknown_xtra": [{"name": unknown_names[k], "tally": t}
                         for k, t in sorted(unknown_xtra.items(), key=lambda kv: (-kv[1].count, kv[0]))],
        "words": table("word", word_rules(), words),
        "no_word": no_word,
        "weak": weak,
        "conflicts": conflicts,
        "priority": [kind_label(k) for k in PRIORITY],
    }


@router.get("/admin/rules", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def rules_page(request: Request, done: int | None = None,
               conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Rules page; `done` is how many releases the last applied change moved."""
    report = rules_report(game_releases(conn), request.app.state.rules)
    return templates.TemplateResponse(request, "rules.html", report | {"done": done})


def _preview_error(request: Request, message: str) -> HTMLResponse:
    """Render the preview page with what is wrong with the change instead of the releases it moves."""
    return templates.TemplateResponse(request, "rules_preview.html", {"error": message}, status_code=400)


@router.post("/admin/rules/preview", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
async def preview_change(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Show what a change to the rules would move, with a button that applies it."""
    # Imported here: review.py and web.py import each other through events.py.
    from .review import form

    rules: Rules = request.app.state.rules
    try:
        change = own_rules.parse_change(await form(request), rules)
    except ValueError as e:
        return _preview_error(request, str(e))
    moves = own_rules.preview(conn, own_rules.changed(rules, change))
    shown = [{"item": m["row"]["item"], "title": m["row"]["title"], "label": m["row"]["label"],
              "category": m["row"]["category"],
              "before": role_label(m["row"]["role"], m["row"]["tag"]), "after": role_label(m["after"].role, m["after"].tag),
              "origin": (m["row"]["origin"], m["after"].origin)} for m in moves[:SHOWN]]
    return templates.TemplateResponse(request, "rules_preview.html", {
        "text": own_rules.describe(change, rules), "fields": change.fields(), "moves": shown, "total": len(moves)})


@router.post("/admin/rules/apply", include_in_schema=False, dependencies=ADMIN)
async def apply_change(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Store a change to the rules, decide every release again and go back to the Rules page.

    A snapshot that arrives meanwhile may still use the old rules; the next one uses the new.
    """
    from .review import form

    rules: Rules = request.app.state.rules
    try:
        change = own_rules.parse_change(await form(request), rules)
    except ValueError as e:
        return _preview_error(request, str(e))
    own_rules.apply_change(conn, change)
    request.app.state.rules = own_rules.read_rules(conn, rules.layouts)
    moved = own_rules.reclassify(conn, request.app.state.rules)
    return RedirectResponse(f"/admin/rules?done={moved}#yours", status_code=303)


# --- Folder check ---------------------------------------------------------------------------------------------------

def _whole_folder(row: sqlite3.Row) -> bool:
    """Say whether a release is its whole @ folder (a `bundle` name such as @GOG: installers and their parts)."""
    path = json.loads(row["location"] or "{}").get("path", "")
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] == f"@{row['folder']}"


def check_game(title: str, rows: list[sqlite3.Row], layout: str, rules: Rules) -> list[Finding]:
    """Judge one game folder from its releases, as the agent's --check judges the folders themselves.

    at-folders expects only @ folders; children expects Scene release folders, with @ folders (@Xtra) next to them.
    A name one of the admin's rules decided is their choice: it is not judged (a misplaced folder still is).
    """
    found: list[Finding | None] = []
    judged = [r for r in rows if own_id(r["rule"]) is None]
    ats = sorted({r["folder"] for r in rows if r["folder"] is not None}, key=str.casefold)
    for folder in sorted({r["folder"] for r in judged if r["folder"] is not None}, key=str.casefold):
        found.append(judge_at_name(f"{title}/@{folder}", folder, rules.kinds))
    for r in judged:
        folder = r["folder"]
        if folder in XTRA_NAMES:
            found.append(judge_xtra_entry(f"{title}/@{folder}/{r['label']}", r["label"], rules.xtra))
        elif folder is not None and rules.kinds.get(folder, "origin") == "origin" and not _whole_folder(r):
            found.append(judge_entry(f"{title}/@{folder}/{r['label']}", r["label"], folder, title, rules.words))
    plain = [r for r in rows if r["folder"] is None]
    if layout == "children":
        found += [judge_release(f"{title}/{r['label']}", r["label"], title, rules.words)[1]
                  for r in plain if own_id(r["rule"]) is None]
    elif plain and not ats:
        found.append(Finding("no-at-folder", title, "no @ folder; it holds: "
                             + ", ".join(r["label"] for r in plain[:4])))
    else:
        found += [judge_outside(f"{title}/{r['label']}", r["label"]) for r in plain]
    return [f for f in found if f is not None]


def grouped(findings: list[Finding]) -> list[dict[str, Any]]:
    """Group findings by rule, in the order of RULE_TITLES (problems and hints alike)."""
    return [{"rule": rule, "title": title, "findings": group}
            for rule, title in RULE_TITLES.items() if (group := [f for f in findings if f.rule == rule])]


def folder_report(conn: sqlite3.Connection, rules: Rules) -> dict[str, Any]:
    """Build the Folder check page: per place (source) of a game library its findings, then spellings across them.

    A place's layout comes from its [[library]] block (matched by path); without one it is read as at-folders.
    """
    by_source: dict[int, dict[str, list[sqlite3.Row]]] = {}
    for row in game_releases(conn):
        by_source.setdefault(row["source_id"], {}).setdefault(row["title"], []).append(row)
    notes: dict[int, list[Finding]] = {}
    for n in conn.execute("SELECT source_id, path, kind, message FROM notes ORDER BY path COLLATE NOCASE"):
        message = n["message"] or NOTE_TEXT.get(n["kind"]) or n["kind"]
        notes.setdefault(n["source_id"], []).append(Finding(n["kind"], n["path"], message))
    places = []
    titles = []
    for src in conn.execute("SELECT id, label, root_path, last_snapshot_at FROM sources"
                            " ORDER BY label COLLATE NOCASE, id"):
        games = by_source.get(src["id"], {})
        if not games and src["id"] not in notes:
            continue
        layout = rules.layouts.get(src["root_path"] or "", "at-folders")
        findings = [f for title, rows in games.items() for f in check_game(title, rows, layout, rules)]
        findings += notes.get(src["id"], [])
        titles.append((src["label"], list(games)))
        places.append({"id": src["id"], "name": src["label"], "where": src["root_path"] or "", "layout": layout,
                       "snapshot": src["last_snapshot_at"], "games": len(games),
                       "problems": sum(not f.hint for f in findings), "hints": sum(f.hint for f in findings),
                       "groups": grouped(findings)})
    spelling = spelling_findings(titles) if len(titles) > 1 else []
    return {"places": places, "spelling": spelling, "spelling_title": RULE_TITLES["spelling"]}


@router.get("/admin/folders", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def folders_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Folder check page."""
    return templates.TemplateResponse(request, "folders.html", folder_report(conn, request.app.state.rules))
