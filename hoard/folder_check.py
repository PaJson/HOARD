"""Judge folder names with the rule list: what is misplaced, misspelled or unsure, and what to do about it.

Each function looks at names the folder agents reported and returns a Finding, or None when the name is fine. The
rules say whether a name is known, what to advise and where a misplaced folder belongs (the first alternative of the
rule that reads its name: @Xtra/Patches, @Update). No folder name is fixed here, not even the extras folder's.
"""
import difflib
import re
from dataclasses import dataclass

from modules.titles import group_key

from .classify import Rule, Rules, split_group

RULE_TITLES = {
    "unknown-folder": "Group folder that no rule knows (read as the game itself)",
    "advice": "Folder a rule asks you to rename or move (it works meanwhile)",
    "role-in-origin": "Folder inside an origin folder that looks like its own kind",
    "outside-at-folder": "Folder next to the group folders (scanned with the library's origin, but it belongs in one)",
    "no-at-folder": "Game folder without any group folder (its folders are scanned with the library's origin)",
    "unexpected-group": "Group folder the layout does not expect here (read all the same)",
    "unknown-xtra": "Entry in an extras folder that no rule knows (an extra without a tag; hint only)",
    "loose-file": "Loose file where only folders are expected (ignored)",
    "empty": "Empty folder",
    "gog-unclear": "GOG folder with several installers and no clear game (kept as one release, no version)",
    "gog-version": "GOG folder whose installer name has no version (no version shown)",
    "spelling": "Same game, different spelling in different libraries",
    "catalog-name": "Same title in the catalog, different folder names in different libraries",
    "no-id": "Movie or show folder without an id (not looked up in a catalog)",
    "catalog-differs": "Folder named differently from its catalog entry (hint only; may be a wrong match or id)",
    "name-hint": "Name suggests a different kind, or a rule asks to confirm it (hint only)",
}


@dataclass
class Finding:
    """One thing that does not follow the rules: which rule, where, and what to do."""
    rule: str
    path: str
    message: str
    hint: bool = False
    url: str | None = None  # the page of the game, movie or show it is about, when it is about one


def squash(name: str) -> str:
    """Lower-case a name and drop everything but letters and digits, so 'Key-Gens' equals 'keygens'."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _named(rule: Rule, name: str) -> bool:
    """Say whether a rule reads a folder's name, here in any case and without spaces or punctuation (Key-Gens)."""
    return rule.matches_name(name) or squash(name) in {squash(a) for a in rule.plain}


def kind_of(name: str, rules: Rules) -> tuple[str, str | None] | None:
    """Say what a folder named like this holds, by the rules: (role, tag), or None when it is the game itself.

    The first rule for names in an extras folder that reads the name gives its tag; else the first @ folder rule (an
    @Update folder misplaced as Updates, an extras folder without its @).
    """
    for scope in ("xtra", "at"):
        rule = next((r for r in rules.by_scope[scope] if _named(r, name)), None)
        if rule is not None:
            return None if rule.role == "main" else rule.outcome()
    return None


def folder_for(role: str, tag: str | None, rules: Rules) -> str:
    """Return the @ folder for a role and tag as the rules spell it: <extras folder>/<Name> for a tagged extra.

    The name is the first alternative of the first rule that gives this outcome, never one with advice (a spelling
    a rule asks to change); an extra without a tag goes in the extras folder. Without a rule: the tag or role.
    """
    tagged = role == "extra" and tag is not None
    named = next((r.plain[0] for r in rules.by_scope["xtra" if tagged else "at"]
                  if r.outcome() == (role, tag) and r.plain and not r.advice
                  and (tagged or role != "extra" or r.entries)), None)
    name = named or (tag or role).capitalize()
    return f"{folder_for('extra', None, rules)}/{name}" if tagged else name


def becomes(role: str, tag: str | None) -> str:
    """Say what a role and tag are, as a short word: update, dlc, patch."""
    return tag or role


def suggest_name(name: str, rules: Rules, marker: str = "@") -> str:
    """Say what to do about a group folder name no rule knows; `marker` is what the layout marks group folders with."""
    # Suggest the names the rules spell out, never one they ask to change.
    standard = [alt for r in rules.by_scope["at"] if not r.advice for alt in r.plain]
    folded = {n.lower(): n for n in standard}
    if name.lower() in folded:
        return f"did you mean {marker}{folded[name.lower()]}? (names are case-sensitive)"
    close = difflib.get_close_matches(name, standard, n=1, cutoff=0.75)
    if close:
        return f"did you mean {marker}{close[0]}? Rename it, or add a rule for {marker}{name} on the Rules page"
    kind = kind_of(name, rules)
    if kind:
        return (f"looks like a '{becomes(*kind)}' folder: rename it to {marker}{folder_for(*kind, rules)}, or add a "
                "rule on the Rules page")
    return f"add a rule for {marker}{name} on the Rules page (it is read as the game itself until then)"


