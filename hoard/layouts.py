"""Turn a place's folder tree, as the folder agent sent it, into snapshot items with the place's layout.

The agent lists folders and files and decides nothing; this is where a game folder, a release, a movie or a show
season is recognised (step 6b). A layout is a named record in the database (table `layouts`, edited on the Admin
page, started from TEMPLATE): game layouts are path patterns (see _game), movies and shows are read by built-in code.
"""
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from . import gog_names

# A layout's kind and the category its libraries hold.
KINDS = {"games": "games", "movies": "movies", "shows": "tv"}
# How many folder levels below the place the agent lists for movies and shows (a game layout's depth is its longest
# pattern's); the folders at that level come as totals. None: all of it (a season counts its videos however deep).
FIXED_DEPTH: dict[str, int | None] = {"movies": 3, "shows": None}
# Loose .url, .htm and .html files are link files, never part of a game: skipped (a folder's own are left alone).
LOOSE_SUFFIXES = (".url", ".htm", ".html")
# Files that are neither a game nor worth a remark.
IGNORED_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}
NAME_MAX = 100
MAX_PATTERNS = 8
# What a pattern (or the layout's "anything else") does with what it takes: `expected` is how the library should look,
# `misplaced` is read all the same (nothing disappears) but the Folder check reports it, `ignore` is skipped silently.
MODES = {"expected": "Expected", "misplaced": "Misplaced", "ignore": "Ignore"}
# What happens to a folder in a game folder that no pattern takes (the layout's `rest`): misplaced or ignore only.
REST_MODES = {key: MODES[key] for key in ("misplaced", "ignore")}
ADVICE_MAX = 200
# The file types a new movies or shows layout counts as videos (labels, editions, episodes); edited per layout.
VIDEO_SUFFIXES = (".mkv", ".mp4", ".avi", ".m4v", ".webm", ".ts", ".m2ts", ".wmv", ".mov", ".mpg", ".mpeg",
                  ".iso", ".vob")
MAX_VIDEO_TYPES = 40


class TreeError(ValueError):
    """The tree is not one this layout can read (too shallow, or not in the agent's shape)."""


@dataclass(frozen=True)
class Layout:
    """A named way to lay out a library's folders: its kind and its patterns, each (text, mode, advice).

    Misplaced is read but reported by the Folder check, ignore is skipped; `rest` is the same for a folder no
    pattern takes. Movies and shows are built in and edit only `videos` (file types), `ids` (ids in folder names)
    and, for movies, `loose` (a video straight in the library is a movie too).
    """
    name: str
    kind: str
    patterns: tuple[tuple[str, str, str], ...]
    about: str = ""
    videos: tuple[str, ...] = ()
    rest: str = "misplaced"
    ids: bool = True
    loose: bool = False

    @property
    def category(self) -> str:
        """Return the category its libraries hold."""
        return KINDS[self.kind]

    @property
    def depth(self) -> int | None:
        """Return how many folder levels the agent must list (None: all)."""
        if self.kind != "games":
            return FIXED_DEPTH[self.kind]
        return max(len(text.split("/")) for text, _mode, _advice in self.patterns)

    @property
    def marker(self) -> str:
        """Return the marker of the first group pattern (what advice puts before a group folder's name), else @."""
        return next((p.marker for p in self.game_patterns() if p.marker), "@") if self.kind == "games" else "@"

    def game_patterns(self) -> list["Pattern"]:
        """Return the parsed patterns, group patterns first (a marked folder is a group before it is a release)."""
        found = [parse_pattern(text, mode, advice) for text, mode, advice in self.patterns]
        return sorted(found, key=lambda p: p.marker is None)


TEMPLATE = (
    Layout("group-folders", "games", (("{game}/@{group}/{release}", "expected", ""), ("{game}/{folder}", "misplaced", "")),
           "each game folder holds group folders marked with @: the game itself (named after where it came from), "
           "@Update, @DLC, @Extras/<Name>"),
    Layout("release-folders", "games", (("{game}/{folder}", "expected", ""), ("{game}/@{group}/{release}", "expected", "")),
           "each game folder holds release folders (Scene style), the words in a name say what each is; group "
           "folders may sit next to them"),
    Layout("movies", "movies", (), "the whole movie folder is one release", VIDEO_SUFFIXES),
    Layout("shows", "shows", (), "every season is a release, other folders are extras", VIDEO_SUFFIXES),
)

