import re
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from helpers import Library, build_snapshot

from hoard import db, enrich, media_lookup, tmdb
from hoard.admin import create_source
from hoard.main import create_app

MOVIE = {"id": 65, "title": "8 Mile", "original_title": "8 Mile", "overview": "A rapper from Detroit.", "release_date": "2002-11-08",
         "genres": [{"id": 18, "name": "Drama"}, {"id": 10402, "name": "Music"}], "poster_path": "/7BmQj8qE1FLuLTf7Xjf9sdIHzoa.jpg",
         "production_companies": [{"id": 1, "name": "Imagine Entertainment"}, {"id": 2, "name": "Universal Pictures"}]}
SHOW = {"id": 1490, "name": "ALF", "overview": "An alien lives with a family.", "first_air_date": "1986-09-22",
        "genres": [{"id": 35, "name": "Comedy"}], "poster_path": None,
        "production_companies": [{"id": 3, "name": "Alien Productions"}], "networks": [{"id": 6, "name": "NBC"}]}


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, params, headers))
        return self.answers.pop(0)


def make_client(token, session):
    return tmdb.Tmdb(token, session)  # type: ignore[arg-type]  # a fake session, not requests.Session


def ask(client, conn, *args):
    return client.details(conn, *args) or {}


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


def test_cover_ids_and_work_fields():
    assert tmdb.cover_id("/7BmQj8qE1FLuLTf7Xjf9sdIHzoa.jpg") == "tmdb-7BmQj8qE1FLuLTf7Xjf9sdIHzoa"
    assert tmdb.cover_id("/../x.jpg") is None and tmdb.cover_id(None) is None
    fields = tmdb.work_fields("movies", MOVIE)
    assert fields == {"title": "8 Mile", "original_title": "8 Mile", "description": "A rapper from Detroit.", "genres": ["Drama", "Music"],
                      "developers": ["Imagine Entertainment", "Universal Pictures"], "publishers": [],
                      "release_year": 2002, "cover": "tmdb-7BmQj8qE1FLuLTf7Xjf9sdIHzoa",
                      "url": "https://www.themoviedb.org/movie/65", "tmdb_id": "65"}
    assert tmdb.work_fields("tv", SHOW)["url"] == "https://www.themoviedb.org/tv/1490"
    assert tmdb.work_fields("tv", SHOW)["cover"] is None


def test_details_by_tmdb_id_sends_the_token_and_caches(conn, monkeypatch):
    monkeypatch.setattr(tmdb, "MIN_INTERVAL", 0)
    session = FakeSession([FakeResponse(200, MOVIE)])
    client = make_client("secret-token", session)
    assert ask(client, conn, "movies", "tmdb", "65")["title"] == "8 Mile"
    url, _params, headers = session.calls[0]
    assert url == "https://api.themoviedb.org/3/movie/65" and headers["Authorization"] == "Bearer secret-token"
    # The second ask comes from the cache.
    assert ask(client, conn, "movies", "tmdb", "65")["title"] == "8 Mile" and len(session.calls) == 1


def test_a_tvdb_id_is_found_first_and_a_404_is_remembered(conn, monkeypatch):
    monkeypatch.setattr(tmdb, "MIN_INTERVAL", 0)
    monkeypatch.setattr(tmdb.time, "sleep", lambda s: None)
    session = FakeSession([FakeResponse(429, headers={"Retry-After": "1"}),
                           FakeResponse(200, {"movie_results": [], "tv_results": [{"id": 1490}]}),
                           FakeResponse(200, SHOW), FakeResponse(404)])
    client = make_client("t", session)
    assert ask(client, conn, "tv", "tvdb", "78020")["name"] == "ALF"
    assert session.calls[1][0].endswith("/find/78020") and session.calls[1][1] == {"external_source": "tvdb_id"}
    assert session.calls[2][0].endswith("/tv/1490")
    assert client.details(conn, "movies", "tmdb", "999") is None
    assert client.details(conn, "movies", "tmdb", "999") is None and len(session.calls) == 4


def test_a_refusal_never_shows_the_token(conn, monkeypatch):
    monkeypatch.setattr(tmdb, "MIN_INTERVAL", 0)
    client = make_client("secret-token", FakeSession([FakeResponse(401)]))
    with pytest.raises(tmdb.TmdbError) as e:
        client.details(conn, "movies", "tmdb", "65")
    assert "secret-token" not in str(e.value) and "401" in str(e.value)


class FakeDetails:
    def __init__(self):
        self.asked = []

    def details(self, conn, category, system, value):
        self.asked.append((category, system, value))
        # A show found by its tvdb id (78020) is stored under its TMDB id (1490), which a later ask uses.
        return {("movies", "65"): MOVIE, ("tv", "78020"): SHOW, ("tv", "1490"): SHOW}.get((category, value))

    def search(self, conn, category, query):
        self.asked.append((category, "search", query))
        return []


