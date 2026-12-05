"""Judge folder names with the rule list: what is misplaced, misspelled or unsure, and what to do about it.

The Folder check page reads what the folder agents reported; each function here looks at names only and returns a
Finding, or None when the name is fine. Whether a name is known, and what to advise about it, comes from the rules
(a rule's `advice`, a rule that asks to confirm). WORD_KIND only advises where a misplaced folder belongs.
"""
import difflib
import re
from dataclasses import dataclass

from modules.titles import group_key

from .classify import Rules, split_group

# A folder or entry named like this belongs in the matching @ folder (compared without case, spaces and
# punctuation): name -> (role, tag). Only advice; the rules decide what a release is.
WORD_KIND: dict[str, tuple[str, str | None]] = {
    **dict.fromkeys(("patch", "patches"), ("extra", "patch")),
    **dict.fromkeys(("update", "updates"), ("update", None)),
    **dict.fromkeys(("dlc", "dlcs"), ("dlc", None)),
    **dict.fromkeys(("crack", "cracks", "keygen", "keygens"), ("extra", "crack")),
    **dict.fromkeys(("xtra", "xtras", "extra", "extras"), ("extra", None)),
    **dict.fromkeys(("tool", "tools"), ("extra", "tool")),
    **dict.fromkeys(("dox", "doc", "docs", "manual", "manuals", "howto", "tutorial", "tutorials"), ("extra", "doc")),
    **dict.fromkeys(("mod", "mods"), ("extra", "mod")),
    **dict.fromkeys(("requirement", "requirements", "prerequisite", "prerequisites", "redist"),
                    ("extra", "requirement")),
    **dict.fromkeys(("installer", "installers"), ("extra", "installer")),
}

# Where an extra with a tag goes in @Xtra (another tag: @Xtra/<Tag>).
XTRA_FOLDER = {"patch": "Patches", "crack": "Crack", "doc": "Dox", "requirement": "Requirements",
               "installer": "Installers", "trainer": "Trainer", "cheat": "Cheats", "ost": "OST", "art": "Covers",
               "tool": "Tools", "mod": "MODs"}

