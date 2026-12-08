"""Movies and shows without an id: looked up on TMDB by name and year, unsure ones settled on the review page."""
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from helpers import Library, build_snapshot
from test_tmdb import FakeResponse, FakeSession, make_client

from hoard import db, enrich, media_lookup
from hoard.admin import create_source
from hoard.main import create_app
from hoard.media_lookup import decide, name_and_year


def cand(tmdb_id, name, year, original=None):
    return {"tmdb_id": tmdb_id, "name": name, "original": original, "year": year, "cover": None, "summary": ""}


ALIEN = cand(348, "Alien", 1979)
ALIEN_REMAKE = cand(999, "Alien", 2030)
ALIENS = cand(679, "Aliens", 1986)


def test_name_and_year_undo_the_folder_naming_rules():
    assert name_and_year("Alien- Covenant (2017)") == ("Alien: Covenant", 2017)
    assert name_and_year("Äkta människor") == ("Äkta människor", None)


def test_one_title_with_the_name_and_the_year_is_matched():
    found = decide("Alien (1979)", [ALIENS, ALIEN_REMAKE, ALIEN])
    assert found.status == "matched" and found.chosen == ALIEN
    assert [c["tmdb_id"] for c in found.candidates] == [348, 999, 679]  # the name and year first, then the name
    # The original title counts too: a Swedish folder name for a film TMDB lists in English.
    assert decide("Jägarna (1996)", [cand(1, "The Hunters", 1996, "Jägarna")]).status == "matched"
    # Without a year, the only title with the name.
    assert decide("Aliens", [ALIENS, ALIEN]).chosen == ALIENS


@pytest.mark.parametrize(("folder", "found", "reason"), [
    ("Alien", [ALIEN, ALIEN_REMAKE], "2 titles with this name: the folder has no year."),
    ("Alien (1980)", [ALIEN, ALIENS], "This name, but not from 1980."),
    ("Alien 3 (1992)", [ALIEN, ALIENS], "No title with exactly this name."),
])
def test_unsure_names_go_to_review_with_a_reason(folder, found, reason):
    decision = decide(folder, found)
    assert (decision.status, decision.reason) == ("review", reason)


def test_nothing_found_and_a_persons_own_search():
    assert decide("Nope (2001)", []).status == "not_found"
    decision = decide("Alien (1979)", [ALIEN], searched="Alien")
    assert decision.status == "review" and decision.candidates == [ALIEN]


def test_the_search_asks_tmdb_by_name_without_a_year(conn):
    session = FakeSession([FakeResponse(200, {"results": [
        {"id": 348, "title": "Alien", "original_title": "Alien", "release_date": "1979-05-25",
         "poster_path": "/vfrQk5IPloGg1v9Rzbh2Eg3VGyM.jpg", "overview": "In space."},
        {"id": 1, "name": "no id is skipped"} | {"id": "x"}]})])
    client = make_client("t", session)
    assert client.search(conn, "movies", "Alien") == [
        {"tmdb_id": 348, "name": "Alien", "original": "Alien", "year": 1979,
         "cover": "tmdb-vfrQk5IPloGg1v9Rzbh2Eg3VGyM", "summary": "In space."}]
    url, params, _headers = session.calls[0]
    assert url.endswith("/search/movie") and params == {"query": "Alien"}
    # Cached: a second search asks nothing.
    assert client.search(conn, "movies", "Alien")[0]["tmdb_id"] == 348 and len(session.calls) == 1


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


ALIEN_DETAILS = {"id": 348, "title": "Alien", "original_title": "Alien", "overview": "In space.",
                 "release_date": "1979-05-25", "genres": [{"id": 27, "name": "Horror"}], "poster_path": None}


class FakeTmdb:
    """Search answers by name; details for Alien and Aliens."""

    def __init__(self):
        self.asked = []

    def details(self, conn, category, system, value):
        self.asked.append(("details", system, value))
        return {"348": ALIEN_DETAILS, "679": {**ALIEN_DETAILS, "id": 679, "title": "Aliens",
                                              "original_title": "Aliens"}}.get(value)

    def search(self, conn, category, query):
        self.asked.append(("search", category, query))
        return {"Alien": [ALIEN], "Aliens": [ALIENS, ALIEN]}.get(query, [])


def make(root, rel):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET", "TMDB_TOKEN", "HOARD_NTFY_URL", "HOARD_NTFY_TOPIC"):
        monkeypatch.delenv(name, raising=False)
    make(tmp_path, "Movies/Alien (1979) {tmdb-348}/Alien.mkv")
    make(tmp_path, "Movies/Aliens (1986) {tmdb-999}/Aliens.mkv")  # an id TMDB does not know: not found
    make(tmp_path, "Unsorted/Alien (1979)/Alien.mkv")  # the same film without an id: joined once matched
    make(tmp_path, "Unsorted/Aliens (1990)/Aliens.mkv")  # a wrong year: to review
    make(tmp_path, "Unsorted/Nope (2001)/Nope.mkv")  # not found
    path = str(tmp_path / "hoard.sqlite3")
    app = create_app(path)
    with TestClient(app) as web, closing(db.connect(path)) as conn:
        for lib in (Library("Movies", str(tmp_path / "Movies"), layout="movies"),
                    Library("Unsorted", str(tmp_path / "Unsorted"), layout="movies")):
            sid, tok = create_source(conn, "folder", lib.library, root_path=lib.path)
            assert web.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {tok}"},
                           json=build_snapshot(lib)).status_code == 200
        fake = FakeTmdb()
        while media_lookup.lookup_pending(conn, fake, None):
            pass
        works = {r["folder_title"]: r for r in conn.execute("SELECT * FROM works")}
        yield web, conn, works, fake