def make(root, rel):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def test_movies_and_shows_are_looked_up_by_their_ids_and_shown(tmp_path, monkeypatch):
    for name in ("IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET", "TMDB_TOKEN", "HOARD_NTFY_URL", "HOARD_NTFY_TOPIC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(enrich, "download_poster", lambda image_id: b"poster " + image_id.encode())
    make(tmp_path, "Movies/8 Mile (2002) {tmdb-65}/8 Mile.mkv")
    make(tmp_path, "Movies (Unsorted)/8 Mile (2002) {tmdb-65}/8 Mile.mkv")
    make(tmp_path, "Movies/Gone (2001) {tmdb-404}/Gone.mkv")
    make(tmp_path, "Movies/No Id (1999)/No Id.mkv")
    make(tmp_path, "TV/ALF {tvdb-78020}/Season 01 (1986)/e1.mkv")
    libs = [Library("Movies", str(tmp_path / "Movies"), layout="movies"),
            Library("Movies (Unsorted)", str(tmp_path / "Movies (Unsorted)"), layout="movies"),
            Library("TV", str(tmp_path / "TV"), layout="shows"),
            Library("Games", str(tmp_path / "Games"))]
    (tmp_path / "Games/Some Game/@P2P").mkdir(parents=True)
    make(tmp_path, "Games/Some Game/@P2P/setup.exe")
    path = str(tmp_path / "hoard.sqlite3")
    app = create_app(path)
    with TestClient(app) as web:
        conn = db.connect(path)
        with closing(conn):
            check_lookup(web, conn, app, libs)


def check_lookup(web, conn, app, libs):
    for lib in libs:
        sid, tok = create_source(conn, "folder", lib.library, root_path=lib.path)
        assert web.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {tok}"},
                       json=build_snapshot(lib)).status_code == 200
    client = FakeDetails()
    covers = app.state.covers
    assert media_lookup.lookup_pending(conn, client, covers) == 4  # the folder without an id is searched by name
    assert sorted(client.asked) == [("movies", "search", "No Id"), ("movies", "tmdb", "404"),
                                    ("movies", "tmdb", "65"), ("tv", "tvdb", "78020")]
    assert media_lookup.lookup_pending(conn, client, covers) == 0
    assert enrich.counts(conn, "movies") == {"matched": 1, "review": 0, "not_found": 2, "pending": 0}
    # Games are not touched by the TMDB lookup, and a movie found by its id never reaches the review page.
    assert enrich.counts(conn)["matched"] == 0
    assert "8 Mile" not in web.get("/review").text
    assert (covers / "tmdb-7BmQj8qE1FLuLTf7Xjf9sdIHzoa.jpg").read_bytes().startswith(b"poster")

    items = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM items ORDER BY id")}
    grid = web.get("/movies?view=grid").text
    assert grid.count('src="/covers/tmdb-7BmQj8qE1FLuLTf7Xjf9sdIHzoa.jpg"') == 1  # both copies are one movie
    assert '<option value="Drama"' in grid
    page = web.get(f"/movies/{items['8 Mile (2002)']}").text
    assert "A rapper from Detroit." in page and "Drama, Music" in page and "otherwise approved by TMDB" in page and "/static/tmdb.svg?v=" in page
    assert page.split('<p class="meta catalog">')[1].split("</p>")[0] == (
        "2002 · Drama, Music · Studio: Imagine Entertainment, Universal Pictures")
    assert page.split('<p class="meta catalog-notes">')[1].split("</p>")[0] == (
        '<a href="https://www.themoviedb.org/movie/65" target="_blank" rel="noopener noreferrer">TMDB</a>')
    # A title in other words than the folder's (TMDB's English one for a Swedish name) is shown.
    conn.execute("UPDATE works SET title = 'Eight Mile' WHERE group_key = 'tmdb:65'")
    conn.commit()
    assert "TMDB: “Eight Mile” · <a" in web.get(f"/movies/{items['8 Mile (2002)']}").text
    assert "TMDB: not found under this id · <a" in web.get(f"/movies/{items['Gone (2001)']}").text
    show = web.get(f"/tv-shows/{items['ALF']}").text
    assert "An alien lives with a family." in show and "Studio: Alien Productions · Network: NBC" in show
    # Works matched before companies were kept (NULL) are filled in from TMDB's answers once nothing else waits.
    conn.execute("UPDATE works SET developers = NULL, publishers = NULL")
    conn.commit()
    assert media_lookup.fill_companies(conn, client) == 2
    assert "Studio: Alien Productions · Network: NBC" in web.get(f"/tv-shows/{items['ALF']}").text
    assert media_lookup.fill_companies(conn, client) == 0
    assert web.get("/covers/tmdb-7BmQj8qE1FLuLTf7Xjf9sdIHzoa.jpg").content.startswith(b"poster")
    admin = web.get("/admin").text
    movies = admin[admin.index("<td>Movies</td>"):]
    # Movies: 1 matched, 0 unsure, 2 not found (one by its id, one by its name: that one links to the review).
    cells = re.findall(r"<td[^>]*>(.*?)</td>", movies[:movies.index("</tr>")])
    assert cells[:4] == ["Movies", "1", "0", '<a href="/review#movies">2</a>'] and "TMDB_TOKEN" in admin
