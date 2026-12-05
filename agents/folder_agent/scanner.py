"""Turn game folders into snapshot items. Reads only; never changes a file.

It reports what it sees (the @ folder a release sits in, the release's name); the server decides what each release
is. Any unreadable path raises ScanError, so the caller sends nothing and the server keeps the old catalog. A share
that hangs is caught by watched_snapshot. The folder layouts and the link-file rule are described just below.
"""
# Layouts (see the config example). Both game layouts are read the same way: every entry (file or folder) under
# an @ folder is one release (names in `bundle` make the whole @ folder one release: GOG installers + .bin parts),
# and so is every folder without @ (it takes the library's origin). The layout says which the check expects:
#
#   at-folders   <game>/@Folder/<entry>   the game in an @ folder named after its origin, @Update, @DLC, @Xtra/<Name>
#   children     <game>/<release>         Scene release folders (an @Xtra next to them is fine too)
#   movies       <Title (Year) {tmdb-N}>  the movie folder is one release (see media.py)
#   shows        <Show {tvdb-N}>/<Season> every season folder is one release (see media.py)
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

from modules.folder_check import IGNORED_FILES
from modules.folder_names import default_kinds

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
    # Where the files came from (Scene) or which folder of a movie library (Unsorted). Releases of the game itself in
    # an @ folder take the folder's name instead (@GOG, @P2P). Empty: the library's name.
    origin: str | None = None
    bundle: list[str] = field(default_factory=list)
    # @ folder name -> kind and word -> kind (the config's [folders] and [words]), for --check; the server has its
    # own copy of the rules and decides what each release is.
    kinds: dict[str, str] = field(default_factory=default_kinds)
    words: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Take the category from the layout when the config does not name one."""
        self.category = self.category or LAYOUT_CATEGORY.get(self.layout, "games")


# The category a library holds when its config does not say.
LAYOUT_CATEGORY = {"movies": "movies", "shows": "tv"}
MEDIA_LAYOUTS = tuple(LAYOUT_CATEGORY)
# Game folders are read alike; the layout says what the folder check expects in them (see the top of the file).
GAME_LAYOUTS = ("at-folders", "children")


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


def _release(label: str, path: str, origin: str | None = None, folder: str | None = None,
             role: str | None = None) -> dict[str, Any]:
    """Build one snapshot release for a file or folder, with size, count and dates.

    `folder` is the @ folder it sits in (without the @). The role is left to the server unless given (media).
    """
    size, count, newest = tree_stats(path)
    return {
        "label": label,
        "delivery": "files",
        **({"role": role} if role else {}),
        "origin": origin,
        "folder": folder,
        # is_dir tells the page whether a row can be expanded, without touching the disk.
        "location": {"type": "server_path", "path": str(path), "is_dir": os.path.isdir(path)},
        "size_bytes": size,
        "file_count": count,
        "created_at": _iso(_created(path)),
        "modified_at": _iso(newest),
    }


def _stray(entry: os.DirEntry[str]) -> bool:
    """Say whether a file is out of place where folders are expected (link files and desktop.ini are not)."""
    return not entry.is_dir() and not _loose_file(entry) and entry.name.lower() not in IGNORED_FILES


def _scan_game(lib: Library, game: os.DirEntry[str], notes: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Scan one game folder into releases: every entry of an @ folder, and every folder without @.

    Both game layouts are read alike; the layout only tells the folder check which of the two to expect. A folder
    without @ takes the library's origin (Scene in a Scene library) and the server reads the words in its name.
    Empty folders (or with no files: no release) and stray files go to `notes`, for the Folder check page.
    """
    releases = []
    entries = _listdir(game.path)
    if not entries:
        notes.append({"path": game.name, "kind": "empty"})
    for entry in entries:
        if _stray(entry):
            notes.append({"path": f"{game.name}/{entry.name}", "kind": "loose-file"})
        if not entry.is_dir():
            continue
        if entry.name.startswith("@"):
            releases += _scan_at_folder(lib, entry, notes, game.name)
        else:
            release = _release(entry.name, entry.path, lib.origin or lib.name)
            if release["file_count"]:
                releases.append(release)
            else:
                notes.append({"path": f"{game.name}/{entry.name}", "kind": "empty"})
    return releases


def _scan_at_folder(lib: Library, at: os.DirEntry[str], notes: list[dict[str, str]],
                    game: str) -> list[dict[str, Any]]:
    """Scan <game>/@Folder/<entry>: one release per entry, or the whole folder for a `bundle` name (@GOG).

    The server reads the @ name (GOG is the game, Update an update) and, in @Xtra, the entry's name (Dox, Maps).
    """
    folder = at.name[1:]
    children = _listdir(at.path)
    if not children:
        notes.append({"path": f"{game}/{at.name}", "kind": "empty"})
    entries = [at] if folder in lib.bundle else children
    releases = []
    for entry in entries:
        if entry is not at and _loose_file(entry):
            continue
        release = _release(entry.name if entry is not at else folder, entry.path, lib.origin, folder)
        if release["file_count"]:
            releases.append(release)
        elif children:
            # Holds no files (only empty folders): no release, but worth a note. An empty @ folder is noted above.
            notes.append({"path": f"{game}/{at.name}" + ("" if entry is at else f"/{entry.name}"), "kind": "empty"})
    return releases


def scan_library(lib: Library, notes: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """Scan one library into snapshot items; raise ScanError if it cannot be read.

    Game libraries add what a person may want to tidy (empty folders, stray files) to `notes`, paths relative to
    the library's folder.
    """
    notes = [] if notes is None else notes
    PROGRESS.touch(lib.path)
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    if lib.layout in MEDIA_LAYOUTS:
        # Imported here: media.py uses this module's helpers.
        from . import media
        return media.scan_movies(lib) if lib.layout == "movies" else media.scan_shows(lib)
    if lib.layout not in GAME_LAYOUTS:
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")

    items = []
    for game in _listdir(lib.path):
        if not game.is_dir():
            if _stray(game):
                notes.append({"path": game.name, "kind": "loose-file"})
            continue
        releases = _scan_game(lib, game, notes)
        if releases:
            items.append({"key": f"folder:{game.name}", "category": lib.category, "title": game.name,
                          "releases": releases})
    return items


def build_snapshot(libraries: list[Library], now: datetime | None = None) -> dict[str, Any]:
    """Scan all libraries into one snapshot dict.

    An item's key is its folder name, unique within one library block (one source), so renaming a library changes
    nothing but its tab. Several blocks in one snapshot (the agent run by hand, one source) get the library name too.
    """
    items = []
    notes: list[dict[str, str]] = []
    for lib in libraries:
        found_notes: list[dict[str, str]] = []
        found = scan_library(lib, found_notes)
        if len(libraries) > 1:
            for item in found:
                item["key"] = f"folder:{lib.name}/{item['key'].removeprefix('folder:')}"
            for note in found_notes:
                note["path"] = f"{lib.name}/{note['path']}"
        items.extend(found)
        notes.extend(found_notes)
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"generated_at": stamp, "items": items, "notes": notes}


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