def _advice(path: str, name: str, advice: str | None) -> Finding | None:
    """Return a rule's advice about a name as a finding, or None when the rule has none."""
    return Finding("advice", path, advice.replace("{name}", name)) if advice else None


def judge_at_name(path: str, name: str, rules: Rules, marker: str = "@") -> Finding | None:
    """Judge a group folder's name (without its marker): no rule knows it, or the rule that decides it has advice."""
    hit = rules.first("at", name)
    if hit is None:
        return Finding("unknown-folder", path, suggest_name(name, rules, marker))
    return _advice(path, name, hit.rule.advice)


def judge_xtra_entry(path: str, name: str, rules: Rules) -> Finding | None:
    """Judge an entry of an extras folder: a rule should know its name, as that gives the tag."""
    hit = rules.first("xtra", name)
    if hit is None:
        return Finding("unknown-xtra", path, "no tag: put it in a folder named for what it is (Dox, Maps, Patches, "
                       "Trainer...), or add a rule on the Rules page", hint=True)
    return _advice(path, name, hit.rule.advice)


def judge_entry(path: str, name: str, parent: str, game: str, rules: Rules, marker: str = "@") -> Finding | None:
    """Judge one entry inside an origin folder: a role-named folder, or a release name a rule reads as a kind."""
    kind = kind_of(name, rules)
    if kind:
        return Finding("role-in-origin", path, f"'{name}' looks like a '{becomes(*kind)}' folder: move it to "
                       f"{marker}{folder_for(*kind, rules)}/ next to {marker}{parent}")
    hit = rules.first("release", name, game)
    if hit is not None and hit.rule.role != "main":
        role, tag = hit.rule.outcome()
        why = f"word '{hit.word}'" if hit.word else f"rule #{hit.rule.id}"
        return Finding("name-hint", path, f"reads as '{becomes(role, tag)}' ({why}): then it belongs in "
                       f"{marker}{folder_for(role, tag, rules)}/", hint=True)
    if hit is None and is_dox(name):
        return Finding("name-hint", path, "a DOX release (documentation or extras) with no word that says which: "
                       "move it to the right group folder", hint=True)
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


def judge_outside(path: str, name: str, rules: Rules, marker: str = "@") -> Finding:
    """Report a folder next to the group folders of a game, with the group folder it seems to belong in."""
    kind = kind_of(name, rules)
    tip = f"; it looks like a '{becomes(*kind)}' folder, put it in {marker}{folder_for(*kind, rules)}/" if kind else ""
    return Finding("outside-at-folder", path, "not inside a group folder" + tip)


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


def folder_name(title: str) -> str:
    """Return a catalog title written as a folder name may be: ':' after a word as '-', what Windows forbids as '_'.

    The same naming rules matching.search_term undoes: "Halo: Reach" is "Halo- Reach".
    """
    name = re.sub(r"(?<=\w)\s*:\s+", "- ", title)
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    return name.rstrip(". ")


def catalog_name_findings(groups: list[tuple[str, list[tuple[str, str]]]]) -> list[Finding]:
    """Find titles a catalog matched whose folders have other names in different libraries.

    `groups` holds per matched title the catalog's title and its folders as (library, folder name) pairs. Names that
    differ only in case or spaces are left to spelling_findings(); the advice is the catalog's title as a folder name.
    """
    found = []
    for title, folders in groups:
        names: dict[str, list[str]] = {}
        for library, name in folders:
            names.setdefault(name, [])
            if library not in names[name]:
                names[name].append(library)
        if len({lib for lib, _n in folders}) < 2 or len({group_key(n) for n in names}) < 2:
            continue
        ordered = sorted(names, key=str.casefold)
        where = "; ".join(f"'{n}' in {', '.join(names[n])}" for n in ordered)
        found.append(Finding("catalog-name", " / ".join(ordered),
                             f"{where}: the catalog calls it “{title}”; one name everywhere, such as"
                             f" '{folder_name(title)}', keeps them together for every tool"))
    return sorted(found, key=lambda f: f.path.casefold())
