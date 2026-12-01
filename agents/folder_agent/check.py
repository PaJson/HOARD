"""Check library folders against HOARD's folder rules. Reads folder names only; never changes a file.

It lists the @ folder names in use (with the kind each one has), then the folders that do not
follow the rules. It goes no deeper than the entries inside an @ folder, so it is cheap on a share.
"""
import difflib
import os
import re
from dataclasses import dataclass, field

from .kinds import CANONICAL
from .scanner import Library, ScanError, _listdir, _loose_file

# Files that are neither a game nor worth a remark.
IGNORED_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}

# A folder or entry named like this belongs in the matching kind's @ folder (compared without
# case, spaces and punctuation).
WORD_KIND = {
    "patch": "patch", "patches": "patch", "update": "update", "updates": "update",
    "dlc": "dlc", "dlcs": "dlc", "crack": "crack", "cracks": "crack", "keygen": "crack",
    "keygens": "crack", "xtra": "extra", "xtras": "extra", "extra": "extra", "extras": "extra",
    "tool": "extra", "tools": "extra", "dox": "doc", "doc": "doc", "docs": "doc",
    "manual": "doc", "manuals": "doc", "howto": "doc", "tutorial": "doc", "tutorials": "doc",
}

# A word inside a release-style name (The.Sims.3.Update.1.67-GROUP) hints at what it is.
HINT_KIND = {"update": "update", "patch": "patch", "hotfix": "patch", "dlc": "dlc", "crack": "crack",
             "keygen": "crack", "tool": "extra", "tools": "extra", "ost": "extra", "soundtrack": "extra",
             "artbook": "extra", "manual": "doc"}

RULE_TITLES = {
    "unknown-folder": "@ folder with a name HOARD does not know",
    "role-in-origin": "Folder inside an origin folder that looks like its own kind",
    "outside-at-folder": "Entry next to the @ folders (the scanner ignores it)",
    "no-at-folder": "Game folder without any @ folder (the scanner ignores it)",
    "loose-file": "Loose file where only folders are expected (ignored)",
    "empty": "Empty folder",
    "name-hint": "Name suggests a different kind (hint only)",
}


@dataclass
class Finding:
    """One thing that does not follow the rules: which rule, where, and what to do."""
    rule: str
    path: str
    message: str
    hint: bool = False


@dataclass
class LibraryCheck:
    """The result for one library: game folders seen, games per @ name and the findings."""
    lib: Library
    games: int = 0
    names: dict[str, list[str]] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    def add(self, rule: str, path: str, message: str, hint: bool = False) -> None:
        """Record one finding."""
        self.findings.append(Finding(rule, path, message, hint))


