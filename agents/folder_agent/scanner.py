"""Walk one place's folders into a tree for the server. Reads only; never changes a file.

It lists folders and files with sizes and dates down to the depth the server asks for, totals below it, and decides
nothing (the server's layouts make games, movies and shows of it). An unreadable path raises ScanError, so nothing is
sent; a share that hangs is caught by watched_tree. Symbolic links are skipped, as the zip download skips them.
"""
# Tree shape (one JSON object per entry, names as the disk spells them, times as UTC text to the second):
#   listed folder   {"name", "created", "folders": [...], "files": [...]}
#   folder below the depth   {"name", "created", "size", "count", "newest"}  (bytes, files and newest file time inside)
#   file            {"name", "created", "size", "modified"}
# The root is the place's folder itself (level 0); a folder at level `depth` is sent with totals.
import ctypes
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


class ScanError(Exception):
    """A place could not be read: the scan is abandoned and nothing is sent."""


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


@dataclass(frozen=True)
class Place:
    """One place to walk, as the server lists it: its source, folder and how deep to list (None: everything)."""
    source_id: int
    library: str
    path: str
    depth: int | None = None


def _iso(timestamp: float | None) -> str | None:
    """Format a timestamp as UTC text like 2026-10-25T18:00:00Z, or None."""
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# struct statx (linux/stat.h): stx_mask (u32) at 0, stx_size (u64) at 40; each time is (seconds: s64,
# nanoseconds: u32): the birth time at 80, the modification time at 112.
STATX_SIZE = 0x200
STATX_MTIME = 0x40
STATX_BASIC_STATS = 0x7FF
STATX_BTIME = 0x800
STATX_SIZE_OFFSET = 40
STATX_BTIME_OFFSET = 80
STATX_MTIME_OFFSET = 112
AT_FDCWD = -100
AT_SYMLINK_NOFOLLOW = 0x100


def _statx(path: str) -> tuple[int, float, float | None] | None:
    """Return (size, modified, born) through the Linux statx call, or None where it is not available.

    Python's os.lstat has no st_birthtime on Linux, but statx reports it for filesystems that store one (ext4,
    btrfs, CIFS); one call gives all three, which matters on a share where each call is a network round trip.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        buf = ctypes.create_string_buffer(256)
        rc = libc.statx(AT_FDCWD, os.fsencode(path), AT_SYMLINK_NOFOLLOW, STATX_BASIC_STATS | STATX_BTIME, buf)
    except (OSError, AttributeError):
        return None
    if rc != 0:
        return None
    (mask,) = struct.unpack_from("<I", buf, 0)
    if mask & (STATX_SIZE | STATX_MTIME) != STATX_SIZE | STATX_MTIME:
        return None
    (size,) = struct.unpack_from("<Q", buf, STATX_SIZE_OFFSET)
    seconds, nanoseconds = struct.unpack_from("<qI", buf, STATX_MTIME_OFFSET)
    born = None
    if mask & STATX_BTIME:
        b_seconds, b_nanoseconds = struct.unpack_from("<qI", buf, STATX_BTIME_OFFSET)
        born = b_seconds + b_nanoseconds / 1e9
    return size, seconds + nanoseconds / 1e9, born


def _stat(path: str) -> tuple[int, float, float | None]:
    """Return (size, modified, born) of a file or folder without following links; born is None when unknown.

    Windows and macOS give st_birthtime; on Linux it comes from statx.
    """
    PROGRESS.touch(path)
    found = _statx(path)
    if found is not None:
        return found
    try:
        st = os.lstat(path)
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e
    return st.st_size, st.st_mtime, getattr(st, "st_birthtime", None)


def _entries(path: str) -> list[os.DirEntry[str]]:
    """Return a folder's entries sorted by name (any case), symbolic links left out, or raise ScanError."""
    PROGRESS.touch(path)
    try:
        with os.scandir(path) as it:
            found = [e for e in it if not e.is_symlink()]
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e
    return sorted(found, key=lambda e: e.name.lower())


def _totals(path: str) -> tuple[int, int, float | None]:
    """Return (bytes, files, newest modification time) of everything inside a folder."""
    size = count = 0
    newest = None
    for entry in _entries(path):
        if entry.is_dir(follow_symlinks=False):
            s, c, n = _totals(entry.path)
            size, count = size + s, count + c
            if n is not None:
                newest = n if newest is None else max(newest, n)
            continue
        PROGRESS.touch(entry.path)
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError as e:
            raise ScanError(f"Cannot read {entry.path}: {e.strerror}") from e
        size += st.st_size
        count += 1
        newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
    return size, count, newest


def _folder(path: str, name: str, level: int, depth: int | None) -> dict[str, Any]:
    """Describe a folder: listed with its folders and files above the depth, else as totals."""
    _size, _modified, born = _stat(path)
    if depth is not None and level >= depth:
        size, count, newest = _totals(path)
        return {"name": name, "created": _iso(born), "size": size, "count": count, "newest": _iso(newest)}
    folders, files = [], []
    for entry in _entries(path):
        if entry.is_dir(follow_symlinks=False):
            folders.append(_folder(entry.path, entry.name, level + 1, depth))
        else:
            size, modified, created = _stat(entry.path)
            files.append({"name": entry.name, "created": _iso(created), "size": size, "modified": _iso(modified)})
    return {"name": name, "created": _iso(born), "folders": folders, "files": files}


def build_tree(place: Place, now: datetime | None = None) -> dict[str, Any]:
    """Walk one place into the body the server takes (PUT /api/v1/sources/{id}/tree); raise ScanError if unreadable."""
    PROGRESS.touch(place.path)
    if not os.path.isdir(place.path):
        raise ScanError(f"Folder not found: {place.path}")
    tree = _folder(place.path, os.path.basename(place.path.rstrip("/\\")), 0, place.depth)
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"generated_at": stamp, "depth": place.depth, "tree": tree}


def count_tree(node: dict[str, Any]) -> tuple[int, int, int]:
    """Return (folders, files, bytes) in a tree, counting what totals stand for."""
    if "folders" not in node:
        return (1, int(node["count"]), int(node["size"])) if "count" in node else (0, 1, int(node["size"]))
    folders, files, size = 1, 0, 0
    for child in node["folders"] + node["files"]:
        d, f, s = count_tree(child)
        folders, files, size = folders + d, files + f, size + s
    return folders, files, size


# The threads of walks that hung, per place (its path), with the path each hung on. A read stuck in the kernel
# (a CIFS share with the "hard" option) cannot be cancelled, so the thread stays; while it does, later rounds of
# that place are refused instead of piling up more stuck threads. Other places go on.
_stuck: dict[str, tuple[threading.Thread, str]] = {}


def watched_tree(place: Place, stall_seconds: float) -> dict[str, Any]:
    """Walk the place in a thread and raise ScanError if it reads nothing new for stall_seconds.

    A big place is fine as long as it keeps moving; only a read that hangs (a share that stops answering) trips it.
    The stuck thread is left behind (daemon) and the next call for the same place refuses to start until it ends.
    """
    key = place.path
    if key in _stuck:
        thread, path = _stuck[key]
        if thread.is_alive():
            raise ScanError(f"The previous scan is still stuck reading {path}; nothing scanned")
        del _stuck[key]
    result: dict[str, Any] = {}

    def work() -> None:
        """Run the walk and keep its tree or its error for the caller."""
        try:
            result["tree"] = build_tree(place)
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
    return result["tree"]