# How a movies or shows layout is written on the Layouts page, with and without ids in folder names.
MEDIA_PATTERNS = {"movies": "{title} ({year}) {catalog-ID}", "shows": "{show} {catalog-ID}/Season NN"}
# What {catalog-ID} stands for (ID_TAG reads them), shown beside the pattern.
CATALOG_IDS = "{tmdb-N}, {tvdb-N} or {imdb-N}"


def media_patterns(kind: str, ids: bool) -> tuple[tuple[str, str, str], ...]:
    """Return the one pattern a built-in movies or shows layout shows, without the id part when ids are off."""
    text = MEDIA_PATTERNS[kind]
    return ((text if ids else text.replace(" {catalog-ID}", ""), "expected", ""),)


# What a new place, or one whose layout is unknown, is read with.
DEFAULT = TEMPLATE[0].name


def deep_enough(layout: Layout, depth: int | None) -> bool:
    """Say whether a tree listed to `depth` holds what the layout reads."""
    need = layout.depth
    return depth is None or (need is not None and depth >= need)


# --- Stored layouts -------------------------------------------------------------------------------------------------

def _of_row(row: sqlite3.Row) -> Layout:
    """Build a Layout from its table row."""
    ids = bool(row["ids"])
    loose = bool(row["loose"]) and row["kind"] == "movies"
    if row["kind"] != "games":
        # Their code is built in: the stored patterns are never read, the shown one follows the ids setting.
        patterns = media_patterns(row["kind"], ids)
    else:
        patterns = tuple((str(t), str(m), str(a)) for t, m, a in json.loads(row["patterns"]))
    return Layout(row["name"], row["kind"], patterns, row["about"], tuple(row["videos"].split()), row["rest"], ids,
                  loose)


def seed(conn: sqlite3.Connection) -> bool:
    """Fill an empty layouts table from the template; return True when it did."""
    if conn.execute("SELECT 1 FROM layouts LIMIT 1").fetchone():
        return False
    with conn:
        for layout in TEMPLATE:
            _insert(conn, layout)
    return True


def _insert(conn: sqlite3.Connection, layout: Layout) -> None:
    """Store a new layout (inside the caller's transaction)."""
    conn.execute("INSERT INTO layouts (name, kind, patterns, about, videos, rest, ids, loose)"
                 " VALUES (?,?,?,?,?,?,?,?)",
                 (layout.name, layout.kind, json.dumps([list(p) for p in layout.patterns]), layout.about,
                  " ".join(layout.videos), layout.rest, int(layout.ids), int(layout.loose)))


def load(conn: sqlite3.Connection) -> dict[str, Layout]:
    """Return every layout by name: games first, then movies and shows, each by name."""
    rows = conn.execute("SELECT * FROM layouts ORDER BY CASE kind WHEN 'games' THEN 0 WHEN 'movies' THEN 1 ELSE 2"
                        " END, name COLLATE NOCASE").fetchall()
    return {r["name"]: _of_row(r) for r in rows}


def get(conn: sqlite3.Connection, name: str) -> Layout | None:
    """Return one layout by name, or None."""
    row = conn.execute("SELECT * FROM layouts WHERE name = ?", (name,)).fetchone()
    return _of_row(row) if row else None


def users(conn: sqlite3.Connection, name: str) -> list[int]:
    """Return the ids of the folder places that use a layout."""
    return [r[0] for r in conn.execute("SELECT id FROM sources WHERE kind = 'folder' AND layout = ? ORDER BY id",
                                       (name,))]


def save(conn: sqlite3.Connection, old: str | None, layout: Layout) -> None:
    """Store a new layout (`old` None) or replace one; a new name is given to every place that used the old one."""
    with conn:
        if old is None:
            _insert(conn, layout)
            return
        conn.execute("UPDATE layouts SET name = ?, kind = ?, patterns = ?, about = ?, videos = ?, rest = ?, ids = ?,"
                     " loose = ? WHERE name = ?",
                     (layout.name, layout.kind, json.dumps([list(p) for p in layout.patterns]), layout.about,
                      " ".join(layout.videos), layout.rest, int(layout.ids), int(layout.loose), old))
        if layout.name != old:
            conn.execute("UPDATE sources SET layout = ? WHERE kind = 'folder' AND layout = ?", (layout.name, old))


