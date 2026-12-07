import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from helpers import Library, build_snapshot

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def make(root, rel, data=b"x" * 10):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET", "HOARD_NTFY_URL", "HOARD_NTFY_TOPIC"):
        monkeypatch.delenv(name, raising=False)
    media = tmp_path / "media"
    make(media, "Movies/8 Mile (2002) {tmdb-65}/8 Mile (2002) [BluRay - 1080p - H264 - Eng].mkv", b"movie")
    make(media, "Movies (Unsorted)/8 Mile (2002) {tmdb-65}/8.Mile.2002.720p.mkv")
    make(media, "Movies (Unsorted)/Dune (1984) {tmdb-841}/Dune (1984) [WEB - 1080p - H264].mkv")
    make(media, "Movies (Unsorted)/Dune (1984) {tmdb-841}/Dune (1984) [WEB - 1080p - H264] {edition-Extended}.mkv")
    make(media, "Movies (Unsorted)/Dune (2021) {tmdb-438631}/Dune (2021) [WEB - 2160p - HEVC].mkv")
    make(media, "TV/ALF {tvdb-78020}/Season 01 (1986-1987)/ALF - s01e01.mkv")
    make(media, "TV/ALF {tvdb-78020}/Season 01 (1986-1987)/ALF - s01e01.srt")
    make(media, "TV/ALF {tvdb-78020}/Season 02 (1987-1988)/ALF - s02e01.mkv")
    make(media, "TV/ALF {tvdb-78020}/Subs/alf.zip")
    make(media, "Games/Some Game/@P2P/setup.exe")
    libs = [Library("Movies", str(media / "Movies"), layout="movies", origin="Sorted"),
            Library("Movies (Unsorted)", str(media / "Movies (Unsorted)"), layout="movies", origin="Unsorted"),
            Library("TV Shows", str(media / "TV"), layout="shows"),
            Library("Games", str(media / "Games"))]
    path = str(tmp_path / "hoard.sqlite3")
    app = create_app(path)
    with TestClient(app) as web:
        conn = db.connect(path)
        # One source per place, as the Admin page makes them.
        sources = [(lib, *create_source(conn, "folder", lib.library, root_path=lib.path)) for lib in libs]

        def scan():
            for lib, sid, tok in sources:
                r = web.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {tok}"},
                            json=build_snapshot(lib))
                assert r.status_code == 200, r.text

        scan()
        items = {}
        for r in conn.execute("SELECT id, title FROM items ORDER BY id"):
            items.setdefault(r["title"], r["id"])
        yield web, conn, items, scan, media
        conn.close()


def titles(page):
    return re.findall(r'<div class="ptitle">([^<]+)<', page)


def test_movies_with_the_same_id_are_one_and_the_same_name_with_another_id_is_not(site):
    web, _conn, *_ = site
    page = web.get("/movies?view=grid").text
    assert titles(page) == ["8 Mile (2002)", "Dune (1984)", "Dune (2021)"]
    assert "3 movies &middot;" in page and "1 with more than one copy" in page
    assert '<option value="year"' in page and "<label>Folder" in page
    # The release year comes from the folder name.
    assert titles(web.get("/movies?view=grid&sort=year").text) == ["Dune (2021)", "8 Mile (2002)", "Dune (1984)"]
    assert titles(web.get("/movies?view=grid&origin=Sorted").text) == ["8 Mile (2002)"]


def test_a_movie_page_lists_both_copies_and_links_to_tmdb(site):
    web, _conn, items, *_ = site
    page = web.get(f"/movies/{items['8 Mile (2002)']}").text
    assert "&larr; Movies</a>" in page and "2 folders" in page
    assert 'href="https://www.themoviedb.org/movie/65"' in page
    assert "<h2>Movie</h2>" in page and "BluRay 1080p H264" in page and "720p" in page
    # A movie is not a game, and the other way round.
    assert web.get(f"/games/{items['8 Mile (2002)']}").status_code == 404
    assert web.get(f"/movies/{items['Some Game']}").status_code == 404


