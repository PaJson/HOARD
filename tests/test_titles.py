"""Where titles come from: the folder's name or a catalog's, per library (hoard/libraries.py)."""
import pytest
from fastapi.testclient import TestClient

from hoard import db, layouts, libraries
from hoard.admin import create_source
from hoard.folder_check import catalog_name_findings, folder_name
from hoard.libraries import Copy, Library, choose, is_latin
from hoard.main import create_app
from hoard.rules_web import folder_report

WITCHER = ("The Witcher 3: Wild Hunt", None)
HUNTERS = ("The Hunters", "Jägarna")
PARASITE = ("Parasite", "기생충")


def test_the_folder_name_is_the_default():
    copies = [Copy("Games", "Witcher 3- Wild Hunt")]
    assert choose(copies, {"igdb": WITCHER}, {}).text == "Witcher 3- Wild Hunt"


def test_a_library_that_names_a_catalog_shows_its_title_once_matched():
    libs = {"Games": Library("Games", ["igdb", "folder"])}
    found = choose([Copy("Games", "Witcher 3- Wild Hunt")], {"igdb": WITCHER}, libs)
    assert (found.text, found.also, found.catalog) == ("The Witcher 3: Wild Hunt", None, "igdb")
    # Not matched (or not in that catalog): the next choice, here the folder's name.
    assert choose([Copy("Games", "Witcher 3- Wild Hunt")], {}, libs).text == "Witcher 3- Wild Hunt"


def test_merged_copies_take_a_catalog_any_library_names_and_a_tab_follows_its_own_list():
    libs = {"Games (Scene)": Library("Games (Scene)", ["igdb", "folder"])}
    copies = [Copy("Games", "Witcher 3"), Copy("Games (Scene)", "The.Witcher.3")]
    # "Games" keeps the folder name (the default), but where the copies meet the catalog wins.
    assert choose(copies, {"igdb": WITCHER}, libs).text == "The Witcher 3: Wild Hunt"
    # In its own tab each library decides, with its own folder's name.
    assert choose(copies, {"igdb": WITCHER}, libs, view="Games").text == "Witcher 3"
    assert choose(copies, {"igdb": WITCHER}, libs, view="Games (Scene)").text == "The Witcher 3: Wild Hunt"
    # Nothing matched: the oldest copy's folder name.
    assert choose(copies, {}, libs).text == "Witcher 3"


def test_the_oldest_copys_library_decides_between_catalogs():
    libs = {"A": Library("A", ["igdb", "folder"]), "B": Library("B", ["steam", "folder"])}
    libs["B"].titles = ["folder"]  # an unknown catalog is never offered; B names none
    works = {"igdb": ("IGDB name", None)}
    assert choose([Copy("B", "b"), Copy("A", "a")], works, libs).text == "IGDB name"


def test_a_movie_shows_its_original_title_when_written_in_latin_letters_by_default():
    libs = {"Movies": Library("Movies", ["tmdb", "folder"])}
    found = choose([Copy("Movies", "Jägarna (1996)")], {"tmdb": HUNTERS}, libs)
    assert (found.text, found.also) == ("Jägarna", None)
    assert choose([Copy("Movies", "Parasite (2019)")], {"tmdb": PARASITE}, libs).text == "Parasite"
    libs["Movies"].show_other = True
    assert (choose([Copy("Movies", "J")], {"tmdb": HUNTERS}, libs).also) == "The Hunters"
    assert (choose([Copy("Movies", "P")], {"tmdb": PARASITE}, libs).also) == "기생충"
    # The same title in other words is not repeated.
    found = choose([Copy("Movies", "Alien")], {"tmdb": ("Alien", "ALIEN")}, libs)
    assert (found.text, found.also) == ("ALIEN", None)


@pytest.mark.parametrize(("original", "hunters", "parasite"), [
    ("always", "Jägarna", "기생충"), ("latin", "Jägarna", "Parasite"), ("never", "The Hunters", "Parasite")])