def test_folders_without_an_id_are_searched_and_a_sure_one_joins_its_copy(site):
    web, conn, works, fake = site
    assert ("search", "movies", "Alien") in fake.asked and ("details", "tmdb", "348") in fake.asked
    assert works["Alien (1979)"]["group_key"] == "title:alien (1979)"
    assert [works[t]["status"] for t in ("Alien (1979)", "Aliens (1990)", "Nope (2001)")] == [
        "matched", "review", "not_found"]
    # The copy found by name and the one with {tmdb-348} are one movie.
    page = web.get("/movies?view=grid").text
    assert page.count('class="ptitle">Alien (1979)') == 1
    item = conn.execute("SELECT id FROM items WHERE key = 'folder:Alien (1979)' ORDER BY id DESC").fetchone()["id"]
    assert "matched by name" in web.get(f"/movies/{item}").text
    assert enrich.counts(conn, "movies")["review"] == 1


def test_the_review_page_lists_movies_found_by_name_and_a_pick_settles_them(site):
    web, conn, works, _fake = site
    page = web.get("/review").text
    assert '<h2 id="movies">Movies' in page and "Which movie is it?" in page
    assert "This name, but not from 1990." in page and 'name="tmdb_id" value="679"' in page
    assert "Not on TMDB" in page and "Nope (2001)" in page
    # A movie with an id TMDB knows is never asked about.
    assert page.count("Alien (1979)") == 0
    aliens = works["Aliens (1990)"]["id"]
    assert web.post(f"/review/{aliens}/pick", data={"tmdb_id": "1"}).status_code == 400
    r = web.post(f"/review/{aliens}/pick", data={"tmdb_id": "679", "back": "/review"}, follow_redirects=False)
    assert r.status_code == 303
    row = conn.execute("SELECT status, confirmed, title FROM works WHERE id = ?", (aliens,)).fetchone()
    # No TMDB_TOKEN here: the candidate's own fields fill the work.
    assert tuple(row) == ("matched", 1, "Aliens")
    nope = works["Nope (2001)"]["id"]
    web.post(f"/review/{nope}/none")
    assert conn.execute("SELECT confirmed FROM works WHERE id = ?", (nope,)).fetchone()[0] == 1
    assert "Nope (2001)" not in web.get("/review").text


def test_a_new_search_for_a_movie_goes_to_review(site):
    web, conn, works, fake = site
    nope = works["Nope (2001)"]["id"]
    web.post(f"/review/{nope}/search", data={"q": "Aliens"})
    media_lookup.lookup_pending(conn, fake, None)
    row = conn.execute("SELECT status, candidates FROM works WHERE id = ?", (nope,)).fetchone()
    assert row["status"] == "review" and '"tmdb_id": 679' in row["candidates"]


def test_an_id_tmdb_does_not_know_is_listed_and_can_be_searched_by_name(site):
    web, conn, works, fake = site
    lost = works["Aliens (1986)"]
    assert lost["group_key"] == "tmdb:999" and lost["status"] == "not_found"
    page = web.get("/review").text
    assert "TMDB id 999" in page and "https://www.themoviedb.org/movie/999" in page
    # Searching by name replaces the id lookup; the person then picks.
    web.post(f"/review/{lost['id']}/search", data={"q": "Aliens"})
    media_lookup.lookup_pending(conn, fake, None)
    row = conn.execute("SELECT status, candidates FROM works WHERE id = ?", (lost["id"],)).fetchone()
    assert row["status"] == "review" and '"tmdb_id": 679' in row["candidates"]
    assert web.post(f"/review/{lost['id']}/pick", data={"tmdb_id": "679"}, follow_redirects=False).status_code == 303
    assert conn.execute("SELECT status FROM works WHERE id = ?", (lost["id"],)).fetchone()[0] == "matched"


def test_a_number_in_the_search_is_tried_as_a_tmdb_id_and_listed_first(site):
    web, conn, works, fake = site
    nope = works["Nope (2001)"]["id"]
    web.post(f"/review/{nope}/search", data={"q": "679"})
    media_lookup.lookup_pending(conn, fake, None)
    row = conn.execute("SELECT status, candidates FROM works WHERE id = ?", (nope,)).fetchone()
    assert row["status"] == "review" and '"tmdb_id": 679' in row["candidates"]
    assert ("details", "tmdb", "679") in fake.asked
    # An id TMDB does not know leaves the name search alone: nothing found.
    web.post(f"/review/{nope}/search", data={"q": "5"})
    media_lookup.lookup_pending(conn, fake, None)
    assert conn.execute("SELECT status FROM works WHERE id = ?", (nope,)).fetchone()[0] == "not_found"
