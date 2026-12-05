"""Judge folder names against HOARD's folder rules: what is misplaced, misspelled or unsure, and what to do.

Shared by the folder agent's --check (which reads the folders) and the server's Folder check page (which reads what
the agent reported). Each function looks at names only and returns a Finding, or None when the name is fine.
"""
import difflib
import re
from dataclasses import dataclass

from modules.folder_names import (
    ALIASES,
    CANONICAL,
    DEFAULT_KINDS,
    KIND_ROLE,
    belongs_in_xtra,
    xtra_tag,
)
from modules.release_words import guess_kind
from modules.titles import group_key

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


def judge_at_name(path: str, name: str, kinds: dict[str, str]) -> Finding | None:
    """Judge an @ folder's name (without the @): unknown, an extra that goes into @Xtra, or an old spelling."""
    if name not in kinds:
        return Finding("unknown-folder", path, suggest_name(name, kinds))
    if belongs_in_xtra(name, kinds):
        alt = f" (or @Xtra/{ALIASES[name]})" if name in ALIASES else ""
        return Finding("move-to-xtra", path, f"move it to @Xtra/{name}{alt}")
    if name in ALIASES:
        return Finding("non-standard-name", path, f"rename it to @{ALIASES[name]}")
    return None


def judge_xtra_entry(path: str, name: str) -> Finding | None:
    """Judge an entry of @Xtra: its name should say what it is, as that gives the tag."""
    if xtra_tag(name) is not None:
        return None
    return Finding("unknown-xtra", path, "no tag: put it in a folder named for what it is (Dox, Maps, Patches, "
                   "Trainer...)", hint=True)


def judge_entry(path: str, name: str, parent: str, game: str, kinds: dict[str, str],
                words: dict[str, str]) -> Finding | None:
    """Judge one entry inside an origin folder: a role-named folder, or a release name that reads as a kind."""
    word_kind = WORD_KIND.get(squash(name))
    if word_kind:
        return Finding("role-in-origin", path, f"'{name}' looks like a '{word_kind}' folder: move it to "
                       f"@{folder_for(word_kind, kinds)}/ next to @{parent}")
    guess = guess_kind(name, game, words)
    if guess.kind:
        return Finding("name-hint", path, f"reads as '{guess.kind}' (word '{guess.word}'): then it belongs in "
                       f"@{folder_for(guess.kind, kinds)}/", hint=True)
    if guess.dox:
        return Finding("name-hint", path, "a DOX release (documentation or extras) with no word that says which: "
                       "move it to the right @ folder", hint=True)
    return None


def judge_release(path: str, name: str, game: str, words: dict[str, str]) -> tuple[str, Finding | None]:
    """Judge a Scene release folder: return what it reads as ("main" = the game itself) and a hint when unsure.

    A weak word (Fix, Cracked, Addon...) or a DOX release with no known word is reported to be confirmed.
    """
    guess = guess_kind(name, game, words)
    if guess.kind and guess.weak:
        return guess.kind, Finding("name-hint", path, f"read as '{guess.kind}' only because of the word "
                                   f"'{guess.word}'; if that is wrong add {guess.word} = \"ignore\" under [words] in "
                                   "the config", hint=True)
    if guess.kind is None and guess.dox:
        return "main", Finding("name-hint", path, "a DOX release (documentation or extras) with no word that says "
                               "which: add the word under [words] in the config", hint=True)
    return guess.kind or "main", None


def judge_outside(path: str, name: str, kinds: dict[str, str]) -> Finding:
    """Report a folder next to the @ folders of a game, with the @ folder it seems to belong in."""
    word_kind = WORD_KIND.get(squash(name))
    tip = f"; it looks like a '{word_kind}' folder, put it in @{folder_for(word_kind, kinds)}/" if word_kind else ""
    return Finding("outside-at-folder", path, "not inside an @ folder" + tip)


def spelling_findings(libraries: list[tuple[str, list[str]]]) -> list[Finding]:
    """Find games whose folders are spelled differently (case or spaces) in the libraries ((name, titles) pairs).

    HOARD lists such folders as one game, but the same name everywhere keeps them joined for every other tool too.
    """
    spellings: dict[str, dict[str, list[str]]] = {}
    for library, names in libraries:
        for name in names:
            spellings.setdefault(group_key(name), {}).setdefault(name, []).append(library)
    found = []
    for variants in spellings.values():
        if len(variants) > 1:
            names = sorted(variants, key=str.casefold)
            where = "; ".join(f"'{n}' in {', '.join(variants[n])}" for n in names)
            found.append(Finding("spelling", " / ".join(names), f"{where}: use one spelling everywhere"))
    return sorted(found, key=lambda f: f.path.casefold())
