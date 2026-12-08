from helpers import Library, scan_library

from hoard import layouts as media


def make(root, rel, size=10):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def by_title(items):
    return {i["title"]: i for i in items}


def test_names_ids_years_and_quality():
    assert media.ids_of("8 Mile (2002) {tmdb-65}") == ("8 Mile (2002)", {"tmdb": "65"})
    assert media.ids_of("Fanny och Alexander (1982) {imdb-tt0083922}")[1] == {"imdb": "tt0083922"}
    assert media.ids_of("Modstrilogin (2001)") == ("Modstrilogin (2001)", {})
    assert media.year_of("Season 03 (1988-1989)") == 1988 and media.year_of("ALF") is None
    assert media.quality("Avatar (2009) [BluRay - 1080p - H264 - Eng (AC3 5.1) - Ch] {edition-Extended}.mkv") \
        == "BluRay 1080p H264 · Extended"
    assert media.quality("Det.sociala.arvet.1993.576p.DVD.AC3-Zio.mkv") == "576p"
    assert media.quality("movie.mkv") == ""


def test_a_movie_folder_is_one_item_with_its_id_and_one_release(tmp_path):
    make(tmp_path, "Avatar (2009) {tmdb-19995}/Avatar (2009) [BluRay - 1080p - H264 - Eng] {edition-Extended}.mkv", 100)
    make(tmp_path, "Avatar (2009) {tmdb-19995}/Avatar (2009) [BluRay - 1080p - H264 - Eng].mkv", 90)
    make(tmp_path, "Avatar (2009) {tmdb-19995}/Avatar (2009) [BluRay - 1080p - H264 - Eng].eng.srt", 1)
    make(tmp_path, "Avatar (2009) {tmdb-19995}/Trailers/trailer.mkv", 5)
    (tmp_path / "Empty (2000) {tmdb-1}").mkdir()
    lib = Library("Movies (Unsorted)", str(tmp_path), layout="movies", origin="Unsorted")

    items = by_title(scan_library(lib))

    assert list(items) == ["Avatar (2009)"]
    movie = items["Avatar (2009)"]
    assert movie["category"] == "movies"
    assert movie["key"] == "folder:Avatar (2009) {tmdb-19995}"
    # Two videos: an Extended and a plain one (the trailer is in a folder of its own, not counted).
    assert movie["external_ids"] == {"tmdb": "19995"} and movie["fields"] == {"year": 2009,
                                                                             "editions": ["", "Extended"]}
    (v,) = movie["releases"]
    assert v["role"] == "main" and v["file_count"] == 4 and v["size_bytes"] == 196
    assert v["label"] == "BluRay 1080p H264 · Extended / BluRay 1080p H264"  # in file name order
    assert v["origin"] == "Unsorted"


def test_a_collection_folder_holds_movies_of_its_own(tmp_path):
    make(tmp_path, "Modstrilogin (2001)/Cover.png")
    make(tmp_path, "Modstrilogin (2001)/Det sociala arvet (1993) {tmdb-56504}/Det.sociala.arvet.1993.576p.DVD.mkv")
    make(tmp_path, "Modstrilogin (2001)/Dom kallar oss mods (1968) {tmdb-56500}/Dom.kallar.oss.mods.mkv")
    make(tmp_path, "Paradise.Lost.2005.480p.DVD.AC3-Zio/Paradise.Lost.mkv")  # no ids anywhere: one movie
    items = by_title(scan_library(Library("Movies", str(tmp_path), layout="movies")))
    assert sorted(items) == ["Det sociala arvet (1993)", "Dom kallar oss mods (1968)",
                             "Paradise.Lost.2005.480p.DVD.AC3-Zio"]
    arvet = items["Det sociala arvet (1993)"]
    assert arvet["fields"] == {"year": 1993, "editions": [""], "collection": "Modstrilogin (2001)"}
    assert arvet["key"] == "folder:Modstrilogin (2001)/Det sociala arvet (1993) {tmdb-56504}"
    assert arvet["releases"][0]["label"] == "576p"
    assert items["Paradise.Lost.2005.480p.DVD.AC3-Zio"]["external_ids"] == {}


