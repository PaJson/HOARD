"""Check library folders against HOARD's folder rules. Reads folder names only; never changes a file.

It lists the @ folder names in use (with the kind each one has), then the folders that do not follow the rules
(judged by modules/folder_check.py, which the server's Folder check page uses too). It knows the built-in rules
only: the admin's own rules live on the server. It goes no deeper than the entries inside an @ folder.
"""
import os
from dataclasses import dataclass, field

from modules.folder_check import (
    IGNORED_FILES,
    RULE_TITLES,
    Finding,
    judge_at_name,
    judge_entry,
    judge_outside,
    judge_release,
    judge_xtra_entry,
    spelling_findings,
)
from modules.folder_names import ALIASES, XTRA_NAMES, default_kinds, xtra_tag

from .scanner import GAME_LAYOUTS, MEDIA_LAYOUTS, Library, ScanError, _listdir, _loose_file

# The built-in @ names (name -> kind) and no changes to the release words.
KINDS = default_kinds()
WORDS: dict[str, str] = {}


@dataclass
class LibraryCheck:
    """The result for one library: game folders seen, games per @ name and the findings."""
    lib: Library
    games: int = 0
    # The names of the game folders, for comparing spellings across libraries.
    game_names: list[str] = field(default_factory=list)
    names: dict[str, list[str]] = field(default_factory=dict)
    # Names inside @Xtra -> the games that use them.
    xtra: dict[str, list[str]] = field(default_factory=dict)
    # Scene layout: how many release names read as each kind ("main" = the game itself).
    release_kinds: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    def add(self, rule: str, path: str, message: str, hint: bool = False) -> None:
        """Record one finding."""
        self.findings.append(Finding(rule, path, message, hint))

    def keep(self, finding: Finding | None) -> None:
        """Record a finding a judge returned, if any."""
        if finding is not None:
            self.findings.append(finding)


def _wanted(entry: os.DirEntry[str]) -> bool:
    """Say whether an entry counts: not a link file and not a file every folder may hold (desktop.ini)."""
    return not _loose_file(entry) and entry.name.lower() not in IGNORED_FILES


def check_at_folder(chk: LibraryCheck, game: str, at: os.DirEntry[str]) -> None:
    """Check one @ folder of a game: its name, whether it is empty, and what its entries look like."""
    lib = chk.lib
    name = at.name[1:]
    path = f"{game}/{at.name}"
    chk.names.setdefault(name, []).append(game)
    chk.keep(judge_at_name(path, name, KINDS))
    children = _listdir(at.path)
    if not children:
        chk.add("empty", path, "empty @ folder")
    if name in XTRA_NAMES:
        for child in filter(_wanted, children):
            chk.xtra.setdefault(child.name, []).append(game)
            chk.keep(judge_xtra_entry(f"{path}/{child.name}", child.name))
    # Only folders that hold the game itself are searched; a bundled one (GOG) is one release.
    elif KINDS.get(name, "origin") == "origin" and name not in lib.bundle:
        for child in filter(_wanted, children):
            chk.keep(judge_entry(f"{path}/{child.name}", child.name, name, game, WORDS))


def check_game(chk: LibraryCheck, game: os.DirEntry[str]) -> None:
    """Check one game folder: its @ folders, and its other folders as the layout expects them.

    at-folders expects only @ folders (another folder is misplaced); children expects Scene release folders,
    with @ folders (@Xtra) allowed next to them.
    """
    lib = chk.lib
    entries = _listdir(game.path)
    ats = [e for e in entries if e.name.startswith("@") and e.is_dir()]
    rest = [e for e in entries if e not in ats and _wanted(e)]
    for at in ats:
        check_at_folder(chk, game.name, at)
    if not entries:
        chk.add("empty", game.name, "empty game folder")
        return
    if lib.layout == "children":
        releases = [e for e in rest if e.is_dir()]
        if not releases and not ats:
            chk.add("empty", game.name, "no release folder inside")
        for entry in releases:
            read_as, finding = judge_release(f"{game.name}/{entry.name}", entry.name, game.name, WORDS)
            chk.release_kinds[read_as] = chk.release_kinds.get(read_as, 0) + 1
            chk.keep(finding)
        for entry in rest:
            if not entry.is_dir():
                chk.add("loose-file", f"{game.name}/{entry.name}", "a file next to the release folders")
        return
    if not ats and rest:
        chk.add("no-at-folder", game.name, "no @ folder; it holds: " + ", ".join(e.name for e in rest[:4]))
    for entry in (rest if ats else []):
        chk.keep(judge_outside(f"{game.name}/{entry.name}", entry.name))


