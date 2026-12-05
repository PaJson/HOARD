"""List the built-in rules: the @ names, @Xtra names and release words, each with its kind and a note.

The defaults live in modules/folder_names.py and modules/release_words.py; the admin's own rules and the defaults
they switched off live in the server's database (Rules page), so an update that improves the defaults still
reaches every install. Shared by the folder agent's --show-rules and the server's Rules page.
"""
from modules.folder_names import ALIASES, DEFAULT_KINDS, XTRA_TAGS
from modules.release_words import PRIORITY, STRONG_WORDS, WEAK_WORDS

# (name, kind, note: "weak", "old spelling of @X" or empty)
Rule = tuple[str, str, str]

# How the kinds are listed: the game itself first, then in the order the release words are tried.
KIND_ORDER = ["origin", *PRIORITY, "ignore"]


def _sorted(rules: dict[str, tuple[str, str]]) -> list[Rule]:
    """Return (name, kind, note) rows grouped by kind, then by name."""
    return sorted(((name, kind, note) for name, (kind, note) in rules.items()),
                  key=lambda r: (KIND_ORDER.index(r[1]), r[0].casefold()))


def folder_rules() -> list[Rule]:
    """Return every built-in @ folder name with its kind; old spellings say which name is standard."""
    rules = {name: (kind, "") for name, kind in DEFAULT_KINDS.items()}
    rules |= {old: (DEFAULT_KINDS[std], f"old spelling of @{std}") for old, std in ALIASES.items()}
    return _sorted(rules)


def word_rules() -> list[Rule]:
    """Return every built-in release word with its kind; weak words are marked."""
    rules = {word: (kind, "weak") for word, kind in WEAK_WORDS.items()}
    rules |= {word: (kind, "") for word, kind in STRONG_WORDS.items()}
    return _sorted(rules)


def xtra_rules() -> list[Rule]:
    """Return the built-in names that give a tag inside @Xtra, grouped by tag."""
    return sorted(((name, tag, "") for name, tag in XTRA_TAGS.items()), key=lambda r: (r[1], r[0]))