def test_a_show_has_a_release_per_season_and_extras(tmp_path):
    show = "ALF {tvdb-78020}"
    make(tmp_path, f"{show}/Season 01 (1986-1987)/ALF - s01e01 - A.L.F. [WEB - 1080p].mkv")
    make(tmp_path, f"{show}/Season 01 (1986-1987)/ALF - s01e02 - Strangers [WEB - 1080p].mkv")
    make(tmp_path, f"{show}/Season 01 (1986-1987)/ALF - s01e02 - Strangers [WEB - 1080p].eng.srt")
    make(tmp_path, f"{show}/Season 02 (1987-1988)/ALF - s02e01.mkv")
    make(tmp_path, f"{show}/Specials/ALF - s00e01.mp4")
    make(tmp_path, f"{show}/Subs/subs.zip")
    make(tmp_path, f"{show}/poster.jpg")
    lib = Library("TV Shows", str(tmp_path), layout="shows")

    (item,) = scan_library(lib)

    assert (item["category"], item["title"], item["external_ids"]) == ("tv", "ALF", {"tvdb": "78020"})
    assert item["fields"] == {"year": 1986, "seasons": 2, "episodes": 3,
                              "season_episodes": {"1": 2, "2": 1, "0": 1}}
    got = {v["label"]: (v["role"], v["file_count"]) for v in item["releases"]}
    assert got == {"Season 01 (1986-1987) · 2 episodes": ("main", 3), "Season 02 (1987-1988) · 1 episode": ("main", 1),
                   "Specials · 1 episode": ("main", 1), "Subs": ("extra", 1)}


def test_video_file_types_are_read_from_a_list_and_checked():
    assert media.video_types("mkv, .MP4  avi;.mkv") == ((".mkv", ".mp4", ".avi"), [])
    assert media.video_types("")[1] == ["Give at least one video file type, such as .mkv."]
    assert "not .m-kv" in media.video_types("m-kv")[1][0]
    assert media.video_types(" ".join(f"t{n}" for n in range(41)))[1] == ["At most 40 video file types."]


def test_only_the_layouts_video_types_count_as_videos(tmp_path):
    from dataclasses import replace

    from helpers import LAYOUTS

    make(tmp_path, "Movies/Old (1990) {tmdb-1}/Old (1990) [DVD - 576p].divx")
    make(tmp_path, "Movies/Old (1990) {tmdb-1}/Old (1990) [DVD - 576p] {edition-Uncut}.mkv")
    make(tmp_path, "Shows/ALF {tvdb-1}/Season 01/ALF - s01e01.divx")
    make(tmp_path, "Shows/ALF {tvdb-1}/Season 01/ALF - s01e02.mkv")
    make(tmp_path, "Shows/ALF {tvdb-1}/ALF - pilot.divx")
    movies = Library("Movies", str(tmp_path / "Movies"), layout="movies")
    shows = Library("TV Shows", str(tmp_path / "Shows"), layout="shows")

    (movie,) = scan_library(movies)
    (show,) = scan_library(shows)
    assert movie["fields"]["editions"] == ["Uncut"] and movie["releases"][0]["label"] == "DVD 576p · Uncut"
    assert show["fields"]["episodes"] == 1 and len(show["releases"]) == 1  # the loose .divx is no release

    (movie,) = scan_library(movies, layout=replace(LAYOUTS["movies"], videos=(".mkv", ".divx")))
    (show,) = scan_library(shows, layout=replace(LAYOUTS["shows"], videos=(".mkv", ".divx")))
    assert movie["fields"]["editions"] == ["", "Uncut"] and movie["releases"][0]["label"] == "DVD 576p · Uncut / DVD 576p"
    assert show["fields"]["episodes"] == 2 and "ALF - pilot.divx" in {r["label"] for r in show["releases"]}


def test_the_category_and_depth_come_from_the_layout():
    from helpers import LAYOUTS

    assert {name: (lay.category, lay.depth) for name, lay in LAYOUTS.items()} == {
        "group-folders": ("games", 3), "release-folders": ("games", 3), "movies": ("movies", 3), "shows": ("tv", None)}
    from hoard import layouts

    assert layouts.Layout("flat", "games", (("{game}/{release}", "expected", ""),)).depth == 2


