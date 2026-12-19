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


def base_installer(installers: list[Installer]) -> Installer | None:
    """Return the installer that is the game itself, or None when the folder does not say so cleanly.

    A lone installer is the game. Of several, its slug must start every other slug or follow a `_-_` in it
    (`against_the_storm_-_nightwatchers`): then the rest are DLC. Folders of several games stay unsure.
    """
    if len(installers) == 1:
        return installers[0]
    for candidate in sorted(installers, key=lambda i: len(i.slug)):
        rest = [i for i in installers if i is not candidate]
        if all(i.slug.startswith(candidate.slug + "_") or _JOIN + candidate.slug in i.slug for i in rest):
            return candidate
    return None


def version_of(file_names: list[str]) -> str | None:
    """Return the game's version from the file names of an installer folder, or None when it is not clear.

    Only the base installer speaks for the folder: DLC installers carry their own versions.
    """
    installers = [i for n in file_names if (i := read_installer(n))]
    game = base_installer(installers) if installers else None
    return game.version if game else None
