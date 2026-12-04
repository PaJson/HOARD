"""Turn movie and TV show folders into snapshot items (the layouts "movies" and "shows").

Folders follow the media servers' naming: `Title (Year) {tmdb-123}` for a movie, `Show {tvdb-456}/Season 01 (2020)`
for a show. The id in braces becomes an external id, so copies in several libraries are one movie and the server
can look it up without guessing. Reads only, like the rest of the scanner.
"""
import os
import re
from typing import Any

# The scanner imports this module, so these come from it at call time without a cycle at import time.
from . import scanner

VIDEO_SUFFIXES = (".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ts", ".m2ts", ".wmv", ".mov", ".mpg", ".mpeg",
                  ".iso", ".vob")
# {tmdb-65}, {tvdb-78020}, {imdb-tt0083922}: the id a media server matches the folder by.
ID_TAG = re.compile(r"\s*\{(tmdb|tvdb|imdb)-([^}]+)\}", re.IGNORECASE)
EDITION_TAG = re.compile(r"\{edition-([^}]+)\}", re.IGNORECASE)
YEAR = re.compile(r"\((\d{4})(?:-\d{4})?\)")
# [BluRay - 1080p - H264 - Eng (AC3 5.1) - ...]: source, resolution and codec come first.
QUALITY = re.compile(r"\[([^\]]+)\]")
RESOLUTION = re.compile(r"(?<![a-z0-9])(\d{3,4}p)(?![a-z0-9])", re.IGNORECASE)
SEASON = re.compile(r"^season\s*(\d+)", re.IGNORECASE)
SPECIALS = "specials"


def ids_of(name: str) -> tuple[str, dict[str, str]]:
    """Split a folder name into its title (the braces removed) and its ids: ('8 Mile (2002)', {'tmdb': '65'})."""
    ids = {m.group(1).lower(): m.group(2).strip() for m in ID_TAG.finditer(name)}
    return " ".join(ID_TAG.sub("", name).split()), ids


def year_of(title: str) -> int | None:
    """Return the year in brackets in a title, the first one of a range: 'Season 03 (1988-1989)' -> 1988."""
    m = YEAR.search(title)
    return int(m.group(1)) if m else None


def is_video(name: str) -> bool:
    """True for a video file name."""
    return name.lower().endswith(VIDEO_SUFFIXES)


def quality(name: str) -> str:
    """Return a short description of a video file: 'BluRay 1080p H264 · Extended', or its resolution, or ''."""
    edition = EDITION_TAG.search(name)
    m = QUALITY.search(name)
    if m:
        text = " ".join(p.strip() for p in m.group(1).split(" - ")[:3])
    else:
        res = RESOLUTION.search(name)
        text = res.group(1) if res else ""
    if edition:
        text = f"{text} · {edition.group(1)}" if text else edition.group(1)
    return text


def _videos(path: str) -> list[str]:
    """Return the names of the video files directly in a folder, sorted."""
    return [e.name for e in scanner._listdir(path) if e.is_file() and is_video(e.name)]


def _movie(lib: "scanner.Library", folder: os.DirEntry[str], key: str,
           collection: str | None = None) -> dict[str, Any] | None:
    """Build the item of one movie folder: the whole folder is one version, labelled by its video files."""
    title, ids = ids_of(folder.name)
    labels = list(dict.fromkeys(q for q in (quality(v) for v in _videos(folder.path)) if q))
    version = scanner._version(" / ".join(labels) or "Movie", folder.path, "main", lib.subcategory or lib.name)
    if not version["file_count"]:
        return None
    fields: dict[str, Any] = {"year": year_of(title)}
    if collection:
        fields["collection"] = collection
    return {"key": key, "category": lib.category, "subcategory": lib.subcategory, "title": title,
            "external_ids": ids, "fields": fields, "versions": [version]}


def scan_movies(lib: "scanner.Library") -> list[dict[str, Any]]:
    """Scan `<movie>/...` folders; a folder without an id whose sub-folders have ids is a collection of movies."""
    items = []
    for entry in scanner._listdir(lib.path):
        if not entry.is_dir():
            continue
        key = f"folder:{lib.name}/{entry.name}"
        inner = [] if ids_of(entry.name)[1] else [d for d in scanner._listdir(entry.path)
                                                  if d.is_dir() and ids_of(d.name)[1]]
        if inner:
            # Modstrilogin (2001)/Det sociala arvet (1993) {tmdb-56504}/...: each one is a movie of its own.
            found = [_movie(lib, d, f"{key}/{d.name}", collection=entry.name) for d in inner]
        else:
            found = [_movie(lib, entry, key)]
        items.extend(i for i in found if i)
    return items


def _show(lib: "scanner.Library", folder: os.DirEntry[str]) -> dict[str, Any] | None:
    """Build the item of one show: every season (and Specials) is a version, other folders are extras.

    `fields.season_episodes` counts the episodes per season number ("0" is Specials); the server compares it with the
    last scan to tell a new season from new episodes, so renaming a season folder is no news.
    """
    title, ids = ids_of(folder.name)
    versions, seasons, episodes, first_year = [], 0, 0, None
    per_season: dict[str, int] = {}
    heading = lib.subcategory or lib.name
    for entry in scanner._listdir(folder.path):
        if entry.is_dir():
            season = SEASON.match(entry.name)
            if season or entry.name.lower() == SPECIALS:
                count = sum(1 for root, _d, files in os.walk(entry.path) for f in files if is_video(f))
                label = f"{entry.name} · {count} episode{'' if count == 1 else 's'}"
                version = scanner._version(label, entry.path, "main", heading)
                number = str(int(season.group(1))) if season else "0"
                per_season[number] = per_season.get(number, 0) + count
                if season:
                    seasons += 1
                    episodes += count
                    if int(season.group(1)) == 1 or first_year is None:
                        first_year = year_of(entry.name) or first_year
            else:
                version = scanner._version(entry.name, entry.path, "extra", heading)
        elif is_video(entry.name):
            version = scanner._version(entry.name, entry.path, "main", heading)
        else:
            continue  # posters, .nfo files and the like next to the seasons
        if version["file_count"]:
            versions.append(version)
    if not versions:
        return None
    return {"key": f"folder:{lib.name}/{folder.name}", "category": lib.category, "subcategory": lib.subcategory,
            "title": title, "external_ids": ids, "versions": versions,
            "fields": {"year": year_of(title) or first_year, "seasons": seasons, "episodes": episodes,
                       "season_episodes": per_season}}


def scan_shows(lib: "scanner.Library") -> list[dict[str, Any]]:
    """Scan `<show>/Season NN/...` folders into one item per show."""
    found = [_show(lib, e) for e in scanner._listdir(lib.path) if e.is_dir()]
    return [i for i in found if i]