def test_game_patterns_are_read_and_a_file_pattern_takes_loose_files(tmp_path, monkeypatch):
    import pytest

    from hoard import layouts

    assert layouts.parse_pattern("{game}/@{group}/{release}") == layouts.Pattern("@", "release",
                                                                                 "{game}/@{group}/{release}")
    assert layouts.parse_pattern("{game}/{folder}", "misplaced") == layouts.Pattern(None, "folder", "{game}/{folder}",
                                                                                    "misplaced")
    for bad in ("{game}", "{title}/{release}", "{game}/{group}/{release}", "{game}/@{group}/{x}", "{game}/a/b/c"):
        with pytest.raises(ValueError):
            layouts.parse_pattern(bad)
    for f in ("Game/setup.exe", "Game/@GOG/setup.exe", "Game/Game.v1-GRP/a.rar", "Game/Homepage.url"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    lib = Library("Games", str(tmp_path))
    notes = []
    (game,) = scan_library(lib, notes)
    assert sorted(r["label"] for r in game["releases"]) == ["Game.v1-GRP", "setup.exe"]
    assert notes == [{"path": "Game/setup.exe", "kind": "loose-file"}]
    # With a pattern for files straight in a game folder, the file is a release and no longer a stray.
    files = layouts.Layout("files", "games", (("{game}/@{group}/{release}", "expected", ""),
                                              ("{game}/{folder}", "misplaced", ""), ("{game}/{file}", "expected", "")))
    notes = []
    (game,) = scan_library(lib, notes, layout=files)
    assert sorted(r["label"] for r in game["releases"]) == ["Game.v1-GRP", "setup.exe", "setup.exe"]
    assert notes == []


def test_anything_else_and_ignored_patterns(tmp_path):
    from hoard import layouts

    for f in ("Game/@GOG/a.exe", "Game/Extras/b.txt", "Game/Junk/c.txt", "Game/readme.txt"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    lib = Library("Games", str(tmp_path))
    at = ("{game}/@{group}/{release}", "expected", "")

    def labels(layout: layouts.Layout) -> tuple[list[str], list[dict[str, str]]]:
        notes: list[dict[str, str]] = []
        (game,) = scan_library(lib, notes, layout=layout)
        return sorted(r["label"] for r in game["releases"]), notes

    # No pattern takes the folders: by default they are read (and the Folder check reports them), a file is a stray.
    assert labels(layouts.Layout("x", "games", (at,))) == (
        ["Extras", "Junk", "a.exe"], [{"path": "Game/readme.txt", "kind": "loose-file"}])
    # "Anything else: ignore" skips folders and files without a word.
    assert labels(layouts.Layout("x", "games", (at,), rest="ignore")) == (["a.exe"], [])
    # A pattern set to ignore skips what it takes; the file no pattern takes is still a stray.
    assert labels(layouts.Layout("x", "games", (at, ("{game}/{folder}", "ignore", "")))) == (
        ["a.exe"], [{"path": "Game/readme.txt", "kind": "loose-file"}])


def test_a_birth_time_with_wrong_ext4_epoch_bits_is_moved_back():
    from datetime import UTC, datetime

    from hoard.layouts import repair_time

    now = datetime(2026, 12, 7, tzinfo=UTC)
    # Seen on the test server: 2160 and 2432 are 2023-12-23 plus one and three steps of 2**32 seconds.
    assert repair_time("2160-01-30T00:19:17Z", now) == "2023-12-23T17:51:01Z"
    assert repair_time("2432-04-13T13:15:46Z", now) == "2023-12-23T17:50:58Z"
    # A time that is not in the future, or not a time, is left alone.
    assert repair_time("2023-12-23T17:51:04Z", now) == "2023-12-23T17:51:04Z"
    assert repair_time(None, now) is None and repair_time("soon", now) == "soon"


def test_the_tv_shows_pages_live_at_tv_shows(tmp_path):
    from fastapi.testclient import TestClient

    from hoard.main import create_app

    client = TestClient(create_app(str(tmp_path / "t.sqlite3")))
    assert client.get("/tv-shows").status_code == 200
    assert client.get("/tv").status_code == 404


def test_loose_videos_are_read_only_when_the_layout_asks_for_them(tmp_path):
    from dataclasses import replace

    from helpers import LAYOUTS

    make(tmp_path, "Movie A (1996).mkv", 100)
    make(tmp_path, "Movie A (1996).srt", 1)
    make(tmp_path, "Movie A (1996).eng.srt", 1)
    make(tmp_path, "Movie AB (1997).srt", 1)
    make(tmp_path, "Movie B (2000) {tmdb-5}.mp4", 50)
    make(tmp_path, "notes.txt", 1)
    lib = Library("Movies", str(tmp_path), layout="movies")

    assert scan_library(lib) == []
    items = by_title(scan_library(lib, layout=replace(LAYOUTS["movies"], loose=True)))

    assert sorted(items) == ["Movie A (1996)", "Movie B (2000)"]
    a = items["Movie A (1996)"]
    assert a["key"] == "file:Movie A (1996).mkv" and a["fields"]["year"] == 1996
    release = a["releases"][0]
    assert release["location"]["is_dir"] is False and release["size_bytes"] == 100
    assert sorted(p.rsplit("Movie A (1996)", 1)[1] for p in release["location"]["also"]) == [".eng.srt", ".srt"]
    assert items["Movie B (2000)"]["external_ids"] == {"tmdb": "5"}