def delete(conn: sqlite3.Connection, name: str) -> None:
    """Delete a layout no place uses; raise ValueError when one does."""
    if users(conn, name):
        raise ValueError(f"The layout {name} is used by a place: give the place another layout first.")
    with conn:
        conn.execute("DELETE FROM layouts WHERE name = ?", (name,))


def from_form(fields: dict[str, str], known: dict[str, Layout], old: Layout | None) -> tuple[Layout, list[str]]:
    """Read a game layout from the Layouts page's form; return it with what is wrong with it.

    The form has rows `pattern_N`, `mode_N` and `advice_N` (empty rows are left out) and the field `rest`. Editing a
    movies or shows layout changes its name, note, video file types (`videos`, see video_types) and `ids` (a checkbox,
    so a form with `videos` but no `ids` means off; `loose` likewise). A copy has no `old`: `kind` names its kind.
    """
    name = " ".join(fields.get("name", "").split())
    about = " ".join(fields.get("about", "").split())
    errors = []
    if not name:
        errors.append("Give the layout a name.")
    if len(name) > NAME_MAX or len(about) > 200:
        errors.append(f"A name may be at most {NAME_MAX} characters, a note 200.")
    if name in known and (old is None or old.name != name):
        errors.append(f"There is already a layout called {name}.")
    kind = old.kind if old is not None else fields.get("kind", "games")
    if kind in ("movies", "shows"):
        # A form without the field (an older page) keeps the layout's types.
        videos, wrong = video_types(fields["videos"]) if "videos" in fields else (old.videos if old else (), [])
        ids = (fields.get("ids") == "on") if "videos" in fields else (old.ids if old else True)
        loose = kind == "movies" and ((fields.get("loose") == "on") if "videos" in fields
                                      else bool(old and old.loose))
        return Layout(name, kind, media_patterns(kind, ids), about, videos, "misplaced", ids, loose), errors + wrong
    patterns = []
    for n in range(MAX_PATTERNS):
        text = "/".join(part.strip() for part in fields.get(f"pattern_{n}", "").split("/")).strip("/")
        if not text:
            continue
        mode = fields.get(f"mode_{n}", "expected")
        advice = " ".join(fields.get(f"advice_{n}", "").split())
        if mode not in MODES:
            errors.append(f"A pattern is Expected, Misplaced or Ignore, not {mode!r}.")
        if len(advice) > ADVICE_MAX:
            errors.append(f"Advice may be at most {ADVICE_MAX} characters.")
        try:
            parse_pattern(text)
        except ValueError as e:
            errors.append(str(e))
        patterns.append((text, mode, advice))
    if not patterns:
        errors.append("Give the layout at least one pattern.")
    if len({p[0] for p in patterns}) != len(patterns):
        errors.append("A pattern is written twice.")
    rest = fields.get("rest", "misplaced")
    if rest not in REST_MODES:
        errors.append("Anything else is either Misplaced or Ignore.")
    return Layout(name, "games", tuple(patterns), about, (), rest), errors


def video_types(text: str) -> tuple[tuple[str, ...], list[str]]:
    """Read a list of file types ("mkv, .MP4 avi"): lower case, each with its dot, in the order written, once each.

    Return them with what is wrong with the list (a type with characters other than letters and digits, too many,
    or none at all).
    """
    found = tuple(dict.fromkeys("." + t.lower().lstrip(".") for t in re.split(r"[\s,;]+", text) if t.strip(".")))
    errors = []
    bad = [t for t in found if not re.fullmatch(r"\.[a-z0-9]{1,10}", t)]
    if bad:
        errors.append(f"A file type is letters and digits after a dot (.mkv), not {', '.join(bad)}.")
    if not found:
        errors.append("Give at least one video file type, such as .mkv.")
    if len(found) > MAX_VIDEO_TYPES:
        errors.append(f"At most {MAX_VIDEO_TYPES} video file types.")
    return found, errors


# --- Reading the tree -----------------------------------------------------------------------------------------------

def is_folder(node: dict[str, Any]) -> bool:
    """Say whether a node is a folder (listed, or sent as totals)."""
    return "folders" in node or "count" in node