def test_a_show_page_has_seasons_and_extras(site):
    web, _conn, items, *_ = site
    assert titles(web.get("/tv-shows?view=grid").text) == ["ALF"]
    page = web.get(f"/tv-shows/{items['ALF']}").text
    assert "2 seasons, 2 episodes" in page and 'href="https://thetvdb.com/dereferrer/series/78020"' in page
    assert "<h2>Seasons</h2>" in page and "<h2>Extras</h2>" in page
    assert "Season 01 (1986-1987) · 1 episode" in page


def test_cards_count_releases_versions_or_seasons_and_episodes(site):
    web, *_ = site
    # ALF: two seasons of one episode each; the subtitle next to an episode and the Subs folder are no episodes.
    shows = web.get("/tv-shows?view=grid").text
    assert "<span>2 seasons, 2 episodes</span>" in shows
    listing = web.get("/tv-shows?view=list").text
    assert '<span class="num c-dl">2</span>' in listing and ">Episodes" in listing
    # 8 Mile is in two movie libraries: two versions; Dune (1984) in one, with a plain and an Extended edition.
    # One edition is not worth a word (Dune 2021).
    movies = web.get("/movies?view=grid").text
    assert "<span>2 versions</span>" in movies and "<span>1 version, 2 editions</span>" in movies
    assert "<span>1 version</span>" in movies
    assert ">Versions" in web.get("/movies?view=list").text
    # A game counts its releases: Some Game has one, its @P2P folder.
    assert "<span>1 release</span>" in web.get("/games?view=grid").text


def test_a_section_zip_works_for_movies(site):
    web, _conn, items, *_ = site
    r = web.get(f"/zip/{items['8 Mile (2002)']}/main")
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert len([n for n in names if n.endswith(".mkv")]) == 2
    assert web.get(f"/zip/{items['8 Mile (2002)']}/patch").status_code == 404


def test_the_start_page_and_the_category_menu_show_the_categories_with_something_in_them(site):
    web, *_ = site
    home = web.get("/").text
    # One fact per line on a card: the count, then the titles with more than one copy.
    assert '"tile-count">3 movies</span>' in home and '"tile-count">1 with more than one copy</span>' in home
    assert "1 show</span>" in home
    # The top bar has no menu of categories: Start, and on a category's pages the category with a drop-down.
    crumbs = home.split('<nav class="crumbs"')[1].split("</nav>")[0]
    assert ">Start<" in crumbs and "catmenu" not in crumbs
    assert ">Movies<" not in home.split("<nav>")[1].split("</nav>")[0]
    crumbs = web.get("/movies").text.split('<nav class="crumbs"')[1].split("</nav>")[0]
    assert "<summary" in crumbs and ">Movies</summary>" in crumbs
    menu = crumbs.split('class="menu"')[1]
    assert menu.index(">Games<") < menu.index(">Movies<") < menu.index(">TV Shows<")
    assert 'href="/movies" class="active"' in menu


def test_game_pages_credit_igdb_and_movie_pages_tmdb(site):
    web, _conn, items, *_ = site
    # The list ends with the credit (it has no footer), the item page has it in its footer.
    lists = web.get("/games").text.split('class="list-credit"')[1]
    item = web.get(f"/games/{items['Some Game']}").text.split("<footer>")[1]
    for credit in (lists, item):
        assert 'class="catalog-credit igdb"' in credit and 'aria-label="IGDB"' in credit
        assert 'href="https://www.igdb.com/"' in credit and 'class="tmdb"' not in credit
    for page in (web.get("/movies").text.split('class="list-credit"')[1],
                 web.get(f"/movies/{items['Dune (2021)']}").text.split("<footer>")[1]):
        assert 'class="tmdb"' in page and "igdb" not in page
    # The start page's cards show no catalog data: no credit.
    assert "<footer>" not in web.get("/").text


