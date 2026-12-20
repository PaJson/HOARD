"""The admin's Rules and Folder check pages: the rule list and its matches, changes to it, folders that break it.

Both read what the folder agents last reported (releases and notes) with the server's rules; nothing touches the
disk. A change to the rules is previewed first (hoard/own_rules.py), then applied to every release at once. The
rule list can be exported, imported, reset to the template, and takes the template's new rules when offered.
"""
import json
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import db, events, layouts, libraries, matching, own_rules, rule_set
from .admin_auth import ADMIN
from .categories import MEDIA_IDS, item_url
from .classify import MATCHES, ROLES, SCOPES, Rules, release_words, scope_of, tokens_of
from .deps import get_conn
from .folder_check import (
    RULE_TITLES,
    Finding,
    catalog_name_findings,
    folder_name,
    judge_at_name,
    judge_entry,
    judge_outside,
    judge_release,
    judge_xtra_entry,
    spelling_findings,
    suggest_name,
)
from .grouping import copy_key, title_keys
from .web import templates

router = APIRouter()

# How many games a rule row names as examples.
EXAMPLES = 3
# How many releases a preview lists (it always counts them all).
SHOWN = 300
# Words no rule knows: listed when they appear in the releases of at least this many games, at most WORDS of them.
WORD_GAMES = 3
WORDS = 40
# What a role is called on the game page (its section).
ROLE_LABEL = {"main": "Game", "dlc": "DLC", "update": "Update", "extra": "Extra"}
# The heading of each scope's list on the Rules page.
SECTION_TITLES = {"at": "Group folder names", "xtra": "Names in an extras folder",
                  "release": "Release names (not in a group folder)"}
# What the agent's notes say when they carry no message of their own.
NOTE_TEXT = {"empty": "empty folder (no files inside)", "loose-file": "a file where only folders are expected (not scanned)"}


def role_label(role: str, tag: str | None) -> str:
    """Say what a stored role and tag are called: Update, or Extra: patch."""
    return f"{ROLE_LABEL[role]}: {tag}" if tag else ROLE_LABEL[role]


@dataclass
class Tally:
    """How many releases a rule decided, and a few games as examples (item id, title, release name)."""
    count: int = 0
    examples: list[tuple[int, str, str]] = field(default_factory=list)
    games: set[int] = field(default_factory=set)

    def add(self, row: sqlite3.Row) -> None:
        """Count one release; keep it as an example while there are few and its game is not one yet."""
        self.count += 1
        if len(self.examples) < EXAMPLES and row["item"] not in self.games:
            self.examples.append((row["item"], row["title"], row["label"]))
        self.games.add(row["item"])