RULE_TITLES = {
    "unknown-folder": "@ folder that no rule knows (read as the game itself)",
    "advice": "Folder a rule asks you to rename or move (it works meanwhile)",
    "role-in-origin": "Folder inside an origin folder that looks like its own kind",
    "outside-at-folder": "Folder next to the @ folders (scanned with the library's origin, but it belongs in one)",
    "no-at-folder": "Game folder without any @ folder (its folders are scanned with the library's origin)",
    "unknown-xtra": "Entry in @Xtra that no rule knows (an extra without a tag; hint only)",
    "loose-file": "Loose file where only folders are expected (ignored)",
    "empty": "Empty folder",
    "spelling": "Same game, different spelling in different libraries",
    "name-hint": "Name suggests a different kind, or a rule asks to confirm it (hint only)",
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


def folder_for(role: str, tag: str | None) -> str:
    """Return the @ folder for a role and tag: @Xtra/<Name> for extras, else @Update or @DLC."""
    if role == "extra":
        return f"Xtra/{XTRA_FOLDER.get(tag or '', (tag or '').capitalize())}".rstrip("/")
    return {"update": "Update", "dlc": "DLC"}.get(role, "the game's own @ folder")


def becomes(role: str, tag: str | None) -> str:
    """Say what a role and tag are, as a short word: update, dlc, patch."""
    return tag or role


def suggest_name(name: str, rules: Rules) -> str:
    """Say what to do about an @ folder name no rule knows."""
    # Suggest the names the rules spell out, never one they ask to change.
    standard = [alt for r in rules.by_scope["at"] if not r.advice for alt in r.plain]
    folded = {n.lower(): n for n in standard}
    if name.lower() in folded:
        return f"did you mean @{folded[name.lower()]}? (names are case-sensitive)"
    close = difflib.get_close_matches(name, standard, n=1, cutoff=0.75)
    if close:
        return f"did you mean @{close[0]}? Rename it, or add a rule for @{name} on the Rules page"
    kind = WORD_KIND.get(squash(name))
    if kind:
        return (f"looks like a '{becomes(*kind)}' folder: rename it to @{folder_for(*kind)}, or add a rule on the "
                "Rules page")
    return f"add a rule for @{name} on the Rules page (it is read as the game itself until then)"


def _advice(path: str, name: str, advice: str | None) -> Finding | None:
    """Return a rule's advice about a name as a finding, or None when the rule has none."""
    return Finding("advice", path, advice.replace("{name}", name)) if advice else None


def judge_at_name(path: str, name: str, rules: Rules) -> Finding | None:
    """Judge an @ folder's name (without the @): no rule knows it, or the rule that decides it has advice."""
    if name == "Xtras":
        return Finding("advice", path, "rename it to @Xtra")
    if name == "Xtra":
        return None
    hit = rules.first("at", name)
    if hit is None:
        return Finding("unknown-folder", path, suggest_name(name, rules))
    return _advice(path, name, hit.rule.advice)


def judge_xtra_entry(path: str, name: str, rules: Rules) -> Finding | None:
    """Judge an entry of @Xtra: a rule should know its name, as that gives the tag."""
    hit = rules.first("xtra", name)
    if hit is None:
        return Finding("unknown-xtra", path, "no tag: put it in a folder named for what it is (Dox, Maps, Patches, "
                       "Trainer...), or add a rule on the Rules page", hint=True)
    return _advice(path, name, hit.rule.advice)


def judge_entry(path: str, name: str, parent: str, game: str, rules: Rules) -> Finding | None:
    """Judge one entry inside an origin folder: a role-named folder, or a release name a rule reads as a kind."""
    kind = WORD_KIND.get(squash(name))
    if kind:
        return Finding("role-in-origin", path, f"'{name}' looks like a '{becomes(*kind)}' folder: move it to "
                       f"@{folder_for(*kind)}/ next to @{parent}")
    hit = rules.first("release", name, game)
    if hit is not None and hit.rule.role != "main":
        role, tag = hit.rule.outcome()
        why = f"word '{hit.word}'" if hit.word else f"rule #{hit.rule.id}"
        return Finding("name-hint", path, f"reads as '{becomes(role, tag)}' ({why}): then it belongs in "
                       f"@{folder_for(role, tag)}/", hint=True)
    if hit is None and is_dox(name):
        return Finding("name-hint", path, "a DOX release (documentation or extras) with no word that says which: "
                       "move it to the right @ folder", hint=True)
    return None


def is_dox(name: str) -> bool:
    """Say whether a release is by a group whose name ends in DOX (documentation or extras of some kind)."""
    group = split_group(name)[1]
    return group.upper().endswith("DOX") and len(group) > 3


def judge_release(path: str, name: str, game: str, rules: Rules) -> Finding | None:
    """Judge a Scene release folder: a hint when the deciding rule asks to confirm, or a DOX release no rule knows."""
    hit = rules.first("release", name, game)
    if hit is not None and hit.rule.confirm:
        role, tag = hit.rule.outcome()
        why = f"the word '{hit.word}'" if hit.word else f"rule #{hit.rule.id}"
        return Finding("name-hint", path, f"read as '{becomes(role, tag)}' because of {why}; if that is wrong, "
                       "change the rule or add one before it on the Rules page", hint=True)
    if hit is None and is_dox(name):
        return Finding("name-hint", path, "a DOX release (documentation or extras) with no word that says which: "
                       "add a rule for it on the Rules page", hint=True)
    return None


def judge_outside(path: str, name: str) -> Finding:
    """Report a folder next to the @ folders of a game, with the @ folder it seems to belong in."""
    kind = WORD_KIND.get(squash(name))
    tip = f"; it looks like a '{becomes(*kind)}' folder, put it in @{folder_for(*kind)}/" if kind else ""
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