def squash(name: str) -> str:
    """Lower-case a name and drop everything but letters and digits, so 'Key-Gens' equals 'keygens'."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def folder_for(kind: str, kinds: dict[str, str]) -> str:
    """Return the @ folder name to use for a kind: the configured one if any, else the usual name."""
    configured = [name for name, k in kinds.items() if k == kind]
    usual = CANONICAL[kind]
    return usual if usual in configured or not configured else configured[0]


def suggest_name(origin: str, kinds: dict[str, str]) -> str:
    """Say what to do about an @ folder name HOARD does not know."""
    folded = {name.lower(): name for name in kinds}
    if origin.lower() in folded:
        return f"did you mean @{folded[origin.lower()]}? (names are case-sensitive)"
    close = difflib.get_close_matches(origin, list(kinds), n=1, cutoff=0.75)
    word_kind = WORD_KIND.get(squash(origin))
    if close:
        return f"did you mean @{close[0]}? Rename it, or add {origin} = \"{kinds[close[0]]}\" under [folders] in the config"
    if word_kind:
        return f"looks like a '{word_kind}' folder: add {origin} = \"{word_kind}\" under [folders] in the config"
    return f"add {origin} = \"<kind>\" under [folders] in the config (origin, patch, update, dlc, crack, extra or doc)"


def check_entry(chk: LibraryCheck, rel: str, name: str, parent: str, kinds: dict[str, str]) -> None:
    """Judge one entry inside an origin folder: a role-named folder, or a name that hints at a kind."""
    word_kind = WORD_KIND.get(squash(name))
    if word_kind:
        target = folder_for(word_kind, kinds)
        chk.add("role-in-origin", rel, f"'{name}' looks like a '{word_kind}' folder: move it to @{target}/ next to @{parent}")
        return
    for token in re.split(r"[^A-Za-z0-9]+", name):
        hinted = HINT_KIND.get(token.lower())
        if hinted:
            chk.add("name-hint", rel, f"contains '{token}': is it {hinted}? Then it belongs in @{folder_for(hinted, kinds)}/",
                    hint=True)
            return


def check_at_game(chk: LibraryCheck, game: os.DirEntry[str]) -> None:
    """Check <game>/@Origin/<entry>: @ names, role-named folders, loose entries and empty folders."""
    lib = chk.lib
    entries = _listdir(game.path)
    ats = [e for e in entries if e.name.startswith("@") and e.is_dir()]
    rest = [e for e in entries
            if e not in ats and not _loose_file(e) and e.name.lower() not in IGNORED_FILES]
    if not entries:
        chk.add("empty", game.name, "empty game folder")
    elif not ats and rest:
        chk.add("no-at-folder", game.name, "no @ folder; it holds: " + ", ".join(e.name for e in rest[:4]))
    for entry in (rest if ats else []):
        word_kind = WORD_KIND.get(squash(entry.name))
        tip = f"; it looks like a '{word_kind}' folder, put it in @{folder_for(word_kind, lib.kinds)}/" if word_kind else ""
        chk.add("outside-at-folder", f"{game.name}/{entry.name}", "not inside an @ folder" + tip)

    for at in ats:
        origin = at.name[1:]
        chk.names.setdefault(origin, []).append(game.name)
        kind = lib.kinds.get(origin)
        if kind is None:
            chk.add("unknown-folder", f"{game.name}/{at.name}", suggest_name(origin, lib.kinds))
        children = _listdir(at.path)
        if not children:
            chk.add("empty", f"{game.name}/{at.name}", "empty @ folder")
        # Only folders that hold the game itself are searched; a bundled one (GOG) is one version.
        if kind in (None, "origin") and origin not in lib.bundle:
            for child in children:
                if not _loose_file(child) and child.name.lower() not in IGNORED_FILES:
                    check_entry(chk, f"{game.name}/{at.name}/{child.name}", child.name, origin, lib.kinds)


def check_children_game(chk: LibraryCheck, game: os.DirEntry[str]) -> None:
    """Check <game>/<release> (the Scene layout): empty folders and loose files next to the releases."""
    entries = _listdir(game.path)
    if not any(e.is_dir() for e in entries):
        chk.add("empty", game.name, "no release folder inside")
    for entry in entries:
        if entry.is_file() and not _loose_file(entry) and entry.name.lower() not in IGNORED_FILES:
            chk.add("loose-file", f"{game.name}/{entry.name}", "a file next to the release folders")


def check_library(lib: Library) -> LibraryCheck:
    """Check one library; raise ScanError if its folder cannot be read."""
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    if lib.layout not in ("at-folders", "children"):
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")
    chk = LibraryCheck(lib)
    for game in _listdir(lib.path):
        if not game.is_dir():
            if not _loose_file(game) and game.name.lower() not in IGNORED_FILES:
                chk.add("loose-file", game.name, "a file directly in the library folder, not in a game folder")
            continue
        chk.games += 1
        (check_at_game if lib.layout == "at-folders" else check_children_game)(chk, game)
    return chk


def print_library(chk: LibraryCheck) -> None:
    """Print one library: the @ names in use with their kind, then the findings grouped by rule."""
    print(f"\n== {chk.lib.name} ({chk.lib.path}): {chk.games} game folders ==")
    if chk.names:
        print("\n@ folder names in use:")
        for name, games in sorted(chk.names.items(), key=lambda kv: (-len(kv[1]), kv[0].lower())):
            kind = chk.lib.kinds.get(name, "UNKNOWN")
            print(f"  @{name:<14} {kind:<8} {len(games):>5} game{'' if len(games) == 1 else 's'}")
    problems = [f for f in chk.findings if not f.hint]
    hints = [f for f in chk.findings if f.hint]
    print(f"\n{len(problems)} problems, {len(hints)} hints" + ("" if chk.findings else ": all good"))
    for rule, title in RULE_TITLES.items():
        group = [f for f in chk.findings if f.rule == rule]
        if group:
            print(f"\n{title} ({len(group)}):")
            for f in group:
                print(f"  {f.path}\n      {f.message}")


def run_check(libraries: list[Library]) -> bool:
    """Check every library and print the report; return True when there is no problem (hints do not count)."""
    ok = True
    for lib in libraries:
        try:
            chk = check_library(lib)
        except ScanError as e:
            print(f"Check failed: {e}")
            return False
        print_library(chk)
        ok = ok and not any(not f.hint for f in chk.findings)
    return ok