def game_releases(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return the releases of the current games that a rule decided, with their game's id, title and source."""
    return conn.execute(
        "SELECT r.folder, r.label, r.rule, r.rule_id, r.role, r.tag, r.location, i.id AS item, i.title, i.source_id"
        " FROM releases r JOIN items i ON i.id = r.item_id"
        " WHERE i.missing_since IS NULL AND i.category = 'games' AND r.decided_by = 'rule'"
        " ORDER BY i.title COLLATE NOCASE, r.label COLLATE NOCASE").fetchall()


def unknown_words(rows: Iterable[sqlite3.Row], rules: Rules) -> list[dict[str, Any]]:
    """Return the words of release names (without @) that no word rule knows, by how many games have them.

    Words with digits (versions, years), short ones and words of any game's title are left out; so is a word only
    one or two games have, which is mostly part of a title spelled another way.
    """
    rows = list(rows)
    word_rules = [r for r in rules.rules if r.scope == "release" and r.match == "word"]
    title_words = {w for row in rows for w in tokens_of(row["title"])}
    seen: dict[str, Tally] = {}
    for row in (r for r in rows if r["folder"] is None):
        for word in set(release_words(row["label"], row["title"])) - title_words:
            if len(word) >= 3 and word.isalpha():
                seen.setdefault(word, Tally()).add(row)
    known = {w for w in seen if any(r.matching_word([w]) for r in word_rules)}
    found = [{"word": w, "tally": t} for w, t in seen.items() if w not in known and len(t.games) >= WORD_GAMES]
    return sorted(found, key=lambda f: (-len(f["tally"].games), f["word"]))[:WORDS]


def rules_report(rows: list[sqlite3.Row], rules: Rules) -> dict[str, Any]:
    """Build the Rules page: each scope's rules with their matches, and what to look at.

    What to look at: names no rule matched, decisions a rule asks to confirm, names several rules match
    (conflicts), and frequent words no rule knows.
    """
    tallies: dict[int, Tally] = {}
    unknown: dict[str, dict[str, Tally]] = {"at": {}, "xtra": {}}
    no_rule = Tally()
    confirm: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    looked: set[tuple[str, str, str]] = set()
    for row in rows:
        scope, name = scope_of(row["folder"], row["label"], rules)
        rule = rules.by_id.get(row["rule_id"] or 0)
        if rule is None:
            if scope == "release":
                no_rule.add(row)
            else:
                unknown[scope].setdefault(name, Tally()).add(row)
        else:
            tallies.setdefault(rule.id, Tally()).add(row)
            if rule.confirm:
                confirm.append({"row": row, "rule": rule, "becomes": role_label(row["role"], row["tag"])})
        # A name several rules match, with different outcomes: the first decided. @ names count once.
        title = row["title"] if scope == "release" else ""
        if (scope, name, title) in looked:
            continue
        looked.add((scope, name, title))
        hits = rules.hits(scope, name, title)
        if len({h.rule.outcome() for h in hits}) > 1:
            conflicts.append({"row": row, "scope": scope, "name": name,
                              "hits": [(h.rule, h.word, role_label(*h.rule.outcome())) for h in hits]})

    sections = []
    for scope, title in SECTION_TITLES.items():
        mine = [r for r in rules.rules if r.scope == scope]
        sections.append({"scope": scope, "title": title, "rules": [
            {"rule": r, "place": n, "first": n == 1, "last": n == len(mine), "becomes": role_label(*r.outcome()),
             "tally": tallies.get(r.id, Tally())} for n, r in enumerate(mine, 1)]})
    return {
        "sections": sections,
        "unknown_at": [{"name": n, "tally": t, "tip": suggest_name(n, rules)}
                       for n, t in sorted(unknown["at"].items(), key=lambda kv: -kv[1].count)],
        "unknown_xtra": [{"name": n, "tally": t}
                         for n, t in sorted(unknown["xtra"].items(), key=lambda kv: (-kv[1].count, kv[0].casefold()))],
        "no_rule": no_rule,
        "confirm": confirm,
        "conflicts": conflicts,
        "words": unknown_words(rows, rules),
        "scopes": SCOPES, "matches": MATCHES, "roles": {role: ROLE_LABEL[role] for role in ROLES},
    }


def tag_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return every tag with its name and how many releases have it (tags in use but unnamed too)."""
    counts = dict(conn.execute("SELECT tag, COUNT(*) FROM releases WHERE tag IS NOT NULL GROUP BY tag").fetchall())
    names = own_rules.tag_names(conn)
    return [{"tag": t, "label": names.get(t, ""), "count": counts.get(t, 0)}
            for t in sorted(set(names) | set(counts))]


def _form_rule(request: Request, rules: Rules) -> dict[str, Any]:
    """Return what the add/edit form starts with: a rule to edit (?edit=3) or fields from the address."""
    q = request.query_params
    edit = rules.by_id.get(int(q["edit"])) if q.get("edit", "").isdigit() else None
    if edit is not None:
        return {"id": edit.id, "scope": edit.scope, "match": edit.match, "pattern": edit.pattern, "role": edit.role,
                "tag": edit.tag or "", "confirm": edit.confirm, "advice": edit.advice or "", "entries": edit.entries}
    return {"id": 0, "scope": q.get("scope", "release"), "match": q.get("match", "word"),
            "pattern": q.get("pattern", ""), "role": q.get("role", "extra"), "tag": "", "confirm": False,
            "advice": "", "entries": False}


@router.get("/admin/rules", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def rules_page(request: Request, done: int | None = None,
               conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Rules page; `done` is how many releases the last applied change moved."""
    rules: Rules = request.app.state.rules
    template = rule_set.load_template()
    started = conn.execute("SELECT value FROM settings WHERE key = 'rules_template'").fetchone()
    report = rules_report(game_releases(conn), rules)
    return templates.TemplateResponse(request, "rules.html", report | {
        "done": done, "form": _form_rule(request, rules), "tags": tag_rows(conn),
        "suggestions": own_rules.suggestions(conn, rules), "rule_text": own_rules.rule_text,
        "template_version": template.version, "started_from": started[0] if started else None,
        "markers": group_markers(conn)})


def group_markers(conn: sqlite3.Connection) -> list[tuple[str, list[str]]]:
    """Return each group marker the game layouts use, with the layouts that use it: [('@', ['group-folders', ...])]."""
    found: dict[str, list[str]] = {}
    for name, layout in layouts.load(conn).items():
        if layout.kind == "games":
            for marker in dict.fromkeys(p.marker for p in layout.game_patterns() if p.marker):
                found.setdefault(marker, []).append(name)
    return sorted(found.items())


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
    after = Rules(tuple(own_rules.changed(rules, change)))
    moves = own_rules.preview(conn, after)
    shown = [{"item": m["row"]["item"], "title": m["row"]["title"], "label": m["row"]["label"],
              "category": m["row"]["category"],
              "before": role_label(m["row"]["role"], m["row"]["tag"]), "after": role_label(m["after"].role, m["after"].tag),
              "origin": (m["row"]["origin"], m["after"].origin)} for m in moves[:SHOWN]]
    return templates.TemplateResponse(request, "rules_preview.html", {
        "text": own_rules.describe(change, rules), "fields": change.form(), "moves": shown, "total": len(moves)})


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
    request.app.state.rules = own_rules.apply_change(conn, change, rules)
    moved = own_rules.reclassify(conn, request.app.state.rules)
    _refresh_tags(conn)
    return RedirectResponse(f"/admin/rules?done={moved}#rules", status_code=303)


def _refresh_tags(conn: sqlite3.Connection) -> None:
    """Load the tag names the pages and notifications use again."""
    names = own_rules.tag_names(conn)
    events.TAG_NAMES.clear()
    events.TAG_NAMES.update(names)


@router.post("/admin/rules/ignore", include_in_schema=False, dependencies=ADMIN)
async def ignore_suggestion(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Ignore one of the template's suggestions (no release moves, so no preview)."""
    from .review import form

    own_rules.ignore(conn, (await form(request)).get("key", ""))
    request.app.state.rules = own_rules.read_rules(conn)
    return RedirectResponse("/admin/rules#template", status_code=303)


@router.post("/admin/rules/tag", include_in_schema=False, dependencies=ADMIN)
async def name_tag(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Name a tag, a new one or one already known (no release moves, so no preview)."""
    from .review import form

    fields = await form(request)
    try:
        own_rules.set_tag(conn, fields.get("tag", "").strip().lower(), fields.get("label", ""))
    except ValueError as e:
        return _preview_error(request, str(e))
    _refresh_tags(conn)
    return RedirectResponse("/admin/rules#tags", status_code=303)


@router.get("/admin/rules/export", include_in_schema=False, dependencies=ADMIN)
def export_rules(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Download the rule list and the tag names as a TOML file, to import here later or in another HOARD."""
    text = rule_set.dump(request.app.state.rules.rules, own_rules.tag_names(conn))
    name = f"hoard-rules-{date.today().isoformat()}.toml"
    return Response(text, media_type="application/toml; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --- Folder check ---------------------------------------------------------------------------------------------------

def _where(row: sqlite3.Row) -> tuple[list[str], bool]:
    """Return a release's path split in folder names, and whether it is a folder."""
    location = json.loads(row["location"] or "{}")
    return location.get("path", "").replace("\\", "/").rstrip("/").split("/"), bool(location.get("is_dir", True))


def _whole_folder(row: sqlite3.Row) -> bool:
    """Say whether a release is its whole group folder (a `bundle` name such as @GOG: installers and their parts).

    An entry of a group is named by itself; the whole folder is named by the group without its marker.
    """
    return row["folder"] is not None and _where(row)[0][-1] != row["label"]


def _group_name(row: sqlite3.Row) -> str:
    """Return the full name of the group folder a release sits in (@GOG), marker and all, read from its path.

    A path that does not show it (a store agent's) gives the @ marker, the only one before layouts were editable.
    """
    parts = _where(row)[0]
    name = parts[-1] if _whole_folder(row) else parts[-2] if len(parts) > 1 else ""
    folder = row["folder"]
    return name if name.endswith(folder) and len(name) > len(folder) else f"@{folder}"


def _origin_folder(folder: str, rules: Rules) -> bool:
    """Say whether an @ folder holds the game itself (its rule says so, or no rule knows it)."""
    hit = rules.first("at", folder)
    return hit is None or hit.rule.role == "main"


def check_game(title: str, rows: list[sqlite3.Row], layout: layouts.Layout, rules: Rules) -> list[Finding]:
    """Judge one game folder from its releases, by the mode of the layout's pattern that took each.

    A release straight in the game folder by an expected pattern is read as a Scene release name; by another, or
    none (anything else), it is misplaced. A group folder by an unexpected pattern is reported too. A misplaced
    pattern's advice replaces the generic text (`{name}` is the folder's name).
    """
    found: list[Finding | None] = []
    patterns = layout.game_patterns()
    groups = sorted({(r["folder"], _group_name(r)) for r in rows if r["folder"] is not None},
                    key=lambda g: g[1].casefold())
    ats = [folder for folder, _name in groups]
    marker = layout.marker
    found += [judge_at_name(f"{title}/{name}", folder, rules, marker) for folder, name in groups]
    for folder, name in groups:
        pattern = layouts.pattern_of(name, True, patterns)
        if pattern is not None and not pattern.expected:
            found.append(Finding("unexpected-group", f"{title}/{name}",
                                 pattern.advice.replace("{name}", name) or
                                 f"the layout {layout.name} reads {pattern.text} but does not expect it"))
    for r in rows:
        folder = r["folder"]
        if scope_of(folder, r["label"], rules)[0] == "xtra":
            found.append(judge_xtra_entry(f"{title}/{_group_name(r)}/{r['label']}", r["label"], rules))
        elif folder is not None and _origin_folder(folder, rules) and not _whole_folder(r):
            found.append(judge_entry(f"{title}/{_group_name(r)}/{r['label']}", r["label"], folder, title, rules,
                                     marker))
    plain = [r for r in rows if r["folder"] is None]
    marks = [bool((p := layouts.pattern_of(None, _where(r)[1], patterns)) and p.expected) for r in plain]
    found += [judge_release(f"{title}/{r['label']}", r["label"], title, rules)
              for r, ok in zip(plain, marks, strict=True) if ok]
    misplaced = [r for r, ok in zip(plain, marks, strict=True) if not ok]
    advice = [(p.advice.replace("{name}", r["label"]) if (p := layouts.pattern_of(None, _where(r)[1], patterns)) else "")
              for r in misplaced]
    if misplaced and not ats:
        found.append(Finding("no-at-folder", title, advice[0] or "no group folder; it holds: "
                             + ", ".join(r["label"] for r in misplaced[:4])))
    else:
        for r, tip in zip(misplaced, advice, strict=True):
            finding = judge_outside(f"{title}/{r['label']}", r["label"], rules, marker)
            found.append(replace(finding, message=tip) if tip else finding)
    return [f for f in found if f is not None]


def grouped(findings: list[Finding]) -> list[dict[str, Any]]:
    """Group findings by rule, in the order of RULE_TITLES (problems and hints alike)."""
    return [{"rule": rule, "title": title, "findings": group}
            for rule, title in RULE_TITLES.items() if (group := [f for f in findings if f.rule == rule])]


def folder_report(conn: sqlite3.Connection, rules: Rules) -> dict[str, Any]:
    """Build the Folder check page: per place (source) of a game library its findings, then spellings across them.

    A place's layout is set on the Admin page; a place without one (not a folder) is judged with the first template layout.
    """
    known = layouts.load(conn)
    fallback = layouts.TEMPLATE[0]
    by_source: dict[int, dict[str, list[sqlite3.Row]]] = {}
    for row in game_releases(conn):
        by_source.setdefault(row["source_id"], {}).setdefault(row["title"], []).append(row)
    notes: dict[int, list[Finding]] = {}
    # A note's path starts with its game folder; when that folder is an item of the place, the note links to it.
    live = {(r["source_id"], r["key"]): (r["category"], r["id"]) for r in conn.execute(
        "SELECT id, source_id, key, category FROM items WHERE missing_since IS NULL")}
    for n in conn.execute("SELECT source_id, path, kind, message FROM notes ORDER BY path COLLATE NOCASE"):
        message = n["message"] or NOTE_TEXT.get(n["kind"]) or n["kind"]
        category, item = live.get((n["source_id"], "folder:" + n["path"].replace("\\", "/").split("/")[0]), (None, None))
        notes.setdefault(n["source_id"], []).append(Finding(
            n["kind"], n["path"], message, hint=n["kind"].startswith("gog-"),
            url=item_url(category, item) if category else None))
    no_id = media_without_id(conn)
    differs = name_hints(conn, ("games", "movies", "tv"))
    places = []
    titles = []
    rank = {name: n for n, name in enumerate(libraries.order(conn))}
    for src in sorted(conn.execute("SELECT id, label, root_path, layout, last_snapshot_at FROM sources"),
                      key=lambda r: (rank[r["label"]], r["id"])):
        games = by_source.get(src["id"], {})
        layout = known.get(src["layout"] or "")
        media = no_id.get(src["id"], []) if layout is not None and layout.kind != "games" else None
        if media is not None and layout is not None and not layout.ids:
            media = []  # ids in names are not read here, so a name without one is no finding
        if media is not None:
            # A movies or shows place: what the check knows there is whether a folder has an id.
            findings = media + differs.get(src["id"], []) + notes.get(src["id"], [])
            count = media_count(conn, src["id"])
        else:
            if not games and src["id"] not in notes:
                continue
            findings = [replace(f, url=item_url("games", rows[0]["item"]))
                        for title, rows in games.items() for f in check_game(title, rows, layout or fallback, rules)]
            findings += differs.get(src["id"], []) + notes.get(src["id"], [])
            titles.append((src["label"], list(games)))
            count = len(games)
        places.append({"id": src["id"], "name": src["label"], "where": src["root_path"] or "", "layout": src["layout"] or "",
                       "snapshot": src["last_snapshot_at"], "games": count, "noun": "folder" if media is not None
                       else "game folder", "problems": sum(not f.hint for f in findings),
                       "hints": sum(f.hint for f in findings), "groups": grouped(findings)})
    across = spelling_findings(titles) if len(titles) > 1 else []
    across += catalog_name_findings(catalog_groups(conn))
    return {"places": places, "across": grouped(across)}


def media_count(conn: sqlite3.Connection, source_id: int) -> int:
    """Return how many current movie or show folders a place holds."""
    return conn.execute("SELECT COUNT(*) FROM items WHERE source_id = ? AND missing_since IS NULL",
                        (source_id,)).fetchone()[0]


def media_without_id(conn: sqlite3.Connection) -> dict[int, list[Finding]]:
    """Return per source its current movie and show folders that carry no id, so no catalog looks them up."""
    found: dict[int, list[Finding]] = {}
    for r in conn.execute("SELECT id, source_id, key, category, title, external_ids FROM items WHERE missing_since IS NULL"
                          " AND category IN ('movies', 'tv') ORDER BY title COLLATE NOCASE"):
        ids = json.loads(r["external_ids"] or "{}")
        if not any(ids.get(s) for s in MEDIA_IDS):
            path = r["key"].removeprefix("folder:")
            found.setdefault(r["source_id"], []).append(Finding(
                "no-id", path, "no {tmdb-N}, {tvdb-N} or {imdb-ttN} in its name: add one to have it looked up",
                url=item_url(r["category"], r["id"])))
    return found


def matched_titles(conn: sqlite3.Connection) -> dict[tuple[str, tuple[str, str]], tuple[str, str | None]]:
    """Return per matched game, movie or show (category, (system, id)) its catalog title and original title.

    Games are keyed by their IGDB game (a split-off one by its title), movies and shows by their id (a name-matched
    one by its TMDB entry).
    """
    games = title_keys(conn, "games")
    titles: dict[tuple[str, tuple[str, str]], tuple[str, str | None]] = {}
    for w in conn.execute("SELECT w.category, w.group_key, w.title, w.original_title, e.value AS igdb, t.value AS tmdb"
                          " FROM works w LEFT JOIN external_ids e ON e.work_id = w.id AND e.system = 'igdb'"
                          " LEFT JOIN external_ids t ON t.work_id = w.id AND t.system = 'tmdb'"
                          " WHERE w.status = 'matched' AND w.title IS NOT NULL"):
        if w["category"] == "games":
            if w["igdb"]:
                key = games.get(w["group_key"], ("title", w["group_key"]))
                titles[("games", key)] = (w["title"], w["original_title"])
        else:
            system, _, value = w["group_key"].partition(":")
            if system == "title":
                # Found by name: its copies are keyed by the TMDB entry (grouping.title_keys).
                system, value = "tmdb", w["tmdb"] or ""
            titles[(w["category"], (system, value))] = (w["title"], w["original_title"])
    return titles


def catalog_groups(conn: sqlite3.Connection) -> list[tuple[str, list[tuple[str, str]]]]:
    """Return every title a catalog matched with its current folders: (catalog title, [(library, folder name)]).

    Games are joined by their IGDB game, movies and shows by their id; the original-language title comes first.
    """
    keys = {c: title_keys(conn, c) for c in ("games", "movies", "tv")}
    titles = {key: original or title for key, (title, original) in matched_titles(conn).items()}
    groups: dict[tuple[str, tuple[str, str]], list[tuple[str, str]]] = {}
    for r in conn.execute("SELECT i.category, i.title, i.external_ids, s.label FROM items i"
                          " JOIN sources s ON s.id = i.source_id WHERE i.missing_since IS NULL"
                          " AND i.category IN ('games', 'movies', 'tv')"):
        key = (r["category"], copy_key(keys[r["category"]], r["category"], r["title"], r["external_ids"]))
        if key in titles:
            groups.setdefault(key, []).append((r["label"], r["title"]))
    return [(titles[key], folders) for key, folders in groups.items()]


def name_hints(conn: sqlite3.Connection, categories: tuple[str, ...]) -> dict[int, list[Finding]]:
    """Return per source the folders whose name is neither of the catalog's two titles (hints).

    Only folders a catalog matched are judged. Case, accents, punctuation and a note in brackets (a movie's year) do
    not count; a game's edition words do not either, since editions live inside the plain game's folder. A different
    name can also mean a wrong match or id, so each hint names the catalog's entry.
    """
    keys = {c: title_keys(conn, c) for c in categories}
    titles = matched_titles(conn)
    found: dict[int, list[Finding]] = {}
    marks = ",".join("?" * len(categories))
    for r in conn.execute("SELECT id, source_id, key, category, title, external_ids FROM items WHERE missing_since IS NULL"
                          f" AND category IN ({marks}) ORDER BY title COLLATE NOCASE", categories):
        names = titles.get((r["category"], copy_key(keys[r["category"]], r["category"], r["title"], r["external_ids"])))
        if names is None:
            continue
        term = matching.search_term(r["title"])
        drop = r["category"] == "games"
        if matching.normalize(term, drop) in {matching.normalize(n, drop) for n in names if n}:
            continue
        shown = names[0] if not names[1] or names[1] == names[0] else f"{names[0]}” or “{names[1]}"
        wanted = folder_name(names[1] or names[0])
        advice = (f"check that the match is the right one (Change on its page), or rename the folder to '{wanted}'"
                  if drop else
                  f"check that the id is the right one, or rename the folder to start with '{wanted}'"
                  " (keep the year and the id)")
        found.setdefault(r["source_id"], []).append(Finding(
            "catalog-differs", r["key"].removeprefix("folder:"), f"the catalog calls this “{shown}”: {advice}",
            hint=True, url=item_url(r["category"], r["id"])))
    return found


# How long the top bar's Folder check count is reused before it is worked out again (seconds). Writes through the
# server clear it at once (see the middleware in hoard/main.py); this covers what the lookup worker changes.
PROBLEMS_TTL = 60


def folder_problems(request: Request) -> int:
    """Return how many problems the Folder check finds (shown next to Folders in the top bar), cached briefly.

    The check judges every release in Python, too much to repeat on each page; the count is kept on `app.state` as
    (time, number) and dropped by any change request or when it is older than PROBLEMS_TTL.
    """
    state = request.app.state
    cached = getattr(state, "folder_problems", None)
    now = time.monotonic()
    if cached is not None and now - cached[0] < PROBLEMS_TTL:
        return cached[1]
    with closing(db.connect(state.db_path)) as conn:
        report = folder_report(conn, state.rules)
    count = sum(p["problems"] for p in report["places"])
    count += sum(len(g["findings"]) for g in report["across"])
    state.folder_problems = (now, count)
    return count


templates.env.globals["folder_problems"] = folder_problems


@router.get("/admin/folders", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def folders_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Folder check page."""
    return templates.TemplateResponse(request, "folders.html", folder_report(conn, request.app.state.rules))