def test_the_start_page_searches_every_category(site):
    web, _conn, items, *_ = site
    page = web.get("/?q=dune").text
    assert "tile-name" not in page
    hits = page.split('id="found"')[1]
    assert "<h2><a href=\"/movies?q=dune\">Movies</a></h2>" in hits and "2 movies" in hits
    assert ">Games</a></h2>" not in hits
    # The hit links carry the search, so the movie page's Previous / Next walk the hits.
    assert f'href="/movies/{items["Dune (1984)"]}?q=dune"' in hits
    # TMDB's posters are on the page: its attribution is inside the hits, which typing swaps in without the footer.
    assert 'class="hits-credits"' in hits and 'class="tmdb"' in hits and "data-clear-start" in page
    # Games come from IGDB: its credit, and TMDB's only where movies or shows are among the hits.
    games = web.get("/?q=some game").text.split('id="found"')[1]
    assert 'class="catalog-credit igdb"' in games and 'class="tmdb"' not in games
    both = web.get("/?q=e").text.split('id="found"')[1]
    assert both.index("catalog-credit igdb") < both.index('class="tmdb"')
    both = web.get("/?q=e").text.split('id="found"')[1]
    assert both.index(">Games</a>") < both.index(">Movies</a>") and ">TV Shows</a>" not in both
    assert ">TV Shows</a></h2>" in web.get("/?q=alf").text
    assert "Nothing found for &ldquo;zzz&rdquo;" in web.get("/?q=zzz").text


def test_a_new_movie_and_a_new_episode_are_events(site):
    web, _conn, _items, scan, media = site
    make(media, "Movies/Alien (1979) {tmdb-348}/Alien (1979) [BluRay - 1080p - H264].mkv")
    make(media, "TV/ALF {tvdb-78020}/Season 02 (1987-1988)/ALF - s02e02.mkv")
    scan()
    page = web.get("/updates").text
    assert "New movie" in page and "Alien (1979)" in page
    assert "New episodes" in page and "Season 2 · 2 episodes, 1 new" in page
    assert "New version" not in page
    events = web.get("/updates").text
    assert re.search(r'href="/movies/\d+"', events)


def test_a_new_season_is_news_and_a_renamed_season_folder_is_not(site):
    web, *_, scan, media = site
    make(media, "TV/ALF {tvdb-78020}/Season 03 (1988-1989)/ALF - s03e01.mkv")
    make(media, "TV/ALF {tvdb-78020}/Season 03 (1988-1989)/ALF - s03e02.mkv")
    (media / "TV/ALF {tvdb-78020}/Season 02 (1987-1988)").rename(media / "TV/ALF {tvdb-78020}/Season 02 (1987)")
    scan()
    page = web.get("/updates").text
    assert "New season" in page and "Season 3 · 2 episodes" in page
    assert "Season 2" not in page and "New episodes" not in page and "New version" not in page


def test_specials_and_a_season_that_had_no_videos_yet(site):
    web, *_, scan, media = site
    make(media, "TV/ALF {tvdb-78020}/Specials/ALF - s00e01.mkv")
    make(media, "TV/ALF {tvdb-78020}/Season 01 (1986-1987)/ALF - s01e02.mkv")
    scan()
    page = web.get("/updates").text
    assert "Specials · 1 episode" in page and "Season 1 · 2 episodes, 1 new" in page


def test_the_first_scan_with_episode_counts_is_only_their_baseline(site):
    web, conn, items, scan, media = site
    conn.execute("UPDATE items SET fields = '{}' WHERE id = ?", (items["ALF"],))
    conn.commit()
    make(media, "TV/ALF {tvdb-78020}/Season 02 (1987-1988)/ALF - s02e02.mkv")
    scan()
    assert "ALF" not in web.get("/updates").text
    make(media, "TV/ALF {tvdb-78020}/Season 02 (1987-1988)/ALF - s02e03.mkv")
    scan()
    assert "Season 2 · 3 episodes, 1 new" in web.get("/updates").text
