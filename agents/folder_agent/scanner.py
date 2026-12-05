"""Turn game folders into snapshot items. Reads only; never changes a file.

Any unreadable path raises ScanError, so the caller sends nothing and the server keeps the
old catalog. A share that hangs instead of failing is caught by watched_snapshot. The folder
layouts and the link-file rule are described just below.
"""
# Layouts (see the config example):
#
#   at-folders   <game>/@Origin/<entry>   every entry (file or folder) under an @ folder is
#                                         one version; names in `bundle` make the whole @
#                                         folder one version (GOG installers + .bin parts)
#   children     <game>/<release>         every sub-folder is one version (Scene)
#   movies       <Title (Year) {tmdb-N}>  the movie folder is one version (see media.py)
#   shows        <Show {tvdb-N}>/<Season> every season folder is one version (see media.py)
#
# Loose .url, .htm and .html files are link files, never part of a game, so they are skipped
# (their contents are not read). Inside a folder they are left alone: they belong to it.
import ctypes
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NoReturn

from .kinds import KIND_ROLE, default_kinds
from .releases import guess_kind

LOOSE_SUFFIXES = (".url", ".htm", ".html")


class ScanError(Exception):
    """A library could not be read: the scan is abandoned and nothing is sent."""


class _Progress:
    """Remember when the scan last started to read something, and what, so a hang can be noticed and named."""

    def __init__(self) -> None:
        """Start as if something had just been read."""
        self.at = time.monotonic()
        self.path = ""

    def touch(self, path: str) -> None:
        """Note that the scan is about to read this path."""
        self.at = time.monotonic()
        self.path = path


PROGRESS = _Progress()


@dataclass
class Library:
    """One configured library root and how its folders are laid out."""
    name: str
    path: str
    # Empty: from the layout (movies for "movies", tv for "shows", else games).
    category: str = ""
    layout: str = "at-folders"
    subcategory: str | None = None
    bundle: list[str] = field(default_factory=list)
    # @ folder name -> kind; the agent fills it from the built-in names and the config's [folders].
    kinds: dict[str, str] = field(default_factory=default_kinds)
    # word -> kind for release names (the config's [words]); used by the "children" layout.
    words: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Take the category from the layout when the config does not name one."""
        self.category = self.category or LAYOUT_CATEGORY.get(self.layout, "games")


# The category a library holds when its config does not say.
LAYOUT_CATEGORY = {"movies": "movies", "shows": "tv"}
MEDIA_LAYOUTS = tuple(LAYOUT_CATEGORY)


def _raise(err: OSError) -> NoReturn:
    """Turn an os.walk error into a ScanError (os.walk ignores errors unless told)."""
    raise ScanError(f"Cannot read {err.filename}: {err.strerror}")


def tree_stats(path: str) -> tuple[int, int, float | None]:
    """(total bytes, file count, newest file mtime or None) of a file or a folder tree.
    Symlinks are not followed."""
    try:
        PROGRESS.touch(path)
        if os.path.isfile(path):
            st = os.lstat(path)
            return st.st_size, 1, st.st_mtime
        size = count = 0
        newest = None
        for root, _dirs, files in os.walk(path, onerror=_raise):
            for name in files:
                PROGRESS.touch(os.path.join(root, name))
                st = os.lstat(os.path.join(root, name))
                size += st.st_size
                count += 1
                newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
        return size, count, newest
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e


def _iso(timestamp: float | None) -> str | None:
    """Format a timestamp as UTC text like 2026-10-25T18:00:00Z, or None."""
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# struct statx (linux/stat.h): the birth time is a (seconds: s64, nanoseconds: u32) pair at byte 80.
STATX_BTIME = 0x800
STATX_BTIME_OFFSET = 80
AT_FDCWD = -100
AT_SYMLINK_NOFOLLOW = 0x100


def _statx_birthtime(path: str) -> float | None:
    """Return the creation time through the Linux statx call, or None if it is not available.

    Python's os.lstat has no st_birthtime on Linux, but statx does report it for filesystems
    that store one (ext4, btrfs, CIFS). None also covers old kernels, musl and other platforms.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        buf = ctypes.create_string_buffer(256)
        rc = libc.statx(AT_FDCWD, os.fsencode(path), AT_SYMLINK_NOFOLLOW, STATX_BTIME, buf)
    except (OSError, AttributeError):
        return None
    if rc != 0:
        return None
    (mask,) = struct.unpack_from("<I", buf, 0)
    if not mask & STATX_BTIME:
        return None
    seconds, nanoseconds = struct.unpack_from("<qI", buf, STATX_BTIME_OFFSET)
    return seconds + nanoseconds / 1e9


def _created(path: str) -> float | None:
    """When the entry itself was created on its disk, or None if the filesystem does not say.

    Windows and macOS give st_birthtime; on Linux it comes from statx.
    """
    PROGRESS.touch(path)
    try:
        birth = getattr(os.lstat(path), "st_birthtime", None)
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e
    return birth if birth is not None else _statx_birthtime(path)


def _listdir(path: str) -> list[os.DirEntry[str]]:
    """Return the entries of a folder sorted by name, or raise ScanError."""
    PROGRESS.touch(path)
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name.lower())
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e


def _loose_file(entry: os.DirEntry[str]) -> bool:
    """True for a loose shortcut or web page: a link file, never a download."""
    return entry.name.lower().endswith(LOOSE_SUFFIXES) and entry.is_file()


