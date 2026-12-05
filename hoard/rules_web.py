"""The admin's Rules and Folder check pages: what each rule matched, and which game folders do not follow the rules.

Both read what the folder agents last reported (releases and notes) with the server's rules; nothing touches the
disk. The judging is shared with the agent's --check (modules/folder_check.py), so the page and the report agree.
"""
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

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
from modules.folder_names import KIND_ROLE, XTRA_NAMES, xtra_tag
from modules.release_words import PRIORITY, word_hits
from modules.rule_tables import folder_rules, word_rules, xtra_rules

from .admin_auth import ADMIN
from .classify import Rules
from .deps import get_conn
from .web import templates

router = APIRouter()

# How many games a rule row names as examples.
EXAMPLES = 3
# What a role is called on the game page (its section).
ROLE_LABEL = {"main": "Game", "dlc": "DLC", "update": "Update", "extra": "Extra"}
# What the agent's notes say when they carry no message of their own.
NOTE_TEXT = {"empty": "empty folder (no files inside)", "loose-file": "a file where only folders are expected (not scanned)"}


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


def _word_of(rule: str | None) -> str | None:
    """Return the release word a rule names ('word fix (weak)' is fix), or None for another rule."""
    if not rule or not rule.startswith("word "):
        return None
    return rule[5:].removesuffix(" (weak)")


def _xtra_key(name: str) -> str:
    """Return how a name inside @Xtra is looked up: lower case, spaces squashed (as xtra_tag does)."""
    return " ".join(name.lower().split())


def rules_report(rows: Iterable[sqlite3.Row], rules: Rules) -> dict[str, Any]:
    """Build the Rules page: every rule with its matches, what nothing matched, weak guesses and conflicts."""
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
        folder = row["folder"]
        if folder is not None:
            known = folder in rules.kinds
            (at if known else unknown_at).setdefault(folder, Tally()).add(row)
            if folder in XTRA_NAMES:
                key = _xtra_key(row["label"])
                if xtra_tag(key):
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

    def table(found: list[tuple[str, str, str]], tallies: dict[str, Tally]) -> list[dict[str, Any]]:
        """Pair each rule (name, kind, where from) with its tally and its kind as the page names it."""
        return [{"name": name, "kind": kind, "becomes": kind_label(kind, name), "source": source,
                 "tally": tallies.get(name, Tally())} for name, kind, source in found]

    return {
        "at": table(folder_rules(rules.folders), at),
        "unknown_at": [{"name": n, "tally": t, "tip": suggest_name(n, rules.kinds)}
                       for n, t in sorted(unknown_at.items(), key=lambda kv: -kv[1].count)],
        "xtra": [{"name": name, "tag": tag, "tally": xtra.get(name, Tally())} for name, tag, _ in xtra_rules()],
        "unknown_xtra": [{"name": unknown_names[k], "tally": t}
                         for k, t in sorted(unknown_xtra.items(), key=lambda kv: (-kv[1].count, kv[0]))],
        "words": table(word_rules(rules.words), words),
        "no_word": no_word,
        "weak": weak,
        "conflicts": conflicts,
        "priority": [kind_label(k) for k in PRIORITY],
    }


@router.get("/admin/rules", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def rules_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Rules page."""
    report = rules_report(game_releases(conn), request.app.state.rules)
    return templates.TemplateResponse(request, "rules.html", report)


# --- Folder check ---------------------------------------------------------------------------------------------------

def _whole_folder(row: sqlite3.Row) -> bool:
    """Say whether a release is its whole @ folder (a `bundle` name such as @GOG: installers and their parts)."""
    path = json.loads(row["location"] or "{}").get("path", "")
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] == f"@{row['folder']}"


def check_game(title: str, rows: list[sqlite3.Row], layout: str, rules: Rules) -> list[Finding]:
    """Judge one game folder from its releases, as the agent's --check judges the folders themselves.

    at-folders expects only @ folders; children expects Scene release folders, with @ folders (@Xtra) next to them.
    """
    found: list[Finding | None] = []
    ats = sorted({r["folder"] for r in rows if r["folder"] is not None}, key=str.casefold)
    for folder in ats:
        found.append(judge_at_name(f"{title}/@{folder}", folder, rules.kinds))
    plain = []
    for r in rows:
        folder = r["folder"]
        if folder is None:
            plain.append(r)
        elif folder in XTRA_NAMES:
            found.append(judge_xtra_entry(f"{title}/@{folder}/{r['label']}", r["label"]))
        elif rules.kinds.get(folder, "origin") == "origin" and not _whole_folder(r):
            found.append(judge_entry(f"{title}/@{folder}/{r['label']}", r["label"], folder, title, rules.kinds,
                                     rules.words))
    if layout == "children":
        found += [judge_release(f"{title}/{r['label']}", r["label"], title, rules.words)[1] for r in plain]
    elif plain and not ats:
        found.append(Finding("no-at-folder", title, "no @ folder; it holds: "
                             + ", ".join(r["label"] for r in plain[:4])))
    else:
        found += [judge_outside(f"{title}/{r['label']}", r["label"], rules.kinds) for r in plain]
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
