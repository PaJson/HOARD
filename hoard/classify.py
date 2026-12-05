"""Decide what a release is (its role, tag and origin) when the agent did not say.

The agent reports the @ folder a release sits in and its name; the rules turn that into a role and, for an extra,
a tag. The admin's own rules (table `rules`) are tried first, in order, and the first match decides; then the
built-in ones (modules/folder_names.py, modules/release_words.py) less those switched off (table `rules_off`).
"""
import fnmatch
import tomllib
from dataclasses import dataclass, field
from functools import cached_property
from typing import NamedTuple

from modules.folder_names import KIND_ROLE, XTRA_NAMES, XTRA_TAGS, default_kinds, xtra_tag
from modules.release_words import guess_kind

from .schemas import ReleaseIn

# What an own rule looks at: an @ folder's name, the name of an entry in @Xtra, or a release name without @.
SCOPES = {"at": "@ folder name", "xtra": "name in @Xtra", "release": "release name without @"}
ROLES = ("main", "dlc", "update", "extra")


class OwnRule(NamedTuple):
    """One of the admin's rules: names in `scope` that match the glob `pattern` (any case) become role and tag."""
    id: int
    scope: str
    pattern: str
    role: str
    tag: str | None

    def matches(self, name: str) -> bool:
        """Say whether a name matches the pattern (* any text, ? one character, [abc] one of; case ignored)."""
        return fnmatch.fnmatchcase(name.casefold(), self.pattern.casefold())

    @property
    def label(self) -> str:
        """Return what a release decided by this rule stores as its rule ('yours #3: *Unlocker*')."""
        return f"yours #{self.id}: {self.pattern}"


@dataclass(frozen=True)
class Rules:
    """The rules in use: the admin's own (in order), the built-in ones switched off, and each library's layout.

    `off` holds keys like `at:Patches`, `xtra:hacks` and `word:fix`. `layouts` maps a library's path to its layout
    (from the folder agent's [[library]] blocks), for the Folder check page.
    """
    own: tuple[OwnRule, ...] = ()
    off: frozenset[str] = frozenset()
    layouts: dict[str, str] = field(default_factory=dict)

    @cached_property
    def kinds(self) -> dict[str, str]:
        """Return the built-in @ names in use (name -> kind)."""
        return {name: kind for name, kind in default_kinds().items() if f"at:{name}" not in self.off}

    @cached_property
    def xtra(self) -> dict[str, str]:
        """Return the built-in names in @Xtra in use (name -> tag)."""
        return {name: tag for name, tag in XTRA_TAGS.items() if f"xtra:{name}" not in self.off}

    @cached_property
    def words(self) -> dict[str, str]:
        """Return the changes to the release words: each word switched off is 'ignore'."""
        return {key[5:]: "ignore" for key in self.off if key.startswith("word:")}

    def own_rule(self, scope: str, name: str) -> OwnRule | None:
        """Return the first of the admin's rules for this scope that matches the name, or None."""
        return next((r for r in self.own if r.scope == scope and r.matches(name)), None)


class Decision(NamedTuple):
    """What a release is, who decided it ("agent" or "rule") and by which rule (for the admin, and later a page)."""
    role: str
    tag: str | None
    origin: str | None
    decided_by: str
    rule: str | None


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


def scope_of(release: ReleaseIn) -> tuple[str, str]:
    """Return what an own rule looks at for this release: (scope, name)."""
    if release.folder is None:
        return "release", release.label
    if release.folder in XTRA_NAMES:
        return "xtra", release.label
    return "at", release.folder


def classify(release: ReleaseIn, title: str, rules: Rules) -> Decision:
    """Return the role, tag and origin of a release of the item `title` (the game's folder name).

    The agent's own role wins, then the admin's rules, then the built-in ones: a release in an @ folder gets the
    folder's kind (in @Xtra its own name gives the tag; an unknown @ name is the game itself, so nothing
    disappears); a release outside @ folders (Scene) is read for words, the game's own title words left out.
    """
    if release.role is not None:
        return Decision(release.role, release.tag, release.origin, "agent", None)
    scope, name = scope_of(release)
    own = rules.own_rule(scope, name)
    if own is not None:
        # A folder of the game itself names where it came from (@GOG), whoever decided it is the game.
        origin = release.folder if scope == "at" and own.role == "main" else release.origin
        return Decision(own.role, own.tag if own.role == "extra" else None, origin, "rule", own.label)
    if scope == "xtra":
        tag = xtra_tag(release.label, rules.xtra)
        known = tag is not None
        return Decision("extra", tag, release.origin, "rule",
                        f"@{release.folder}/{release.label}" + ("" if known else " (unknown)"))
    if release.folder is not None:
        kind = rules.kinds.get(release.folder)
        role, tag = KIND_ROLE[kind or "origin"]
        if role == "extra" and tag is None:
            # An extra's own @ folder may name its tag: @MOD is a mod.
            tag = xtra_tag(release.folder, rules.xtra)
        origin = release.folder if role == "main" else release.origin
        return Decision(role, tag, origin, "rule", f"@{release.folder}" if kind else f"@{release.folder} (unknown)")
    guess = guess_kind(release.label, title, rules.words)
    if guess.kind is None:
        return Decision("main", None, release.origin, "rule", "no word")
    role, tag = KIND_ROLE[guess.kind]
    return Decision(role, tag, release.origin, "rule", f"word {guess.word}" + (" (weak)" if guess.weak else ""))