def _version(label: str, path: str, role: str = "main", heading: str | None = None) -> dict[str, Any]:
    """Build one snapshot version for a file or folder, with size, count, dates and the heading it is listed under."""
    size, count, newest = tree_stats(path)
    return {
        "label": label,
        "kind": "files",
        "role": role,
        "heading": heading,
        # is_dir tells the page whether a row can be expanded, without touching the disk.
        "location": {"type": "server_path", "path": str(path), "is_dir": os.path.isdir(path)},
        "size_bytes": size,
        "file_count": count,
        "created_at": _iso(_created(path)),
        "modified_at": _iso(newest),
    }


def _scan_at_folders(lib: Library,
                     game: os.DirEntry[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scan <game>/@Origin/<entry> into versions and the list of main origins."""
    versions, origins = [], []
    for at in _listdir(game.path):
        if not (at.name.startswith("@") and at.is_dir()):
            continue
        origin = at.name[1:]
        # A name nobody has classified is treated as the game itself; --check lists such names.
        role = KIND_ROLE.get(lib.kinds.get(origin, "origin"), "main")
        entries = [at] if origin in lib.bundle else _listdir(at.path)
        for entry in entries:
            if entry is not at and _loose_file(entry):
                continue
            label = origin if entry is at else f"{origin}: {entry.name}"
            version = _version(label, entry.path, role, origin)
            if version["file_count"]:
                versions.append(version)
                # Only folders holding the game itself count as an origin.
                if role == "main" and origin not in origins:
                    origins.append(origin)
    return versions, {"origins": origins}


def _scan_children(lib: Library,
                   game: os.DirEntry[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scan <game>/<release> folders into versions (the Scene layout).

    The role comes from the words in the release name: Game.Update.v1.2-GRP is an update.
    A name that reads as nothing special is the game itself.
    """
    versions = []
    for child in _listdir(game.path):
        if child.is_dir():
            guess = guess_kind(child.name, game.name, lib.words)
            # The Scene layout has no @ folders: the library says where the release came from.
            version = _version(child.name, child.path, KIND_ROLE[guess.kind] if guess.kind else "main",
                               lib.subcategory or lib.name)
            if version["file_count"]:
                versions.append(version)
    return versions, {}


def scan_library(lib: Library) -> list[dict[str, Any]]:
    """Scan one library into snapshot items; raise ScanError if it cannot be read."""
    PROGRESS.touch(lib.path)
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    if lib.layout in MEDIA_LAYOUTS:
        # Imported here: media.py uses this module's helpers.
        from . import media
        return media.scan_movies(lib) if lib.layout == "movies" else media.scan_shows(lib)
    scan = {"at-folders": _scan_at_folders, "children": _scan_children}.get(lib.layout)
    if scan is None:
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")

    items = []
    for game in _listdir(lib.path):
        if not game.is_dir():
            continue
        versions, fields = scan(lib, game)
        if not versions:
            continue
        # Patches, updates, DLC and extras are not an origin: a game with only those has no
        # sub-category. With several origins the first (alphabetical) is the sub-category.
        subcategory = lib.subcategory or next(iter(fields.get("origins", [])), None)
        items.append({
            "key": f"folder:{game.name}",
            "category": lib.category,
            "subcategory": subcategory,
            "title": game.name,
            "fields": fields,
            "versions": versions,
        })
    return items


def build_snapshot(libraries: list[Library], now: datetime | None = None) -> dict[str, Any]:
    """Scan all libraries into one snapshot dict.

    An item's key is its folder name, unique within one library block (one source), so renaming a library changes
    nothing but its tab. Several blocks in one snapshot (the agent run by hand, one source) get the library name too.
    """
    items = []
    for lib in libraries:
        found = scan_library(lib)
        if len(libraries) > 1:
            for item in found:
                item["key"] = f"folder:{lib.name}/{item['key'].removeprefix('folder:')}"
        items.extend(found)
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"generated_at": stamp, "items": items}


# The threads of scans that hung, per key (a library's path), with the path each hung on. A read stuck in the kernel
# (a CIFS share with the "hard" option) cannot be cancelled, so the thread stays; while it does, later rounds with
# that key are refused instead of piling up more stuck threads. Other libraries go on.
_stuck: dict[str, tuple[threading.Thread, str]] = {}


def watched_snapshot(libraries: list[Library], stall_seconds: float, key: str = "") -> dict[str, Any]:
    """Build the snapshot in a thread and raise ScanError if it reads nothing new for stall_seconds.

    A big library is fine as long as it keeps moving; only a read that hangs (a share that stops answering)
    trips it. The stuck thread is left behind (daemon) and the next call with the same key (the library) refuses
    to start until it ends.
    """
    if key in _stuck:
        thread, path = _stuck[key]
        if thread.is_alive():
            raise ScanError(f"The previous scan is still stuck reading {path}; nothing scanned")
        del _stuck[key]
    result: dict[str, Any] = {}

    def work() -> None:
        """Run the scan and keep its snapshot or its error for the caller."""
        try:
            result["snapshot"] = build_snapshot(libraries)
        except BaseException as e:  # noqa: BLE001 - handed to the caller, which raises it again
            result["error"] = e

    PROGRESS.touch("")
    thread = threading.Thread(target=work, name="folder-scan", daemon=True)
    thread.start()
    while thread.is_alive():
        thread.join(min(1.0, stall_seconds))
        idle = time.monotonic() - PROGRESS.at
        if thread.is_alive() and idle > stall_seconds:
            _stuck[key] = (thread, PROGRESS.path)
            raise ScanError(f"No answer for {idle:.0f} s while reading {PROGRESS.path}; the share may hang")
    if "error" in result:
        raise result["error"]
    return result["snapshot"]
