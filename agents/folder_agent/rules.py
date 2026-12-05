"""Show the rules the folder agent uses: the built-in @ names and release words with the config's changes on top.

The defaults live in modules/folder_names.py and modules/release_words.py and the config only adds or changes
entries, so an update that improves the defaults still reaches every install. This prints the merged result and
where each rule comes from (the server sorts releases with the same tables).
"""
from modules.folder_names import ALIASES, DEFAULT_KINDS, KIND_ROLE, XTRA_TAGS
from modules.release_words import PRIORITY, STRONG_WORDS, WEAK_WORDS

# (name, kind, where it comes from)
Rule = tuple[str, str, str]

# How the kinds are listed: the game itself first, then in the order the release words are tried.
KIND_ORDER = ["origin", *PRIORITY, "ignore"]


def _from_config(kind: str, default: tuple[str, str] | None) -> str:
    """Describe a config entry, naming the default it replaces (default is (kind, note) or None)."""
    if default is None:
        return "your config"
    if default[0] == kind:
        return "your config (same as the default)"
    return f"your config (default: {default[0]}{', ' + default[1] if default[1] else ''})"


def _merge(defaults: dict[str, tuple[str, str]], configured: dict[str, str]) -> list[Rule]:
    """Return the defaults ((kind, note) per name) with the config's entries on top, grouped by kind, then by name."""
    rules = {name: (kind, f"default, {note}" if note else "default") for name, (kind, note) in defaults.items()}
    for name, kind in configured.items():
        rules[name] = (kind, _from_config(kind, defaults.get(name)))
    return sorted(((name, kind, source) for name, (kind, source) in rules.items()),
                  key=lambda r: (KIND_ORDER.index(r[1]), r[0].casefold()))


def folder_rules(configured: dict[str, str]) -> list[Rule]:
    """Return every known @ folder name with its kind and origin; configured is the config's [folders] table."""
    defaults = {name: (kind, "") for name, kind in DEFAULT_KINDS.items()}
    defaults |= {old: (DEFAULT_KINDS[std], f"old spelling of @{std}") for old, std in ALIASES.items()}
    return _merge(defaults, configured)


def word_rules(configured: dict[str, str]) -> list[Rule]:
    """Return every known release word with its kind and origin; configured is the config's [words] table."""
    defaults = {word: (kind, "weak") for word, kind in WEAK_WORDS.items()}
    defaults |= {word: (kind, "") for word, kind in STRONG_WORDS.items()}
    # Words are matched in lower case, as the scanner does.
    return _merge(defaults, {word.lower(): kind for word, kind in configured.items()})


def xtra_rules() -> list[Rule]:
    """Return the names that give a tag inside @Xtra, grouped by tag (they are built in; no config entry yet)."""
    return sorted(((name, tag, "default") for name, tag in XTRA_TAGS.items()), key=lambda r: (r[1], r[0]))


def _table(header: str, rules: list[Rule]) -> list[str]:
    """Format rules as aligned columns under a header row."""
    width = max(len(header), *(len(name) for name, _, _ in rules))
    lines = [f"  {header:<{width}}  {'KIND' if header != 'NAME' else 'TAG':<12} FROM"]
    lines += [f"  {name:<{width}}  {kind:<12} {source}" for name, kind, source in rules]
    return lines


def format_rules(folders: dict[str, str], words: dict[str, str]) -> str:
    """Return the readable report of both tables; folders and words are the config's [folders] and [words]."""
    lines = [
        "Rules the folder agent uses: built-in defaults, changed or added by config/folder-agent.toml.",
        "",
        "@ folder names (any game library). Exact names: case matters.",
        "origin is the game itself; the server turns the other kinds into the release's role and tag.",
        *_table("@ NAME", folder_rules(folders)),
        "  Any other @ name: the game itself (origin); --check lists it.",
        "  Extras go in @Xtra/<Name> (an extra's own @ name at the top still works; --check asks to move it).",
        "",
        "Names inside @Xtra: the name gives the extra's tag. Any case; singular and plural alike.",
        *_table("NAME", xtra_rules()),
        "  Any other name: an extra without a tag; --check lists it.",
        "",
        "Words in the names of folders without @ (Scene releases, layout children). Any case.",
        "A weak word often belongs to the game itself: --check lists what it decides, to confirm.",
        *_table("WORD", word_rules(words)),
        f"  When words of several kinds match, the first wins: {', '.join(PRIORITY)}.",
        "  The game's own title words are skipped, \"Incl.DLC\" says nothing about the release,",
        "  and a .RIP release is the game itself unless it is an update.",
        "  A release by a group ending in DOX with no known word is listed by --check as unsure.",
        "",
        f"Kinds for [folders]: {', '.join(KIND_ROLE)}.",
        f"Kinds for [words]:   {', '.join(KIND_ORDER[1:])} (ignore switches a word off).",
    ]
    return "\n".join(lines)
