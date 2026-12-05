"""Decide what a release is (its role, tag and origin) when the agent did not say: the rule engine.

The agent reports the @ folder a release sits in and its name. The rules (table `rules`, managed on the Rules page,
started from hoard/rules_template.toml) are one ordered list; the first enabled rule that matches decides. A rule
looks at one name (its scope) and gives a role and, for an extra, a tag. Nothing about the names is fixed here.
"""
import fnmatch
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from typing import NamedTuple

from .schemas import ReleaseIn

# What a rule looks at: an @ folder's name, the name of an entry in an extras folder (an @ folder whose rule has
# `entries`, @Xtra in the template), or a release name without @.
SCOPES = {"at": "@ folder name", "xtra": "name in an extras folder", "release": "release name without @"}
# How a pattern is compared: with the whole name, or with each word of a release name.
MATCHES = {"name": "whole name", "word": "a word"}
ROLES = ("main", "dlc", "update", "extra")

# "Incl.DLC" means the game comes with its DLC, so those words say nothing about the release.
INCLUDING = re.compile(r"incl(?:uding|uded)?[._ \-]+(?:all[._ \-]+)?dlcs?", re.IGNORECASE)
# A Scene name ends in -GROUP; the group is no word of the release.
GROUP = re.compile(r"-([A-Za-z0-9]+)$")


def tokens_of(text: str) -> list[str]:
    """Split a name into lower-case words at dots, underscores, spaces, hyphens and other punctuation."""
    return [t.lower() for t in re.split(r"[^A-Za-z0-9]+", text) if t]


def without_title(words: list[str], title: str) -> list[str]:
    """Remove the game's own title words (one contiguous run) so a title like 'Fix-It Felix' counts for nothing."""
    needle = tokens_of(title)
    for start in range(len(words) - len(needle) + 1):
        if needle and words[start:start + len(needle)] == needle:
            return words[:start] + words[start + len(needle):]
    return words


def split_group(name: str) -> tuple[str, str]:
    """Split a release name into its body and the group after the last hyphen (Game.Update-GRP: GRP)."""
    found = GROUP.search(name)
    return (name[:found.start()], found.group(1)) if found else (name, "")


def release_words(name: str, title: str) -> list[str]:
    """Return the words of a release name that rules of match "word" read: no group, no title, no "Incl.DLC"."""
    return without_title(tokens_of(INCLUDING.sub(" ", split_group(name)[0])), title)


def xtra_key(name: str) -> str:
    """Return how a name in @Xtra is compared: lower case, runs of spaces as one ('Community  Maps')."""
    return " ".join(name.lower().split())


@dataclass(frozen=True)
class Rule:
    """One rule: names in `scope` matching `pattern` become `role` (and, for an extra, `tag`).

    `pattern` holds alternatives split by |, each a glob (* ? [abc]). `confirm` lists its decisions to confirm;
    `advice` is what the Folder check says about a folder it decided. `template_key` links it to the template.
    `entries` (an @ folder rule only) makes an extras folder: each entry is read by its own name (scope xtra).
    """
    id: int
    scope: str
    pattern: str
    role: str
    tag: str | None = None
    match: str = "name"
    confirm: bool = False
    advice: str | None = None
    enabled: bool = True
    template_key: str | None = None
    entries: bool = False

    @cached_property
    def alternatives(self) -> tuple[str, ...]:
        """Return the pattern's alternatives as they are compared (lower case except for @ names)."""
        parts = (p.strip() for p in self.pattern.split("|"))
        if self.scope == "at":
            return tuple(p for p in parts if p)
        return tuple(xtra_key(p) for p in parts if p.strip())

    @cached_property
    def plain(self) -> tuple[str, ...]:
        """Return the alternatives without wildcards, as written: the names this rule spells out (for suggestions).

        The Folder check suggests the first one as a folder's name, so its case is kept even where matching ignores it.
        """
        parts = (p.strip() for p in self.pattern.split("|"))
        return tuple(p for p in parts if p and not any(c in p for c in "*?["))

    def matches_name(self, name: str) -> bool:
        """Say whether a whole name matches (@ names: case matters; others: any case, runs of spaces as one)."""
        if self.scope != "at":
            name = xtra_key(name)
        return any(fnmatch.fnmatchcase(name, alt) for alt in self.alternatives)

    def matching_word(self, words: list[str]) -> str | None:
        """Return the first word of a release name that matches, or None."""
        return next((w for w in words for alt in self.alternatives if fnmatch.fnmatchcase(w, alt)), None)

    def outcome(self) -> tuple[str, str | None]:
        """Return the role and tag this rule gives (a tag only for an extra)."""
        return self.role, self.tag if self.role == "extra" else None


