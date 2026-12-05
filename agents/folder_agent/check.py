"""Check library folders against HOARD's folder rules. Reads folder names only; never changes a file.

It lists the @ folder names in use (with the kind each one has), then the folders that do not
follow the rules. It goes no deeper than the entries inside an @ folder, so it is cheap on a share.
"""
import difflib
import os
import re
from dataclasses import dataclass, field

from modules.folder_names import (
    ALIASES,
    CANONICAL,
    DEFAULT_KINDS,
    KIND_ROLE,
    XTRA_NAMES,
    belongs_in_xtra,
    xtra_tag,
)
from modules.release_words import guess_kind
from modules.titles import group_key

from .scanner import GAME_LAYOUTS, MEDIA_LAYOUTS, Library, ScanError, _listdir, _loose_file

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
    "mod": "extra", "mods": "extra", "requirement": "requirement", "requirements": "requirement",
    "prerequisite": "requirement", "prerequisites": "requirement", "redist": "requirement",
    "installer": "installer", "installers": "installer",
}

# Where extras of a kind go when a folder is moved into @Xtra (the name gives the tag).
XTRA_FOLDER = {"patch": "Xtra/Patches", "crack": "Xtra/Crack", "doc": "Xtra/Dox", "requirement": "Xtra/Requirements",
               "installer": "Xtra/Installers", "extra": "Xtra"}

