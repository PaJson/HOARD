"""Turn game folders into snapshot items. Reads only; never changes a file.

Layouts (see the config example):

    at-folders   <game>/@Origin/<entry>   every entry (file or folder) under an @ folder is
                                          one version; names in `bundle` make the whole @
                                          folder one version (GOG installers + .bin parts)
    children     <game>/<release>         every sub-folder is one version (Scene)

Loose .url, .htm and .html files are never part of a game: a .url file gives the item a
link, the others are ignored. (Inside a folder they are left alone: they belong to it.)

Any unreadable path raises ScanError, so the caller sends nothing and the server keeps
the old catalog.
"""
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime

# @ folders that hold something other than the game itself.
ROLE_BY_ORIGIN = {"Patches": "patch", "Update": "update", "DLC": "dlc", "Xtra": "extra"}

LOOSE_SUFFIXES = (".url", ".htm", ".html")


class ScanError(Exception):
    pass


@dataclass
class Library:
    name: str
    path: str
    category: str = "games"
    layout: str = "at-folders"
    subcategory: str | None = None
    bundle: list[str] = field(default_factory=list)


def _raise(err):
    raise ScanError(f"Cannot read {err.filename}: {err.strerror}")


def tree_stats(path):
    """(total bytes, file count) of a file or a folder tree. Symlinks are not followed."""
    try:
        if os.path.isfile(path):
            return os.lstat(path).st_size, 1
        size = count = 0
        for root, _dirs, files in os.walk(path, onerror=_raise):
            for name in files:
                size += os.lstat(os.path.join(root, name)).st_size
                count += 1
        return size, count
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e


def _listdir(path):
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name.lower())
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e


def read_url_file(path):
    """The http(s) address in an Internet Shortcut file, or None."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                key, _, value = line.partition("=")
                if key.strip().lower() == "url":
                    value = value.strip()
                    return value if value.lower().startswith(("http://", "https://")) else None
    except OSError as e:
        raise ScanError(f"Cannot read {path}: {e.strerror}") from e
    return None


def _loose_file(entry, links):
    """True for a loose shortcut or web page, which is never a download. A .url file also
    adds its address to `links`."""
    name = entry.name.lower()
    if not name.endswith(LOOSE_SUFFIXES) or not entry.is_file():
        return False
    if name.endswith(".url"):
        url = read_url_file(entry.path)
        if url and url not in links:
            links.append(url)
    return True


def _version(label, path, role="main"):
    size, count = tree_stats(path)
    return {
        "label": label,
        "kind": "files",
        "role": role,
        "location": {"type": "server_path", "path": str(path)},
        "size_bytes": size,
        "file_count": count,
    }


def _scan_at_folders(lib, game):
    versions, origins, links = [], [], []
    for at in _listdir(game.path):
        if _loose_file(at, links) or not (at.name.startswith("@") and at.is_dir()):
            continue
        origin = at.name[1:]
        role = ROLE_BY_ORIGIN.get(origin, "main")
        entries = [at] if origin in lib.bundle else _listdir(at.path)
        for entry in entries:
            if entry is not at and _loose_file(entry, links):
                continue
            label = origin if entry is at else f"{origin}: {entry.name}"
            version = _version(label, entry.path, role)
            if version["file_count"]:
                versions.append(version)
                # Only folders holding the game itself count as an origin.
                if role == "main" and origin not in origins:
                    origins.append(origin)
    return versions, {"origins": origins}, links


def _scan_children(lib, game):
    versions, links = [], []
    for child in _listdir(game.path):
        if _loose_file(child, links):
            continue
        if child.is_dir():
            version = _version(child.name, child.path)
            if version["file_count"]:
                versions.append(version)
    return versions, {}, links


def scan_library(lib: Library):
    if not os.path.isdir(lib.path):
        raise ScanError(f"Library folder not found: {lib.path}")
    scan = {"at-folders": _scan_at_folders, "children": _scan_children}.get(lib.layout)
    if scan is None:
        raise ScanError(f"Unknown layout '{lib.layout}' for library {lib.name}")

    items = []
    for game in _listdir(lib.path):
        if not game.is_dir():
            continue
        versions, fields, links = scan(lib, game)
        if not versions:
            continue
        # Patches, updates, DLC and extras are not an origin: a game with only those has no
        # sub-category. With several origins the first (alphabetical) is the sub-category.
        subcategory = lib.subcategory or next(iter(fields.get("origins", [])), None)
        items.append({
            "key": f"folder:{lib.name}/{game.name}",
            "category": lib.category,
            "subcategory": subcategory,
            "title": game.name,
            "links": links,
            "fields": fields,
            "versions": versions,
        })
    return items


def build_snapshot(libraries, now=None):
    items = []
    for lib in libraries:
        items.extend(scan_library(lib))
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"generated_at": stamp, "items": items}