class Hit(NamedTuple):
    """A rule that matched a release, and the word it matched (for a rule of match "word")."""
    rule: Rule
    word: str | None


@dataclass(frozen=True)
class Rules:
    """The rule list in use, in order (switched-off rules included), and each library's layout.

    `layouts` maps a library's path to its layout (from the folder agent's [[library]] blocks), for the Folder
    check page.
    """
    rules: tuple[Rule, ...] = ()
    layouts: dict[str, str] = field(default_factory=dict)

    @cached_property
    def by_scope(self) -> dict[str, tuple[Rule, ...]]:
        """Return the enabled rules of each scope, in order."""
        return {scope: tuple(r for r in self.rules if r.enabled and r.scope == scope) for scope in SCOPES}

    @cached_property
    def by_id(self) -> dict[int, Rule]:
        """Return every rule by its id."""
        return {r.id: r for r in self.rules}

    def _hits(self, scope: str, name: str, title: str) -> Iterator[Hit]:
        """Yield the enabled rules of a scope that match a name, in order (lazily: first() stops at one)."""
        words: list[str] | None = None
        for rule in self.by_scope[scope]:
            if rule.match == "word":
                if words is None:
                    words = release_words(name, title)
                word = rule.matching_word(words)
                if word is not None:
                    yield Hit(rule, word)
            elif rule.matches_name(name):
                yield Hit(rule, None)

    def hits(self, scope: str, name: str, title: str = "") -> list[Hit]:
        """Return every enabled rule of a scope that matches a name, in order (the first one decides)."""
        return list(self._hits(scope, name, title))

    def first(self, scope: str, name: str, title: str = "") -> Hit | None:
        """Return the rule that decides a name, or None when no rule matches."""
        return next(self._hits(scope, name, title), None)


class Decision(NamedTuple):
    """What a release is, who decided it ("agent" or "rule"), the rule's text for the admin and its id."""
    role: str
    tag: str | None
    origin: str | None
    decided_by: str
    rule: str | None
    rule_id: int | None = None


def load_layouts(path: str | None) -> dict[str, str]:
    """Return each library's layout by its path, from the folder agent's config ({} without one).

    A block without a layout is at-folders, as in the agent. The [folders] and [words] tables are gone (the Rules
    page replaced them); a config that still has entries is refused, so they are not silently lost.
    """
    if not path:
        return {}
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except FileNotFoundError:
        return {}
    for table in ("folders", "words"):
        if cfg.get(table):
            raise ValueError(f"{path}: the [{table}] table is no longer read; add those rules on the Rules page "
                             "(/admin/rules) and remove the table")
    return {lib["path"]: lib.get("layout", "at-folders") for lib in cfg.get("library", []) if "path" in lib}


def scope_of(folder: str | None, label: str, rules: Rules) -> tuple[str, str]:
    """Return what a rule looks at for a release in this @ folder (None: a release name): (scope, name).

    An entry of an extras folder (the rule that decides the folder has `entries`) is read by its own name.
    """
    if folder is None:
        return "release", label
    hit = rules.first("at", folder)
    if hit is not None and hit.rule.entries:
        return "xtra", label
    return "at", folder


def classify(release: ReleaseIn, title: str, rules: Rules) -> Decision:
    """Return the role, tag and origin of a release of the item `title` (the game's folder name).

    The agent's own role wins, then the first rule that matches. Without one, an @ folder's release is the game
    itself (so nothing disappears), an entry of an extras folder what the folder's rule gives (an extra without a
    tag), a release name the game itself. The game itself in an @ folder takes the folder's name as its origin.
    """
    if release.role is not None:
        return Decision(release.role, release.tag, release.origin, "agent", None)
    scope, name = scope_of(release.folder, release.label, rules)
    hit = rules.first(scope, name, title)
    where = {"at": f"@{name}", "xtra": f"@{release.folder}/{name}", "release": ""}[scope]
    if hit is None:
        folder = rules.first("at", release.folder or "") if scope == "xtra" else None
        role, tag = folder.rule.outcome() if folder is not None else ("main", None)
        origin = release.folder if scope == "at" else release.origin
        return Decision(role, tag, origin, "rule", f"no rule {where}".rstrip(), None)
    role, tag = hit.rule.outcome()
    origin = release.folder if scope == "at" and role == "main" else release.origin
    what = f"word {hit.word}" if hit.word is not None else where or "name"
    return Decision(role, tag, origin, "rule", f"#{hit.rule.id} {what}", hit.rule.id)