RULE_TITLES = {
    "unknown-folder": "@ folder with a name HOARD does not know",
    "non-standard-name": "@ folder with an old or plural spelling (it works, but rename it)",
    "move-to-xtra": "Extras at the top of the game folder (they work, but move them into @Xtra)",
    "role-in-origin": "Folder inside an origin folder that looks like its own kind",
    "outside-at-folder": "Folder next to the @ folders (scanned with the library's origin, but it belongs in one)",
    "no-at-folder": "Game folder without any @ folder (its folders are scanned with the library's origin)",
    "unknown-xtra": "Entry in @Xtra whose name gives no tag (an extra without a tag; hint only)",
    "loose-file": "Loose file where only folders are expected (ignored)",
    "empty": "Empty folder",
    "spelling": "Same game, different spelling in different libraries",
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


def squash(name: str) -> str:
    """Lower-case a name and drop everything but letters and digits, so 'Key-Gens' equals 'keygens'."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def folder_for(kind: str, kinds: dict[str, str]) -> str:
    """Return the @ folder to use for a kind: a name the config added, else @Xtra/<Name> for extras, else the usual."""
    own = [name for name, k in kinds.items() if k == kind and name not in DEFAULT_KINDS and name not in ALIASES]
    if own:
        return own[0]
    return XTRA_FOLDER[kind] if KIND_ROLE[kind][0] == "extra" else CANONICAL[kind]


def suggest_name(origin: str, kinds: dict[str, str]) -> str:
    """Say what to do about an @ folder name HOARD does not know."""
    # Suggest standard names only, never an old spelling.
    standard = [name for name in kinds if name not in ALIASES]
    folded = {name.lower(): name for name in standard}
    if origin.lower() in folded:
        return f"did you mean @{folded[origin.lower()]}? (names are case-sensitive)"
    close = difflib.get_close_matches(origin, standard, n=1, cutoff=0.75)
    word_kind = WORD_KIND.get(squash(origin))
    if close:
        return f"did you mean @{close[0]}? Rename it, or add {origin} = \"{kinds[close[0]]}\" under [folders] in the config"
    if word_kind:
        return f"looks like a '{word_kind}' folder: add {origin} = \"{word_kind}\" under [folders] in the config"
    return f"add {origin} = \"<kind>\" under [folders] in the config (origin, patch, update, dlc, crack, extra, doc, requirement or installer)"


def check_entry(chk: LibraryCheck, rel: str, name: str, parent: str, game: str) -> None:
    """Judge one entry inside an origin folder: a role-named folder, or a release name that reads as a kind."""
    kinds = chk.lib.kinds
    word_kind = WORD_KIND.get(squash(name))
    if word_kind:
        target = folder_for(word_kind, kinds)
        chk.add("role-in-origin", rel,
                f"'{name}' looks like a '{word_kind}' folder: move it to @{target}/ next to @{parent}")
        return
    guess = guess_kind(name, game, chk.lib.words)
    if guess.kind:
        target = folder_for(guess.kind, kinds)
        chk.add("name-hint", rel, f"reads as '{guess.kind}' (word '{guess.word}'): then it belongs in @{target}/",
                hint=True)
    elif guess.dox:
        chk.add("name-hint", rel, "a DOX release (documentation or extras) with no word that says which: "
                "move it to the right @ folder", hint=True)


def check_at_folder(chk: LibraryCheck, game: str, at: os.DirEntry[str]) -> None:
    """Check one @ folder of a game: its name, whether it is empty, and what its entries look like."""
    lib = chk.lib
    origin = at.name[1:]
    chk.names.setdefault(origin, []).append(game)
    kind = lib.kinds.get(origin)
    path = f"{game}/{at.name}"
    if kind is None:
        chk.add("unknown-folder", path, suggest_name(origin, lib.kinds))
    elif belongs_in_xtra(origin, lib.kinds):
        chk.add("move-to-xtra", path, f"move it to @Xtra/{origin}" + (f" (or @Xtra/{ALIASES[origin]})"
                                                                         if origin in ALIASES else ""))
    elif origin in ALIASES:
        chk.add("non-standard-name", path, f"rename it to @{ALIASES[origin]}")
    children = _listdir(at.path)
    if not children:
        chk.add("empty", path, "empty @ folder")
    if origin in XTRA_NAMES:
        for child in children:
            if _loose_file(child) or child.name.lower() in IGNORED_FILES:
                continue
            chk.xtra.setdefault(child.name, []).append(game)
            if xtra_tag(child.name) is None:
                chk.add("unknown-xtra", f"{path}/{child.name}", "no tag: put it in a folder named for what it is "
                        "(Dox, Maps, Patches, Trainer...)", hint=True)
    # Only folders that hold the game itself are searched; a bundled one (GOG) is one release.
    elif kind in (None, "origin") and origin not in lib.bundle:
        for child in children:
            if not _loose_file(child) and child.name.lower() not in IGNORED_FILES:
                check_entry(chk, f"{path}/{child.name}", child.name, origin, game)


def check_release(chk: LibraryCheck, game: str, entry: os.DirEntry[str]) -> None:
    """Check a release folder of the Scene layout: count what it reads as and ask about the unsure ones.

    A weak word (Fix, Cracked, Addon...) or a DOX release with no known word is reported to be confirmed.
    """
    guess = guess_kind(entry.name, game, chk.lib.words)
    read_as = guess.kind or "main"
    chk.release_kinds[read_as] = chk.release_kinds.get(read_as, 0) + 1
    path = f"{game}/{entry.name}"
    if guess.kind and guess.weak:
        chk.add("name-hint", path, f"read as '{guess.kind}' only because of the word '{guess.word}'; if that is "
                f"wrong add {guess.word} = \"ignore\" under [words] in the config", hint=True)
    elif guess.kind is None and guess.dox:
        chk.add("name-hint", path, "a DOX release (documentation or extras) with no word that says which: "
                "add the word under [words] in the config", hint=True)


def check_game(chk: LibraryCheck, game: os.DirEntry[str]) -> None:
    """Check one game folder: its @ folders, and its other folders as the layout expects them.

    at-folders expects only @ folders (another folder is misplaced); children expects Scene release folders,
    with @ folders (@Xtra) allowed next to them.
    """
    lib = chk.lib
    entries = _listdir(game.path)
    ats = [e for e in entries if e.name.startswith("@") and e.is_dir()]
    rest = [e for e in entries
            if e not in ats and not _loose_file(e) and e.name.lower() not in IGNORED_FILES]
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
            check_release(chk, game.name, entry)
        for entry in rest:
            if not entry.is_dir():
                chk.add("loose-file", f"{game.name}/{entry.name}", "a file next to the release folders")
        return
    if not ats and rest:
        chk.add("no-at-folder", game.name, "no @ folder; it holds: " + ", ".join(e.name for e in rest[:4]))
    for entry in (rest if ats else []):
        word_kind = WORD_KIND.get(squash(entry.name))
        tip = f"; it looks like a '{word_kind}' folder, put it in @{folder_for(word_kind, lib.kinds)}/" if word_kind else ""
        chk.add("outside-at-folder", f"{game.name}/{entry.name}", "not inside an @ folder" + tip)


def check_library(lib: Library) -> LibraryCheck:
    """Check one library; raise ScanError if its folder cannot be read."""
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    if lib.layout not in GAME_LAYOUTS:
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")
    chk = LibraryCheck(lib)
    for game in _listdir(lib.path):
        if not game.is_dir():
            if not _loose_file(game) and game.name.lower() not in IGNORED_FILES:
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
            kind = chk.lib.kinds.get(name, "UNKNOWN")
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
    """Find games whose folders are spelled differently (case or spaces) in the libraries.

    HOARD lists such folders as one game, but the same name everywhere keeps them joined for every other tool too.
    """
    spellings: dict[str, dict[str, list[str]]] = {}
    for chk in checks:
        for name in chk.game_names:
            spellings.setdefault(group_key(name), {}).setdefault(name, []).append(chk.lib.name)
    found = []
    for variants in spellings.values():
        if len(variants) > 1:
            names = sorted(variants, key=str.casefold)
            where = "; ".join(f"'{n}' in {', '.join(variants[n])}" for n in names)
            found.append(Finding("spelling", " / ".join(names), f"{where}: use one spelling everywhere"))
    return sorted(found, key=lambda f: f.path.casefold())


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
