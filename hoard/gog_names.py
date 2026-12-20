"""Read GOG offline installer names: the game's slug, version and build, and which installer is the game itself.

An installer is `setup_<slug>_<version>[_(64bit)]_(<build>).exe` with parts `...-1.bin`, but real folders hold many
variants (`_gog_`, `v1405-release`, `_(a)`, no version at all), so every reader here may answer "not sure" (None).
"""
import re
from dataclasses import dataclass

# The end of an installer name: an optional bit width, the build id, an optional language, then the extension.
_TAIL = re.compile(r"^(?P<head>.+?)(?:_\((?P<bits>32bit|64bit)\))?_\((?P<build>\d+)\)(?:_\((?P<lang>[a-z-]+)\))?$",
                   re.IGNORECASE)
# A token that is a version: 1.5.6, v1.2, 2.7.3.0, 1.2.8r, 1.4.2-3, 1.0.5-win (not a lone number: slugs hold those).
_DOTTED = re.compile(r"^v?\d+(\.\d+)+\S*$", re.IGNORECASE)
# A lone "v1" or "v1405-release" counts only when no dotted token exists.
_PLAIN = re.compile(r"^v\d+(-[a-z]+)?$", re.IGNORECASE)
# What GOG puts between a game's name and a DLC's: `against_the_storm_-_nightwatchers`.
_JOIN = "_-_"
# When names cannot tell, the game is the installer (with its parts) at least this many times bigger than the next.
DOMINANCE = 2


@dataclass(frozen=True)
class Installer:
    """One installer file read by its name; `version` is None when the name has none we trust."""
    name: str
    slug: str
    version: str | None
    build: str | None
    bits: str | None


def read_installer(name: str) -> Installer | None:
    """Read a `setup_*.exe` name; None for any other file (a patch, a part, a loose program)."""
    low = name.lower()
    if not (low.startswith("setup_") and low.endswith(".exe")):
        return None
    stem = name[len("setup_"):-len(".exe")]
    tail = _TAIL.match(stem)
    head, build, bits = (tail["head"], tail["build"], tail["bits"]) if tail else (stem, None, None)
    tokens = head.split("_")
    # The first dotted token after at least one word of the slug is the version; the rest is a suffix (_gog, _win).
    # Names that join the title and a DLC with `_-_` keep their words around it, so the dotted token still comes last.
    for pick in (_DOTTED, _PLAIN):
        at = next((n for n, t in enumerate(tokens) if n and pick.match(t)), None)
        if at is not None:
            return Installer(name, "_".join(tokens[:at]), tokens[at].lstrip("vV"), build, bits)
    return Installer(name, head, None, build, bits)


def _totals(file_names: list[str], installers: list[Installer], sizes: dict[str, int]) -> dict[str, int]:
    """Return per installer the size of its own files: the installer and every file named after it (parts, checksums)."""
    stems = sorted(((i.name[:-len(".exe")], i) for i in installers), key=lambda s: -len(s[0]))
    totals = {i.name: 0 for i in installers}
    for name in file_names:
        owner = next((i for stem, i in stems if name.startswith(stem)), None)
        if owner is not None:
            totals[owner.name] += sizes.get(name, 0)
    return totals


def base_installer(installers: list[Installer], totals: dict[str, int] | None = None) -> Installer | None:
    """Return the installer that is the game itself, or None when the folder does not say so cleanly.

    A lone installer is the game. Of several, its slug must start every other slug or follow a `_-_` in it
    (`against_the_storm_-_nightwatchers`): then the rest are DLC. Failing that, with `totals` (bytes per installer
    with its parts) the biggest is the game if it is DOMINANCE times the next; sets of equals stay unsure.
    """
    if len(installers) == 1:
        return installers[0]
    for candidate in sorted(installers, key=lambda i: len(i.slug)):
        rest = [i for i in installers if i is not candidate]
        if all(i.slug.startswith(candidate.slug + "_") or _JOIN + candidate.slug in i.slug for i in rest):
            return candidate
    if totals:
        ranked = sorted(installers, key=lambda i: -totals.get(i.name, 0))
        if totals.get(ranked[0].name, 0) > 0 and totals[ranked[0].name] >= DOMINANCE * totals.get(ranked[1].name, 0):
            return ranked[0]
    return None


def version_of(file_names: list[str]) -> str | None:
    """Return the game's version from the file names of an installer folder, or None when it is not clear.

    Only the base installer speaks for the folder: DLC installers carry their own versions.
    """
    installers = [i for n in file_names if (i := read_installer(n))]
    game = base_installer(installers) if installers else None
    return game.version if game else None


@dataclass(frozen=True)
class Part:
    """One release read from a GOG folder: the installer, its label and every file that belongs to it."""
    installer: Installer
    label: str
    files: list[str]
    is_base: bool


def _dlc_name(base: Installer, other: Installer) -> str:
    """Return a readable name for a DLC installer: its slug without the game's: `nightwatchers` -> `Nightwatchers`."""
    slug = other.slug
    if slug.startswith(base.slug + "_"):
        slug = slug[len(base.slug) + 1:]
    elif _JOIN + base.slug in slug:
        slug = slug.split(_JOIN + base.slug)[0]
    words = slug.replace("_-_", " ").replace("_", " ").strip(" -")
    return " ".join(w if w.isupper() else w.capitalize() for w in words.split()) or other.slug


def split_folder(file_names: list[str], sizes: dict[str, int] | None = None) -> list[Part] | None:
    """Split a folder of GOG installers into the game and its DLC, each with its own files; None when not clear.

    Needs two or more installers and a clear base game. A file belongs to the installer whose name (without `.exe`) it
    starts with (parts `-1.bin`, checksums); files of none go with the game, so nothing is lost.
    `sizes` (bytes per file name) lets the biggest installer be the game when the names cannot say.
    """
    installers = [i for n in file_names if (i := read_installer(n))]
    totals = _totals(file_names, installers, sizes) if sizes else None
    if len(installers) < 2 or (base := base_installer(installers, totals)) is None:
        return None
    stems = sorted(((i.name[:-len(".exe")], i) for i in installers), key=lambda s: -len(s[0]))
    owned: dict[str, list[str]] = {i.name: [] for i in installers}
    for name in file_names:
        owner = next((i for stem, i in stems if name.startswith(stem)), base)
        owned[owner.name].append(name)
    parts, seen = [], set()
    for i in sorted(installers, key=lambda i: (i is not base, i.name.lower())):
        label = "GOG" if i is base else _dlc_name(base, i)
        if i is not base and label.lower() in seen:
            label = f"{label} ({i.build or i.name})"
        seen.add(label.lower())
        if i.version:
            label += f" (v{i.version})"
        parts.append(Part(i, label, sorted(owned[i.name]), i is base))
    return parts
