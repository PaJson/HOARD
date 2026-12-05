"""Look at folders on the server's disks for the Admin page: the folder picker and the check before a place is saved.

The server's view stands in for the folder agent's: compose mounts the same folders at the same paths in both. A
share of a sleeping or switched-off PC can keep a read waiting for minutes, so each look runs in a thread of its own
and the page waits at most LOOK_SECONDS; a look still running is joined by the next one for the same path.
"""
import os
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field

# How long the page waits for a folder before it says there was no answer.
LOOK_SECONDS = 5.0
# Where the picker starts and what it never leaves: compose mounts /srv (HOARD_PICK_ROOTS, separated like PATH).
DEFAULT_ROOTS = "/srv"
# Folders a disk keeps for its system (Windows shares, Linux file systems): never a library, so the picker hides them.
SYSTEM = {"$recycle.bin", "system volume information", "lost+found"}

_lock = threading.Lock()
_looking: dict[str, Future["Look"]] = {}


@dataclass(frozen=True)
class Look:
    """What one look at a folder found: state ok, missing, file, refused, error or slow; for ok its sub-folders."""
    state: str
    folders: list[str] = field(default_factory=list)
    error: str = ""


def roots() -> list[str]:
    """Return the folders the picker may show, each with everything below it (HOARD_PICK_ROOTS, default /srv)."""
    raw = os.environ.get("HOARD_PICK_ROOTS", "").strip() or DEFAULT_ROOTS
    return [os.path.normpath(r) for r in raw.split(os.pathsep) if r.strip()]


def root_of(path: str) -> str | None:
    """Return the root a path lies in (itself included), or None when it is outside every root or not absolute."""
    if not path or not os.path.isabs(path):
        return None
    path = os.path.normpath(path)
    for root in roots():
        try:
            if os.path.commonpath([root, path]) == root:
                return root
        except ValueError:
            # Another drive on Windows.
            continue
    return None


def _read(path: str) -> Look:
    """Read one folder's sub-folders, names sorted without case; hidden ones (a leading dot) and SYSTEM left out."""
    try:
        with os.scandir(path) as entries:
            names = [e.name for e in entries
                     if not e.name.startswith(".") and e.name.casefold() not in SYSTEM and e.is_dir()]
    except FileNotFoundError:
        return Look("missing")
    except NotADirectoryError:
        return Look("file")
    except PermissionError:
        return Look("refused")
    except OSError as e:
        return Look("error", error=e.strerror or str(e))
    return Look("ok", sorted(names, key=str.casefold))


def _run(path: str, found: Future[Look]) -> None:
    """Do one look in its thread, then let the next look at this path start afresh."""
    try:
        found.set_result(_read(path))
    finally:
        with _lock:
            _looking.pop(path, None)


def look(path: str, wait: float | None = None) -> Look:
    """Look at a folder, waiting at most `wait` seconds (LOOK_SECONDS); state slow when it did not answer in time.

    A read stuck on a share cannot be cancelled, so its thread is left to finish and a later look at the same path
    waits on it instead of starting another (a share that wakes up answers the next try at once).
    """
    path = os.path.normpath(path)
    with _lock:
        found = _looking.get(path)
        if found is None:
            found = Future()
            _looking[path] = found
            threading.Thread(target=_run, args=(path, found), daemon=True, name=f"look {path}").start()
    try:
        return found.result(timeout=LOOK_SECONDS if wait is None else wait)
    except TimeoutError:
        return Look("slow")


# What the page says when a look did not find a folder; {path} is the folder.
TROUBLE = {
    "missing": "There is no folder {path}.",
    "file": "{path} is a file, not a folder.",
    "refused": "HOARD may not read {path}: its owner or permissions keep it out (HOARD_UID and HOARD_GID in .env).",
    "error": "{path} cannot be read: {error}.",
    "slow": "No answer from {path} within {seconds:g} seconds: the share may be asleep or its PC switched off.",
}


def trouble(found: Look, path: str) -> str:
    """Say in a sentence why a look found no folder (empty for a folder that is there)."""
    text = TROUBLE.get(found.state, "")
    return text.format(path=path, error=found.error, seconds=LOOK_SECONDS) if text else ""
