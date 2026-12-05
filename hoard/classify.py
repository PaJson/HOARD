"""Decide what a release is (its role, tag and origin) when the agent did not say.

The folder agent reports what it sees: the @ folder a release sits in and the release's name. The rules turn that
into a role (the section of the game page) and, for an extra, a tag. The defaults live in modules/folder_names.py
and modules/release_words.py; the folder agent's config may add or change single entries ([folders], [words]).
"""
import tomllib
from dataclasses import dataclass, field
from typing import NamedTuple

from modules.folder_names import KIND_ROLE, default_kinds, merge_kinds
from modules.release_words import guess_kind, merge_words

from .schemas import ReleaseIn


@dataclass(frozen=True)
class Rules:
    """The @ names (name -> kind) and release words (word -> kind) in use: the defaults plus the config's changes."""
    kinds: dict[str, str] = field(default_factory=default_kinds)
    words: dict[str, str] = field(default_factory=dict)


class Decision(NamedTuple):
    """What a release is, who decided it ("agent" or "rule") and by which rule (for the admin, and later a page)."""
    role: str
    tag: str | None
    origin: str | None
    decided_by: str
    rule: str | None


def load_rules(path: str | None) -> Rules:
    """Return the rules with the [folders] and [words] tables of the folder agent's config on top.

    No path, or no file there, means the defaults. A bad entry raises ValueError, so a typo is not silently ignored.
    """
    if not path:
        return Rules()
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except FileNotFoundError:
        return Rules()
    return Rules(merge_kinds(cfg.get("folders", {})), merge_words(cfg.get("words", {})))


def classify(release: ReleaseIn, title: str, rules: Rules) -> Decision:
    """Return the role, tag and origin of a release of the item `title` (the game's folder name).

    The agent's own role wins. A release in an @ folder gets the folder's kind; an @ name nobody classified is the
    game itself, as before (nothing disappears). A release outside @ folders (Scene) is read for words, the game's
    own title words left out; a name with no known word is the game itself.
    """
    if release.role is not None:
        return Decision(release.role, release.tag, release.origin, "agent", None)
    if release.folder is not None:
        kind = rules.kinds.get(release.folder)
        role, tag = KIND_ROLE[kind or "origin"]
        # A folder of the game itself names where it came from: @GOG, @P2P, @GitHub.
        origin = release.folder if role == "main" else release.origin
        return Decision(role, tag, origin, "rule", f"@{release.folder}" if kind else f"@{release.folder} (unknown)")
    guess = guess_kind(release.label, title, rules.words)
    if guess.kind is None:
        return Decision("main", None, release.origin, "rule", "no word")
    role, tag = KIND_ROLE[guess.kind]
    return Decision(role, tag, release.origin, "rule", f"word {guess.word}" + (" (weak)" if guess.weak else ""))