def check_library(lib: Library) -> LibraryCheck:
    """Check one library; raise ScanError if its folder cannot be read."""
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    if lib.layout not in GAME_LAYOUTS:
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")
    chk = LibraryCheck(lib)
    for game in _listdir(lib.path):
        if not game.is_dir():
            if _wanted(game):
                chk.add("loose-file", game.name, "a file directly in the library folder, not in a game folder")
            continue
        chk.games += 1
        chk.game_names.append(game.name)
        check_game(chk, game)
    return chk


def print_library(chk: LibraryCheck) -> None:
    """Print one library: the @ names in use with their kind, then the findings grouped by rule."""
    print(f"\n== {chk.lib.name} ({chk.lib.path}): {chk.games} game folders ==")
    if chk.names:
        print("\n@ folder names in use:")
        for name, games in sorted(chk.names.items(), key=lambda kv: (-len(kv[1]), kv[0].lower())):
            kind = KINDS.get(name, "UNKNOWN")
            note = f"   rename to @{ALIASES[name]}" if name in ALIASES else ""
            print(f"  @{name:<14} {kind:<12} {len(games):>5} game{'' if len(games) == 1 else 's'}{note}")
    if chk.xtra:
        print("\nNames in @Xtra (the name gives the tag):")
        for name, games in sorted(chk.xtra.items(), key=lambda kv: (-len(kv[1]), kv[0].lower())):
            tag = xtra_tag(name) or "NO TAG"
            print(f"  {name[:28]:<28} {tag:<12} {len(games):>5} game{'' if len(games) == 1 else 's'}")
    if chk.release_kinds:
        print("\nRelease names read as:")
        for kind, count in sorted(chk.release_kinds.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {kind:<8} {count:>5}" + ("   (the game itself)" if kind == "main" else ""))
    problems = [f for f in chk.findings if not f.hint]
    hints = [f for f in chk.findings if f.hint]
    print(f"\n{len(problems)} problems, {len(hints)} hints" + ("" if chk.findings else ": all good"))
    for rule, title in RULE_TITLES.items():
        group = [f for f in chk.findings if f.rule == rule]
        if group:
            print(f"\n{title} ({len(group)}):")
            for f in group:
                print(f"  {f.path}\n      {f.message}")


def check_spelling(checks: list[LibraryCheck]) -> list[Finding]:
    """Find games whose folders are spelled differently (case or spaces) in the libraries."""
    return spelling_findings([(chk.lib.name, chk.game_names) for chk in checks])


def print_spelling(found: list[Finding]) -> None:
    """Print the spelling findings as a block of their own, after the libraries."""
    print("\n== Across the libraries ==")
    print(f"\n{len(found)} problems" + ("" if found else ": all good"))
    if found:
        print(f"\n{RULE_TITLES['spelling']} ({len(found)}):")
        for f in found:
            print(f"  {f.path}\n      {f.message}")


def run_check(libraries: list[Library]) -> bool:
    """Check every library and print the report; return True when there is no problem (hints do not count)."""
    ok = True
    checks = []
    for lib in libraries:
        if lib.layout in MEDIA_LAYOUTS:
            print(f"\n== {lib.name} ({lib.path}): not checked, the check knows game folders only ==")
            continue
        try:
            chk = check_library(lib)
        except ScanError as e:
            print(f"Check failed: {e}")
            return False
        checks.append(chk)
        print_library(chk)
        ok = ok and not any(not f.hint for f in chk.findings)
    if len(checks) > 1:
        found = check_spelling(checks)
        print_spelling(found)
        ok = ok and not found
    return ok
