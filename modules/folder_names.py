"""What each @ folder name means, shared by the server (which sorts releases) and the folder agent's check.

A kind says what a folder holds; the server turns it into the release's role and tag (KIND_ROLE). Extras live in
@Xtra/<Name>, where the name gives the tag (XTRA_TAGS). Standard @ names are singular (@Update, @DLC). Old spellings
(ALIASES) and extras at the top (@Patch, @Dox) are still read correctly, but the folder check asks you to move them.
"""

# kind -> (role, tag) of a release. The four roles are the sections of a game page (main is the game itself);
# the tag says what kind of extra it is. Release words (release_words.py) use the same kinds.
KIND_ROLE: dict[str, tuple[str, str | None]] = {
    "origin": ("main", None), "update": ("update", None), "dlc": ("dlc", None), "extra": ("extra", None),
    "patch": ("extra", "patch"), "crack": ("extra", "crack"), "doc": ("extra", "doc"),
    "requirement": ("extra", "requirement"), "installer": ("extra", "installer"),
    # Extras that release words name (Scene: Game.Trainer-GRP); their tags are the same as @Xtra's (XTRA_TAGS).
    "trainer": ("extra", "trainer"), "cheat": ("extra", "cheat"), "ost": ("extra", "ost"), "art": ("extra", "art"),
    "tool": ("extra", "tool"),
}

# The standard folder names. They are matched exactly (the share is case-sensitive).
DEFAULT_KINDS = {
    "GOG": "origin", "P2P": "origin", "SCS": "origin", "Release": "origin",
    "GitHub": "origin", "GitLab": "origin", "SourceForge": "origin",
    "Patch": "patch", "Update": "update", "DLC": "dlc", "Crack": "crack",
    "Xtra": "extra", "MOD": "extra",
    "Dox": "doc", "HowTo": "doc", "Manual": "doc", "Tutorial": "doc",
    "Requirement": "requirement",  # software the game needs before it runs
    "Installer": "installer",      # a small online installer that downloads the game
}

# Old or plural spellings -> the standard name. They work, but --check reports them.
ALIASES = {
    "Patches": "Patch", "Updates": "Update", "DLCs": "DLC", "Cracks": "Crack", "Xtras": "Xtra",
    "MODs": "MOD", "Mods": "MOD", "Mod": "MOD", "Manuals": "Manual", "Tutorials": "Tutorial",
    "Requirements": "Requirement", "Installers": "Installer", "Releases": "Release",
}

# The usual folder name for a kind, used in suggestions.
CANONICAL = {"patch": "Patch", "update": "Update", "dlc": "DLC", "crack": "Crack", "extra": "Xtra",
             "doc": "Dox", "requirement": "Requirement", "installer": "Installer"}


def default_kinds() -> dict[str, str]:
    """Return a fresh copy of the known folder names: the standard ones plus the old spellings."""
    return {**DEFAULT_KINDS, **{old: DEFAULT_KINDS[std] for old, std in ALIASES.items()}}


# @Xtra/<Name>: the name (any case) -> the extra's tag. Singular and plural both count; inside @Xtra nothing asks
# for one spelling. A name that is not here is an extra without a tag, and the folder check lists it.
XTRA_TAGS: dict[str, str] = {
    **dict.fromkeys(("patch", "patches", "hotfix", "hotfixes", "fix", "fixes"), "patch"),
    **dict.fromkeys(("crack", "cracks", "nocd", "keygen", "keygens"), "crack"),
    **dict.fromkeys(("dox", "doc", "docs", "howto", "manual", "manuals", "tutorial", "tutorials",
                     "guide", "guides"), "doc"),
    **dict.fromkeys(("requirement", "requirements", "prerequisite", "prerequisites", "redist"), "requirement"),
    **dict.fromkeys(("installer", "installers"), "installer"),
    **dict.fromkeys(("mod", "mods"), "mod"),
    **dict.fromkeys(("map", "maps", "community maps", "levels"), "maps"),
    **dict.fromkeys(("trainer", "trainers"), "trainer"),
    **dict.fromkeys(("cheat", "cheats", "hack", "hacks"), "cheat"),
    **dict.fromkeys(("ost", "soundtrack", "soundtracks", "music"), "ost"),
    **dict.fromkeys(("cover", "covers", "artwork", "art", "wallpaper", "wallpapers", "scans"), "art"),
    **dict.fromkeys(("tool", "tools", "editor", "editors", "utility", "utilities"), "tool"),
    **dict.fromkeys(("save", "saves", "savegame", "savegames"), "save"),
    **dict.fromkeys(("source", "sources", "source code"), "source"),
}

# The @ names of the Xtra folder itself (the standard one and its old spelling).
XTRA_NAMES = ("Xtra", "Xtras")


def xtra_key(name: str) -> str:
    """Return how a name in @Xtra is looked up: lower case, runs of spaces as one ('Community  Maps' is 'community maps')."""
    return " ".join(name.lower().split())


def xtra_tag(name: str, tags: dict[str, str] = XTRA_TAGS) -> str | None:
    """Return the tag that the name of a folder in @Xtra (or an extra's own @ name, such as @MOD) gives, or None.

    `tags` is the table in use (the server's leaves out the names the admin switched off).
    """
    return tags.get(xtra_key(name))


def standard_name(name: str) -> str:
    """Return the standard spelling of an @ name: @Patches is @Patch, an unknown name stays as it is."""
    return ALIASES.get(name, name)


def belongs_in_xtra(name: str, kinds: dict[str, str]) -> bool:
    """Say whether an @ folder holds extras that now go to @Xtra/<Name> (@Patch, @Dox, @MOD...).

    Origins, updates and DLC stay at the top, and so do names the admin's own rules decide.
    """
    if name in XTRA_NAMES or standard_name(name) not in DEFAULT_KINDS:
        return False
    return KIND_ROLE[kinds.get(name, "origin")][0] == "extra"