def test_the_original_title_setting(original, hunters, parasite):
    libs = {"M": Library("M", ["tmdb"], original=original)}
    assert choose([Copy("M", "x")], {"tmdb": HUNTERS}, libs).text == hunters
    assert choose([Copy("M", "x")], {"tmdb": PARASITE}, libs).text == parasite


def test_latin_letters_include_accents_and_nordic_letters():
    assert is_latin("Astérix & Obélix contre César") and is_latin("Sønnike, Ærø, Straße 2")
    assert not is_latin("Мавка: Лісова пісня") and not is_latin("ドライブ・マイ・カー")


def test_save_keeps_the_list_up_to_the_folder_name(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    try:
        libraries.save(conn, Library("Games", ["igdb", "igdb", "folder", "tmdb", "bogus"]))
        assert libraries.load(conn)["Games"].titles == ["igdb", "folder"]
        libraries.save(conn, Library("Games", ["igdb"]))
        assert libraries.load(conn)["Games"].titles == ["igdb", "folder"]
        assert libraries.get(libraries.load(conn), "Other").titles == ["folder"]
    finally:
        conn.close()


def test_folder_name_follows_the_naming_rules():
    assert folder_name("Halo: Reach") == "Halo- Reach"
    assert folder_name('Who? "Me"/You*') == "Who_ _Me__You_"
    assert folder_name("Mr. Smith.") == "Mr. Smith"


def test_catalog_names_differing_between_libraries_are_found():
    found = catalog_name_findings([
        ("The Witcher 3: Wild Hunt", [("Games", "Witcher 3"), ("Games (Scene)", "The Witcher 3- Wild Hunt")]),
        # Only case: the spelling check's business. One library: not across libraries.
        ("Alien", [("Movies", "ALIEN"), ("Movies (Unsorted)", "Alien")]),
        ("Halo", [("Games", "Halo"), ("Games", "Halo CE")]),
    ])
    assert [f.path for f in found] == ["The Witcher 3- Wild Hunt / Witcher 3"]
    assert "'The Witcher 3- Wild Hunt'" in found[0].message and "Games (Scene)" in found[0].message


@pytest.fixture
def site(tmp_path):
    """Two game libraries with one IGDB-matched game, a movies library with one TMDB-matched movie and one without."""
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)

    def put(label, items, layout="group-folders"):
        sid, token = create_source(conn, "folder", label)
        with conn:
            conn.execute("UPDATE sources SET layout = ? WHERE id = ?", (layout, sid))
        r = client.put(f"/api/v1/sources/{sid}/snapshot", json={"generated_at": "2026-12-01T00:00:00Z", "items": items},
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200, r.text
        return sid

    def item(key, category, title, created, ids=None):
        return {"key": key, "category": category, "title": title, "external_ids": ids or {},
                "releases": [{"label": title, "delivery": "files", "role": "main", "origin": "X",
                              "created_at": created}]}

    put("Games", [item("w", "games", "Witcher 3", "2020-01-01T00:00:00Z")])
    put("Games (Scene)", [item("s", "games", "The Witcher 3- Wild Hunt", "2021-01-01T00:00:00Z")])
    put("Movies", [item("m", "movies", "Jägarna (1996)", "2021-01-01T00:00:00Z", {"tmdb": "11"}),
                   item("d", "movies", "HOUNDS (1996)", "2021-01-01T00:00:00Z", {"tmdb": "12"}),
                   item("x", "movies", "Wrong Name (1999)", "2021-01-01T00:00:00Z", {"tmdb": "13"}),
                   item("n", "movies", "No Id Movie", "2021-01-01T00:00:00Z")], layout="movies")
    with conn:
        for key in ("witcher 3", "the witcher 3- wild hunt"):
            cur = conn.execute("INSERT INTO works (category, group_key, folder_title, status, title) VALUES"
                               " ('games', ?, ?, 'matched', 'The Witcher 3: Wild Hunt')", (key, key))
            conn.execute("INSERT INTO external_ids VALUES (?, 'igdb', '1942')", (cur.lastrowid,))
        conn.execute("INSERT INTO works (category, group_key, folder_title, status, title, original_title) VALUES"
                     " ('movies', 'tmdb:11', 'Jägarna (1996)', 'matched', 'The Hunters', 'Jägarna')")
        conn.execute("INSERT INTO works (category, group_key, folder_title, status, title, original_title) VALUES"
                     " ('movies', 'tmdb:12', 'x', 'matched', 'Hounds', 'Jägarna Två')")
        conn.execute("INSERT INTO works (category, group_key, folder_title, status, title, original_title) VALUES"
                     " ('movies', 'tmdb:13', 'x', 'matched', 'Right Name', 'Right Name')")
    ids = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM items")}
    yield client, conn, ids
    conn.close()


def titles(page):
    return [t.split("<")[0] for t in page.split('class="ptitle">')[1:]]


def test_the_list_and_the_game_page_follow_the_library_settings(site):
    client, conn, ids = site
    # Defaults: the oldest copy's folder name, everywhere.
    assert titles(client.get("/games").text) == ["Witcher 3"]
    libraries.save(conn, Library("Games (Scene)", ["igdb"]))
    assert titles(client.get("/games").text) == ["The Witcher 3: Wild Hunt"]
    assert titles(client.get("/games", params={"library": "Games"}).text) == ["Witcher 3"]
    page = client.get(f"/games/{ids['w']}").text
    assert "<h1>The Witcher 3: Wild Hunt</h1>" in page and "Folder: “Witcher 3”" in page
    assert "<h1>Witcher 3</h1>" in client.get(f"/games/{ids['w']}", params={"library": "Games"}).text


def test_search_finds_a_title_by_the_catalogs_name_too(site):
    client, _conn, _ids = site
    assert titles(client.get("/games", params={"q": "wild hunt:"}).text) == []
    assert titles(client.get("/games", params={"q": "Witcher 3: Wild"}).text) == ["Witcher 3"]
    assert titles(client.get("/movies", params={"q": "hunters"}).text) == ["Jägarna (1996)"]


def test_a_movie_library_can_show_both_titles(site):
    client, conn, _ids = site
    libraries.save(conn, Library("Movies", ["tmdb"], show_other=True))
    page = client.get("/movies").text
    assert 'Jägarna <span class="also">(The Hunters)</span>' in page
    assert "No Id Movie" in titles(page)


def test_the_admin_page_saves_a_librarys_titles(site):
    client, conn, _ids = site
    form = client.get("/admin", params={"library": "Movies"}).text
    assert '<option value="tmdb"' in form and "Show the other title too" in form
    r = client.post("/admin/libraries/settings", data={"old": "Movies", "new": "Movies", "title1": "tmdb",
                                                       "title2": "folder", "title3": "", "show_other": "on",
                                                       "original": "never"},
                    follow_redirects=False)
    assert r.headers["location"] == "/admin?done=library#libraries"
    saved = libraries.load(conn)["Movies"]
    assert (saved.titles, saved.show_other, saved.original) == (["tmdb", "folder"], True, "never")
    assert "titles: TMDB, then Folder name" in client.get("/admin").text
    # A rename takes the settings along.
    client.post("/admin/libraries/settings", data={"old": "Movies", "new": "Films", "title1": "tmdb"})
    assert "Films" in libraries.load(conn) and "Movies" not in libraries.load(conn)


def test_the_folder_check_lists_movies_without_ids_and_names_that_differ(site):
    client, conn, _ids = site
    report = folder_report(conn, client.app.state.rules)  # pyright: ignore[reportAttributeAccessIssue]
    movies = next(p for p in report["places"] if p["name"] == "Movies")
    # The folder named after either catalog title is fine (case and the year do not count); a different one is a hint.
    assert [f.path for g in movies["groups"] for f in g["findings"]] == ["n", "x"]
    hint = next(f for g in movies["groups"] for f in g["findings"] if f.path == "x")
    assert hint.hint and "Right Name" in hint.message and "start with 'Right Name'" in hint.message
    across = {f.rule: f for g in report["across"] for f in g["findings"]}
    assert across["catalog-name"].path == "The Witcher 3- Wild Hunt / Witcher 3"
    assert "Folder check" in client.get("/admin/folders").text


def test_the_folder_check_hints_at_game_folders_that_differ_from_igdb(site):
    client, conn, _ids = site
    with conn:
        # The Folder check judges the releases a rule decided (a folder agent's), not the fixture's own.
        conn.execute("UPDATE releases SET decided_by = 'rule'")
    report = folder_report(conn, client.app.state.rules)  # pyright: ignore[reportAttributeAccessIssue]
    hints = {p["name"]: [f for g in p["groups"] for f in g["findings"] if f.rule == "catalog-differs"]
             for p in report["places"]}
    # "The Witcher 3- Wild Hunt" is IGDB's title written as a folder name; "Witcher 3" is not.
    assert hints.get("Games (Scene)", []) == []
    assert [f.path for f in hints["Games"]] == ["w"] and "The Witcher 3: Wild Hunt" in hints["Games"][0].message
    # An edition word is no difference: editions live inside the plain game's folder.
    with conn:
        conn.execute("UPDATE items SET title = 'The Witcher 3 - Wild Hunt Complete Edition' WHERE key = 's'")
    report = folder_report(conn, client.app.state.rules)  # pyright: ignore[reportAttributeAccessIssue]
    assert not any(f.rule == "catalog-differs" for p in report["places"] if p["name"] == "Games (Scene)"
                   for g in p["groups"] for f in g["findings"])


def test_the_review_page_folds_per_category(site):
    client, _conn, _ids = site
    page = client.get("/review").text
    assert '<details class="fold"><summary><h2 id="games">Games' in page
    assert 'id="games-unsure">Which game is it?' in page and 'id="games-missing">Not found' in page


def test_a_media_layout_can_stop_reading_ids_in_folder_names():
    assert layouts.ids_of("Alien (1979) {tmdb-348}") == ("Alien (1979)", {"tmdb": "348"})
    assert layouts.ids_of("Alien (1979) {tmdb-348}", read=False) == ("Alien (1979) {tmdb-348}", {})
    on, off = layouts.media_patterns("shows", True), layouts.media_patterns("shows", False)
    assert on[0][0] == "{show} {catalog-ID}/Season NN" and off[0][0] == "{show}/Season NN"


def test_the_layouts_form_has_the_ids_checkbox_and_saves_it(site):
    client, conn, _ids = site
    form = client.get("/admin/layouts", params={"edit": "movies"}).text
    assert 'name="ids" checked' in form and "Read ids in folder names" in form
    # An unticked box is absent from the post; the form's other media field (videos) says it was shown.
    client.post("/admin/layouts/apply", data={"old": "movies", "name": "movies", "videos": ".mkv"})
    saved = layouts.get(conn, "movies")
    assert saved is not None and not saved.ids and saved.patterns[0][0] == "{title} ({year})"
    assert 'name="ids" checked' not in client.get("/admin/layouts", params={"edit": "movies"}).text
    client.post("/admin/layouts/apply", data={"old": "movies", "name": "movies", "videos": ".mkv", "ids": "on"})
    again = layouts.get(conn, "movies")
    assert again is not None and again.ids


def test_a_media_layout_can_be_copied_and_keeps_its_kind(site):
    client, conn, _ids = site
    page = client.get("/admin/layouts", params={"copy": "movies"}).text
    assert 'name="kind" value="movies"' in page and 'name="old"' not in page and "Read ids in folder names" in page
    assert 'name="loose"' in page
    client.post("/admin/layouts/apply", data={"kind": "movies", "name": "Movies (loose)", "videos": ".mkv",
                                              "loose": "on"})
    copy = layouts.get(conn, "Movies (loose)")
    assert copy is not None and copy.kind == "movies" and copy.loose and not copy.ids
    original = layouts.get(conn, "movies")
    assert original is not None and not original.loose
    # TV shows layouts have no loose option.
    assert 'name="loose"' not in client.get("/admin/layouts", params={"edit": "shows"}).text
