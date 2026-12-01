"""What each @ folder name means, shared by the scanner and the folder check.

A kind says what a folder holds; the server stores it as the version's role (KIND_ROLE).
The config's [folders] table adds names or changes these defaults.
"""

# kind -> role stored on the version ("origin" is the game itself)
KIND_ROLE = {"origin": "main", "patch": "patch", "update": "update", "dlc": "dlc",
             "crack": "crack", "extra": "extra", "doc": "doc"}

# Folder names known out of the box. Names are matched exactly (the share is case-sensitive).
DEFAULT_KINDS = {
    "GOG": "origin", "P2P": "origin", "SCS": "origin", "Release": "origin",
    "GitHub": "origin", "GitLab": "origin", "SourceForge": "origin",
    "Patches": "patch", "Update": "update", "DLC": "dlc", "Crack": "crack", "Xtra": "extra",
}

# The usual folder name for a kind, used in suggestions.
CANONICAL = {"patch": "Patches", "update": "Update", "dlc": "DLC", "crack": "Crack",
             "extra": "Xtra", "doc": "Dox"}


def default_kinds() -> dict[str, str]:
    """Return a fresh copy of the built-in folder names."""
    return dict(DEFAULT_KINDS)


def merge_kinds(configured: dict[str, str]) -> dict[str, str]:
    """Return the built-in names with the config's [folders] entries on top; ValueError on a bad kind."""
    for name, kind in configured.items():
        if kind not in KIND_ROLE:
            raise ValueError(f"[folders] {name} = \"{kind}\": the kind must be one of {', '.join(KIND_ROLE)}")
    return {**DEFAULT_KINDS, **configured}