def entries(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a listed folder's folders and files together, sorted by name in any case (as the agent read them)."""
    return sorted(node.get("folders", []) + node.get("files", []), key=lambda n: str(n["name"]).lower())


def totals(node: dict[str, Any]) -> tuple[int, int, str | None]:
    """Return (bytes, files, newest modification time) of a file or of everything inside a folder."""
    if not is_folder(node):
        return int(node["size"]), 1, node.get("modified")
    if "count" in node:
        return int(node["size"]), int(node["count"]), node.get("newest")
    size = count = 0
    newest = None
    for child in node["folders"] + node["files"]:
        s, c, n = totals(child)
        size, count = size + s, count + c
        # The times are UTC text of one shape, so the latest sorts last.
        if n is not None and (newest is None or n > newest):
            newest = n
    return size, count, newest


# ext4 keeps a time as 32 bits of seconds plus two epoch bits; a file written with wrong epoch bits shows a birth
# time whole steps of 2**32 seconds (136 years) late: 2160, 2297, 2434 (seen on the test server's media disk, 2026-12-07).
EPOCH_STEP = timedelta(seconds=2**32)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def repair_time(stamp: str | None, now: datetime | None = None) -> str | None:
    """Return a time the agent sent, moved back by whole 2**32 s steps when it lies in the future (see EPOCH_STEP).

    Only an exact step is undone, so the low 32 bits, which ext4 stored right, keep the real time to the second.
    """
    if not stamp:
        return stamp
    try:
        when = datetime.strptime(stamp, TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return stamp
    limit = (now or datetime.now(UTC)) + timedelta(days=1)
    if when <= limit:
        return stamp
    while when > limit:
        when -= EPOCH_STEP
    return when.strftime(TIME_FORMAT) if when.year >= 1980 else None


def _release(label: str, node: dict[str, Any], path: str, origin: str | None = None, folder: str | None = None,
             role: str | None = None) -> dict[str, Any]:
    """Build one snapshot release for a file or folder of the tree, with size, count and dates.

    `folder` is the @ folder it sits in (without the @). The role is left to the rules unless given (media).
    """
    size, count, newest = totals(node)
    return {
        "label": label,
        "delivery": "files",
        **({"role": role} if role else {}),
        "origin": origin,
        "folder": folder,
        # is_dir tells the page whether a row can be expanded, without touching the disk.
        "location": {"type": "server_path", "path": path, "is_dir": is_folder(node)},
        "size_bytes": size,
        "file_count": count,
        "created_at": repair_time(node.get("created")),
        "modified_at": newest,
    }


def _loose_file(node: dict[str, Any]) -> bool:
    """True for a loose shortcut or web page: a link file, never a download."""
    return not is_folder(node) and str(node["name"]).lower().endswith(LOOSE_SUFFIXES)


def _stray(node: dict[str, Any]) -> bool:
    """Say whether a file is out of place where folders are expected (link files and desktop.ini are not)."""
    return not is_folder(node) and not _loose_file(node) and str(node["name"]).lower() not in IGNORED_FILES


# --- Games ----------------------------------------------------------------------------------------------------------
# A game layout is a list of path patterns below the place: `{game}` a game folder, `@{group}` a folder whose name
# starts with the marker before `{group}` (its entries are releases), `{release}` a folder or file that is one
# release, `{file}` / `{folder}` only a file / a folder. The first pattern that takes an entry of a game folder decides.
TAKES = {"{release}": "release", "{file}": "file", "{folder}": "folder"}


@dataclass(frozen=True)
class Pattern:
    """One parsed game pattern: the group marker (None without a group level), what its last level takes, and what
    to do with it (a mode of MODES, with the advice the Folder check gives for a misplaced one)."""
    marker: str | None
    takes: str
    text: str = ""
    mode: str = "expected"
    advice: str = ""

    @property
    def expected(self) -> bool:
        """Say whether the Folder check expects what the pattern takes."""
        return self.mode == "expected"

    def fits(self, node: dict[str, Any]) -> bool:
        """Say whether a node is what the last level takes (a release is either a folder or a file)."""
        return self.takes == "release" or (self.takes == "folder") == is_folder(node)


def parse_pattern(text: str, mode: str = "expected", advice: str = "") -> Pattern:
    """Read `{game}/@{group}/{release}`, `{game}/{folder}` and the like; raise ValueError for anything else."""
    parts = text.strip().split("/")
    if parts[0] != "{game}" or len(parts) not in (2, 3) or parts[-1] not in TAKES:
        raise ValueError(f"Not a game pattern: {text!r}. It starts with {{game}}, may have a group level like "
                         "@{group}, and ends with {release}, {file} or {folder}.")
    marker = None
    if len(parts) == 3:
        if not parts[1].endswith("{group}") or len(parts[1]) == len("{group}") or "{" in parts[1][:-7]:
            raise ValueError(f"The middle level must be a marker and {{group}}, like @{{group}}: {text!r}")
        marker = parts[1][:-len("{group}")]
    return Pattern(marker, TAKES[parts[-1]], text.strip(), mode, advice)


def pattern_of(group: str | None, is_dir: bool, patterns: list[Pattern]) -> Pattern | None:
    """Return the pattern that took a stored release: `group` is its group folder's full name (None when it sits
    straight in the game folder), `is_dir` whether it is a folder. The Folder check reads the pattern's mark."""
    if group is not None:
        return next((p for p in patterns if p.marker is not None and group.startswith(p.marker)), None)
    return next((p for p in patterns if p.marker is None and (p.takes == "release" or (p.takes == "folder") == is_dir)),
                None)


def _game(place: Any, game: dict[str, Any], path: str, patterns: list[Pattern], notes: list[dict[str, str]],
          rest: str = "misplaced") -> list[dict[str, Any]]:
    """Read one game folder into releases with the layout's patterns: the first that takes an entry decides.

    A release straight in the game folder takes the place's origin (Scene in a Scene library) and the rules read
    the words in its name. Empty folders and stray files go to `notes`. A folder no pattern takes is read as a
    release when `rest` is misplaced (the Folder check reports it) and skipped on ignore; a file, as a stray.
    """
    name = game["name"]
    releases = []
    children = entries(game)
    if not children:
        notes.append({"path": name, "kind": "empty"})
    for entry in children:
        if _loose_file(entry):
            # A link file is never a release, whatever the patterns say.
            continue
        where = os.path.join(path, entry["name"])
        pattern = next((p for p in patterns if (p.marker is not None and is_folder(entry)
                                                 and entry["name"].startswith(p.marker))
                        or (p.marker is None and p.fits(entry)
                            and not any(q.marker and entry["name"].startswith(q.marker) for q in patterns))), None)
        if pattern is None and (rest == "ignore" or not is_folder(entry)):
            # Nothing takes it: a file is a stray (unless a link file or desktop.ini), skipped without a word on ignore.
            if rest != "ignore" and _stray(entry):
                notes.append({"path": f"{name}/{entry['name']}", "kind": "loose-file"})
            continue
        if pattern is not None and pattern.mode == "ignore":
            continue
        if pattern is not None and pattern.marker is not None:
            releases += _group(place, entry, where, pattern, notes, name)
            continue
        release = _release(entry["name"], entry, where, place.origin or place.library)
        if release["file_count"]:
            releases.append(release)
        else:
            notes.append({"path": f"{name}/{entry['name']}", "kind": "empty"})
    return releases


def _group(place: Any, group: dict[str, Any], path: str, pattern: Pattern, notes: list[dict[str, str]],
           game: str) -> list[dict[str, Any]]:
    """Read <game>/@Group/<entry>: one release per entry the pattern takes, or the whole folder for a `bundle` name.

    The rules read the group's name (GOG is the game, Update an update) and, in an extras folder, the entry's name.
    """
    folder = group["name"][len(pattern.marker or ""):]
    children = entries(group)
    if not children:
        notes.append({"path": f"{game}/{group['name']}", "kind": "empty"})
    whole = folder in place.bundle
    if whole and children:
        found = _gog_parts(place, group, path, folder, children, notes, game)
        if found is not None:
            return found
    releases = []
    for entry in [group] if whole else children:
        if not whole and (_loose_file(entry) or not pattern.fits(entry)):
            continue
        where = path if whole else os.path.join(path, entry["name"])
        release = _release(folder if whole else entry["name"], entry, where, place.origin or None, folder)
        if release["file_count"]:
            releases.append(release)
        elif children:
            # Holds no files (only empty folders): no release, but worth a note. An empty group is noted above.
            notes.append({"path": f"{game}/{group['name']}" + ("" if whole else f"/{entry['name']}"),
                          "kind": "empty"})
    return releases


def _gog_parts(place: Any, group: dict[str, Any], path: str, folder: str, children: list[dict[str, Any]],
               notes: list[dict[str, str]], game: str) -> list[dict[str, Any]] | None:
    """Read a bundle folder of GOG installers as the game and its DLC, or None to read it as one plain release.

    The game's release is labelled with its version, "GOG (v1.5.6)"; each DLC installer is a release of its own role
    with its files named in `location.only` (the path stays the folder). Unclear folders get a Folder check note.
    """
    files = [c for c in children if not is_folder(c)]
    names = [c["name"] for c in files]
    installers = [i for n in names if (i := gog_names.read_installer(n))]
    if not installers:
        return None
    where = f"{game}/{group['name']}"
    parts = gog_names.split_folder(names, {c["name"]: int(c.get("size") or 0) for c in files})
    if parts is None:
        if len(installers) > 1:
            notes.append({"path": where, "kind": "gog-unclear",
                          "message": f"{len(installers)} installers and no clear game among them: kept as one release"})
        elif installers[0].version is None:
            notes.append({"path": where, "kind": "gog-version", "message": "no version in the installer's name"})
        else:
            return [_release(f"{folder} (v{installers[0].version})", group, path, place.origin or None, folder)]
        return None
    if parts[0].installer.version is None:
        notes.append({"path": where, "kind": "gog-version", "message": "no version in the game installer's name"})
    by_name = {c["name"]: c for c in files}
    releases = []
    for part in parts:
        node = {"name": group["name"], "created": group.get("created"), "folders": [],
                "files": [by_name[n] for n in part.files]}
        label = part.label.replace("GOG", folder, 1) if part.is_base else part.label
        release = _release(label, node, path, place.origin or None, folder, None if part.is_base else "dlc")
        release["location"]["only"] = part.files
        release["location"]["is_dir"] = True
        releases.append(release)
    return releases


def _games(place: Any, layout: Layout, tree: dict[str, Any], notes: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Read a game library: one item per game folder that holds a release; stray files at the top are noted."""
    patterns = layout.game_patterns()
    items = []
    for game in entries(tree):
        if not is_folder(game):
            if _stray(game):
                notes.append({"path": game["name"], "kind": "loose-file"})
            continue
        releases = _game(place, game, os.path.join(place.path, game["name"]), patterns, notes, layout.rest)
        if releases:
            items.append({"key": f"folder:{game['name']}", "category": layout.category, "title": game["name"],
                          "releases": releases})
    return items


# --- Movies and shows -----------------------------------------------------------------------------------------------
# Folders follow the media servers' naming: `Title (Year) {tmdb-123}` for a movie, `Show {tvdb-456}/Season 01 (2020)`
# for a show. The id in braces becomes an external id, so copies in several libraries are one movie and the server
# can look it up without guessing.

# {tmdb-65}, {tvdb-78020}, {imdb-tt0083922}: the id a media server matches the folder by.
ID_TAG = re.compile(r"\s*\{(tmdb|tvdb|imdb)-([^}]+)\}", re.IGNORECASE)
EDITION_TAG = re.compile(r"\{edition-([^}]+)\}", re.IGNORECASE)
YEAR = re.compile(r"\((\d{4})(?:-\d{4})?\)")
# [BluRay - 1080p - H264 - Eng (AC3 5.1) - ...]: source, resolution and codec come first.
QUALITY = re.compile(r"\[([^\]]+)\]")
RESOLUTION = re.compile(r"(?<![a-z0-9])(\d{3,4}p)(?![a-z0-9])", re.IGNORECASE)
SEASON = re.compile(r"^season\s*(\d+)", re.IGNORECASE)
SPECIALS = "specials"


def ids_of(name: str, read: bool = True) -> tuple[str, dict[str, str]]:
    """Split a folder name into its title (the braces removed) and its ids: ('8 Mile (2002)', {'tmdb': '65'}).

    With `read` off (the layout does not use ids in folder names) the name is the title as it stands.
    """
    if not read:
        return " ".join(name.split()), {}
    ids = {m.group(1).lower(): m.group(2).strip() for m in ID_TAG.finditer(name)}
    return " ".join(ID_TAG.sub("", name).split()), ids


def year_of(title: str) -> int | None:
    """Return the year in brackets in a title, the first one of a range: 'Season 03 (1988-1989)' -> 1988."""
    m = YEAR.search(title)
    return int(m.group(1)) if m else None


def is_video(name: str, videos: tuple[str, ...]) -> bool:
    """True for a file name that ends in one of the layout's video file types."""
    return name.lower().endswith(videos)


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


def _videos(node: dict[str, Any], videos: tuple[str, ...]) -> list[str]:
    """Return the names of the video files directly in a folder, sorted."""
    return [e["name"] for e in entries(node) if not is_folder(e) and is_video(e["name"], videos)]


def _movie(place: Any, folder: dict[str, Any], path: str, key: str, category: str, videos: tuple[str, ...],
           collection: str | None = None, read_ids: bool = True) -> dict[str, Any] | None:
    """Build the item of one movie folder: the whole folder is one release, labelled by its video files."""
    title, ids = ids_of(folder["name"], read_ids)
    labels = list(dict.fromkeys(q for q in (quality(v) for v in _videos(folder, videos)) if q))
    release = _release(" / ".join(labels) or "Movie", folder, path, place.origin or place.library, role="main")
    if not release["file_count"]:
        return None
    # The editions its videos are ({edition-Extended}; a video without a tag is the plain one, ""), for the lists.
    editions = sorted({(m.group(1) if (m := EDITION_TAG.search(v)) else "") for v in _videos(folder, videos)})
    fields: dict[str, Any] = {"year": year_of(title), "editions": editions}
    if collection:
        fields["collection"] = collection
    return {"key": key, "category": category, "title": title, "external_ids": ids, "fields": fields,
            "releases": [release]}


def _loose_movie(place: Any, video: dict[str, Any], sidecars: list[dict[str, Any]], category: str,
                 read_ids: bool) -> dict[str, Any]:
    """Build the item of a video lying straight in the library: the title and year come from its file name.

    The release is the video file; the files that share its base name (subtitles, .nfo) are named in
    `location.also`, so they are known as part of it. The key says it is a file, so it never meets a folder's.
    """
    base = video["name"].rsplit(".", 1)[0]
    title, ids = ids_of(base, read_ids)
    path = os.path.join(place.path, video["name"])
    release = _release(quality(video["name"]) or "Movie", video, path, place.origin or place.library, role="main")
    release["location"]["also"] = [os.path.join(place.path, s["name"]) for s in sidecars]
    editions = [m.group(1) if (m := EDITION_TAG.search(video["name"])) else ""]
    return {"key": f"file:{video['name']}", "category": category, "title": title, "external_ids": ids,
            "fields": {"year": year_of(title), "editions": editions}, "releases": [release]}


def _movies(place: Any, tree: dict[str, Any], category: str, videos: tuple[str, ...],
            read_ids: bool = True, loose: bool = False) -> list[dict[str, Any]]:
    """Read `<movie>/...` folders; a folder without an id whose sub-folders have ids is a collection of movies.

    With `loose`, a video file straight in the library is a movie as well, the files named like it its sidecars.
    """
    items = []
    top = entries(tree)
    for entry in top:
        if not is_folder(entry):
            if loose and is_video(entry["name"], videos):
                base = entry["name"].rsplit(".", 1)[0].lower()
                sidecars = [e for e in top if not is_folder(e) and e is not entry and not is_video(e["name"], videos)
                            and e["name"].rsplit(".", 1)[0].lower().startswith(base)
                            and e["name"][len(base):len(base) + 1] in ("", ".")]
                items.append(_loose_movie(place, entry, sidecars, category, read_ids))
            continue
        key = f"folder:{entry['name']}"
        path = os.path.join(place.path, entry["name"])
        inner = [] if ids_of(entry["name"], read_ids)[1] else [d for d in entries(entry)
                                                               if is_folder(d) and ids_of(d["name"], read_ids)[1]]
        if inner:
            # Modstrilogin (2001)/Det sociala arvet (1993) {tmdb-56504}/...: each one is a movie of its own.
            found = [_movie(place, d, os.path.join(path, d["name"]), f"{key}/{d['name']}", category, videos,
                            collection=entry["name"], read_ids=read_ids)
                     for d in inner]
        else:
            found = [_movie(place, entry, path, key, category, videos, read_ids=read_ids)]
        items.extend(i for i in found if i)
    return items


def _count_videos(node: dict[str, Any], videos: tuple[str, ...]) -> int:
    """Count the video files anywhere inside a folder (the shows layout lists everything, so none are totals)."""
    return sum(_count_videos(e, videos) if is_folder(e) else int(is_video(e["name"], videos)) for e in entries(node))


def _show(place: Any, folder: dict[str, Any], path: str, category: str, videos: tuple[str, ...],
          read_ids: bool = True) -> dict[str, Any] | None:
    """Build the item of one show: every season (and Specials) is a release, other folders are extras.

    `fields.season_episodes` counts the episodes per season number ("0" is Specials); the server compares it with
    the last scan to tell a new season from new episodes, so renaming a season folder is no news.
    """
    title, ids = ids_of(folder["name"], read_ids)
    releases, seasons, episodes, first_year = [], 0, 0, None
    per_season: dict[str, int] = {}
    origin = place.origin or place.library
    for entry in entries(folder):
        where = os.path.join(path, entry["name"])
        if is_folder(entry):
            season = SEASON.match(entry["name"])
            if season or entry["name"].lower() == SPECIALS:
                count = _count_videos(entry, videos)
                label = f"{entry['name']} · {count} episode{'' if count == 1 else 's'}"
                release = _release(label, entry, where, origin, role="main")
                number = str(int(season.group(1))) if season else "0"
                per_season[number] = per_season.get(number, 0) + count
                if season:
                    seasons += 1
                    episodes += count
                    if int(season.group(1)) == 1 or first_year is None:
                        first_year = year_of(entry["name"]) or first_year
            else:
                release = _release(entry["name"], entry, where, origin, role="extra")
        elif is_video(entry["name"], videos):
            release = _release(entry["name"], entry, where, origin, role="main")
        else:
            continue  # posters, .nfo files and the like next to the seasons
        if release["file_count"]:
            releases.append(release)
    if not releases:
        return None
    return {"key": f"folder:{folder['name']}", "category": category, "title": title, "external_ids": ids,
            "releases": releases,
            "fields": {"year": year_of(title) or first_year, "seasons": seasons, "episodes": episodes,
                       "season_episodes": per_season}}


def _shows(place: Any, tree: dict[str, Any], category: str, videos: tuple[str, ...],
           read_ids: bool = True) -> list[dict[str, Any]]:
    """Read `<show>/Season NN/...` folders into one item per show."""
    found = [_show(place, e, os.path.join(place.path, e["name"]), category, videos, read_ids)
             for e in entries(tree) if is_folder(e)]
    return [i for i in found if i]


# --- The whole place ------------------------------------------------------------------------------------------------

def read_tree(place: Any, layout: Layout | None, tree: dict[str, Any],
              depth: int | None) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Turn a place's tree into (items, notes) with its layout; raise TreeError for a tree it cannot read.

    `place` is a places.Place (library, path, origin, bundle). Paths in the releases are the place's folder joined
    with the names, as the agent and the server see the same folders at the same paths.
    """
    if layout is None:
        raise TreeError(f"Unknown layout {place.layout!r}")
    if not deep_enough(layout, depth):
        raise TreeError(f"The layout {layout.name} needs folders listed {layout.depth or 'all the way'} "
                        f"down; this tree goes {depth} down")
    notes: list[dict[str, str]] = []
    try:
        if "folders" not in tree:
            raise TreeError("The tree's top is not a listed folder")
        if layout.kind == "movies":
            items = _movies(place, tree, layout.category, layout.videos, layout.ids, layout.loose)
        elif layout.kind == "shows":
            items = _shows(place, tree, layout.category, layout.videos, layout.ids)
        else:
            items = _games(place, layout, tree, notes)
    except (KeyError, TypeError, AttributeError) as e:
        raise TreeError(f"The tree is not in the agent's shape: {e!r}") from e
    return items, notes
