"""What each @ folder name means, shared by the scanner and the folder check.

A kind says what a folder holds; the server stores it as the version's role (KIND_ROLE).
Standard names are singular (@Update, @Crack, @MOD). Old spellings (ALIASES) still scan
correctly, but the folder check asks you to rename them. The config's [folders] table adds names.
"""

# kind -> role stored on the version ("origin" is the game itself)
KIND_ROLE = {"origin": "main", "patch": "patch", "update": "update", "dlc": "dlc", "crack": "crack",
             "extra": "extra", "doc": "doc", "requirement": "requirement", "installer": "installer"}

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


def merge_kinds(configured: dict[str, str]) -> dict[str, str]:
    """Return the known names with the config's [folders] entries on top; ValueError on a bad kind."""
    for name, kind in configured.items():
        if kind not in KIND_ROLE:
            raise ValueError(f"[folders] {name} = \"{kind}\": the kind must be one of {', '.join(KIND_ROLE)}")
    return {**default_kinds(), **configured}
