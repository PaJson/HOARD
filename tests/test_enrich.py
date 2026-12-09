import json
import re
import time

import pytest
import requests
from fastapi.testclient import TestClient

from hoard import db, enrich, igdb
from hoard.admin import create_source
from hoard.igdb import Igdb, IgdbError, candidate
from hoard.main import create_app
from hoard.matching import EDITION, EXACT, decide, has_note, normalize, score, search_term

# --- Search terms and matching ---------------------------------------------------------------------------------

@pytest.mark.parametrize("folder, term", [
    ("Halo- Reach", "Halo: Reach"),
    ("Breath of Death VII- The Beginning- Reanimated", "Breath of Death VII: The Beginning: Reanimated"),
    ("Tracks - The Train Set Game", "Tracks - The Train Set Game"),
    ("Final Fantasy IV (3D Remake)", "Final Fantasy IV"),
    ("Pirates! [MicroProse, Tommo]", "Pirates!"),
    ("SHENZHEN I_O", "SHENZHEN I O"),
    ('Say "Hi"', "Say Hi"),
    ("(2D pixel remaster)", "(2D pixel remaster)"),
])
def test_search_term_undoes_the_folder_naming_rules(folder, term):
    assert search_term(folder) == term


def test_normalize_ignores_case_accents_and_punctuation():
    assert normalize("Baldur's Gate II: Enhanced Edition") == "baldurs gate ii enhanced edition"
    assert normalize("Pokémon & Friends") == normalize("POKEMON and friends")
    assert normalize("Samorost 3 Cosmic Edition", drop_editions=True) == "samorost 3"
    assert has_note("Faxanadu (Remake)") and not has_note("Faxanadu")


def cand(igdb_id, name, alt=(), main=True, year=2000, cover=None):
    return {"igdb_id": igdb_id, "name": name, "alt_names": list(alt), "main_game": main, "year": year,
            "cover": cover, "summary": f"About {name}", "genres": ["RPG"], "url": f"https://igdb/{igdb_id}"}


def test_score_levels():
    assert score("Halo- Reach", ["Halo: Reach"]) == EXACT
    assert score("Baldur's Gate- Enhanced Edition", ["Baldur's Gate"]) == EDITION
    assert score("Dead Cells", ["Dead Space"]) < EDITION


def test_a_single_exact_match_is_accepted():
    d = decide("Halo- Reach", [cand(2, "Halo 3"), cand(1, "Halo: Reach")])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 1
    assert d.candidates[0]["igdb_id"] == 1 and d.candidates[0]["score"] == EXACT


def test_an_alternative_name_counts_as_exact():
    d = decide("Biohazard 4", [cand(1, "Resident Evil 4", alt=["Biohazard 4"])])
    assert d.status == "matched"


def test_the_exact_edition_wins_over_the_plain_game():
    d = decide("Baldur's Gate- Enhanced Edition",
               [cand(1, "Baldur's Gate"), cand(2, "Baldur's Gate: Enhanced Edition")])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 2


def test_without_the_edition_words_one_match_is_accepted():
    d = decide("Samorost 3 Cosmic Edition", [cand(1, "Samorost 3"), cand(2, "Samorost 2")])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 1


def test_an_edition_is_not_accepted_for_a_plain_folder_name():
    # The folder may be the original game: a person decides.
    assert decide("Warcraft I", [cand(1, "Warcraft I: Remastered")]).status == "review"
    assert decide("Port Royale 3 Gold", [cand(1, "Port Royale 3: Gold Edition")]).status == "matched"


def test_a_console_only_namesake_is_not_accepted():
    gbc = {**cand(1, "Heroes of Might and Magic", year=2000), "computer": False}
    assert decide("Heroes of Might and Magic", [gbc]).status == "review"
    pc = {**cand(2, "Heroes of Might and Magic", year=1995), "computer": True}
    d = decide("Heroes of Might and Magic", [gbc, pc])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 2


def test_a_shared_front_of_names_needs_a_person():
    # Only the action game has the short form as another name, but the adventure's name starts with it too.
    action = {**cand(1, "Indiana Jones and the Last Crusade: The Action Game",
                     alt=["Indiana Jones and the Last Crusade"]), "computer": True}
    adventure = {**cand(2, "Indiana Jones and the Last Crusade: The Graphic Adventure"), "computer": True}
    assert decide("Indiana Jones and the Last Crusade", [action, adventure]).status == "review"
    # A console-only sibling does not count, and neither does a sibling when the name itself is the folder name.
    assert decide("Indiana Jones and the Last Crusade", [action, {**adventure, "computer": False}]).status == "matched"
    control = cand(3, "Control"), cand(4, "Control: Ultimate Edition", main=False)
    assert decide("CONTROL", list(control)).status == "matched"


def test_a_browser_game_counts_as_a_computer_game():
    assert candidate({"id": 1, "name": "Super Mario Bros. Crossover", "platforms": [82]})["computer"] is True
    assert candidate({"id": 2, "name": "Tennis World Tour", "platforms": [48, 130]})["computer"] is False


@pytest.mark.parametrize(("folder", "cands", "why"), [
    ("Doom (3D Remake)", [cand(1, "Doom")], "The folder name has a note, (3D Remake),"),
    ("Dead Cells", [cand(1, "Dead Space")], "No game on IGDB has exactly this name."),
    ("Warcraft I", [cand(1, "Warcraft I: Remastered")], "Only an edition has this name"),
    ("Heroes of Might and Magic", [{**cand(1, "Heroes of Might and Magic"), "computer": False}],
     "Only console versions have this name."),
    ("Prey", [cand(1, "Prey", year=2006), cand(2, "Prey", year=2017)], "2 games have this name."),
    ("Unknown", [], "IGDB has nothing under this name."),
])
def test_every_review_says_why(folder, cands, why):
    d = decide(folder, cands)
    assert d.status != "matched" and d.reason.startswith(why)
    assert decide("Prey", [cand(1, "Prey")]).reason == ""


def test_two_games_with_the_same_name_need_a_person():
    assert decide("Prey", [cand(1, "Prey", year=2006), cand(2, "Prey", year=2017)]).status == "review"


def test_one_main_game_among_same_names_is_accepted():
    d = decide("Prey", [cand(1, "Prey", year=2006), cand(2, "Prey", main=False)])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 1


def test_a_note_in_brackets_is_never_accepted_alone():
    assert decide("Final Fantasy IV (3D Remake)", [cand(1, "Final Fantasy IV")]).status == "review"


def test_a_type_named_in_the_note_is_listed_first():
    remake = {**cand(2, "Final Fantasy IV", year=2007), "type": "Remake"}
    d = decide("Final Fantasy IV (3D Remake)", [cand(1, "Final Fantasy IV", year=1991), remake])
    assert [c["igdb_id"] for c in d.candidates] == [2, 1]


def test_near_matches_and_nothing():
    assert decide("Dead Cells", [cand(1, "Dead Space")]).status == "review"
    assert decide("Dead Cells", []).status == "not_found"


def test_candidate_from_an_igdb_record():
    c = candidate({"id": 7, "name": "Halo: Reach", "first_release_date": 1284422400,
                   "alternative_names": [{"id": 1, "name": "Halo Reach"}], "genres": [{"id": 5, "name": "Shooter"}],
                   "cover": {"id": 3, "image_id": "co1abc"}, "game_type": {"id": 0, "type": "Main Game"},
                   "url": "https://www.igdb.com/games/halo-reach", "summary": "Noble Team."})
    assert c == {"igdb_id": 7, "name": "Halo: Reach", "alt_names": ["Halo Reach"], "year": 2010,
                 "summary": "Noble Team.", "genres": ["Shooter"], "cover": "co1abc",
                 "url": "https://www.igdb.com/games/halo-reach", "type": "Main Game", "main_game": True,
                 "computer": None, "browser_only": False, "developers": [], "publishers": []}
    assert candidate({"id": 10, "platforms": [6, 48]})["computer"] is True
    assert candidate({"id": 11, "platforms": [22]})["computer"] is False
    assert candidate({"id": 8, "game_type": {"type": "Main Game"}, "version_parent": 7})["main_game"] is False
    assert candidate({"id": 9})["year"] is None


def test_developers_and_publishers_from_the_involved_companies():
    game = {"id": 7, "involved_companies": [
        {"company": {"name": "Bungie"}, "developer": True, "publisher": False},
        {"company": {"name": "Microsoft"}, "developer": False, "publisher": True},
        {"company": {"name": "Bungie"}, "developer": True, "publisher": True},
        {"company": {}, "developer": True, "publisher": True}]}
    c = candidate(game)
    assert (c["developers"], c["publishers"]) == (["Bungie"], ["Microsoft", "Bungie"])
    assert candidate({"id": 8})["developers"] == []


# --- The IGDB client (with a fake HTTP session) --------------------------------------------------------------------

class Answer:
    def __init__(self, status, data=None):
        self.status_code, self._data, self.content = status, data, b"jpg"

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    get = post


def token(seconds=3600):
    return Answer(200, {"access_token": "tok", "expires_in": seconds, "token_type": "bearer"})


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def client(session, clock=None):
    clock = clock or Clock()
    return Igdb("cid", "very-secret", session=session, clock=clock, sleep=clock.sleep)  # type: ignore[arg-type]


def test_sign_in_sends_the_secret_in_the_body_and_queries_with_the_token():
    s = FakeSession(token(), Answer(200, [{"id": 1}]))
    assert client(s).query("games", "fields name;") == [{"id": 1}]
    (url1, kw1), (url2, kw2) = s.calls
    assert url1 == igdb.TOKEN_URL and "secret" not in url1 and kw1["data"]["client_secret"] == "very-secret"
    assert url2 == "https://api.igdb.com/v4/games" and kw2["data"] == b"fields name;"
    assert kw2["headers"]["Client-ID"] == "cid" and kw2["headers"]["Authorization"] == "Bearer tok"


def test_a_refused_token_is_renewed_once_and_rate_limits_wait():
    clock = Clock()
    s = FakeSession(token(), Answer(401), token(), Answer(429), Answer(200, []))
    assert client(s, clock).query("games", "x") == []
    assert sum(1 for url, _ in s.calls if url == igdb.TOKEN_URL) == 2
    assert max(clock.slept) >= 1.0  # waited after the 429


def test_requests_are_spaced_out():
    clock = Clock()
    c = client(FakeSession(token(), Answer(200, []), Answer(200, [])), clock)
    c.query("games", "a")
    c.query("games", "b")
    assert clock.slept and abs(clock.slept[-1] - igdb.MIN_INTERVAL) < 1e-9


def test_errors_never_carry_the_secret():
    with pytest.raises(IgdbError) as e:
        client(FakeSession(requests.ConnectionError("https://id.twitch.tv/?client_secret=very-secret"))).query("g", "")
    assert "very-secret" not in str(e.value)
    with pytest.raises(IgdbError, match="HTTP 400"):
        client(FakeSession(Answer(400))).query("g", "")
    with pytest.raises(IgdbError, match="HTTP 500"):
        client(FakeSession(token(), Answer(500))).query("games", "")


def test_search_answers_are_cached(tmp_path):
    path = str(tmp_path / "c.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    try:
        s = FakeSession(token(), Answer(200, [{"id": 1, "name": "Halo: Reach"}]))
        c = client(s)
        first = c.search(conn, "Halo: Reach")
        assert c.search(conn, "Halo: Reach") == first and first[0]["name"] == "Halo: Reach"
        assert len(s.calls) == 2  # sign-in and one search; the second came from the cache
        assert 'search "Halo: Reach";' in s.calls[1][1]["data"].decode()
    finally:
        conn.close()


def test_image_ids_are_checked_before_downloading():
    with pytest.raises(IgdbError):
        igdb.download_image("../etc/passwd")
    s = FakeSession(Answer(200))
    assert igdb.download_image("co1abc", s) == b"jpg"  # type: ignore[arg-type]
    assert s.calls[0][0] == igdb.IMAGE_URL.format("co1abc")


# --- The lookup and the pages ------------------------------------------------------------------------------------

class FakeCatalog:
    def __init__(self, answers):
        # A copy, so a test that adds answers does not change them for the next test.
        self.answers, self.terms = dict(answers), []

    def search(self, conn, term):
        self.terms.append(term)
        return self.answers.get(term, [])

    def named(self, conn, term):
        self.terms.append(f"named {term}")
        return [c for c in self.answers.get(f"named {term}", [])]

    def companies(self, ids):
        self.asked = [*getattr(self, "asked", []), list(ids)]
        return {i: (["Bungie"], ["Microsoft", "Bungie"]) if i == 1 else ([], []) for i in ids}


CATALOG = {
    "Halo: Reach": [cand(1, "Halo: Reach", year=2010, cover="co1")],
    "Prey": [cand(2, "Prey", year=2006, cover="co2"), cand(3, "Prey", year=2017, cover="co3")],
    "Prey 2006": [cand(2, "Prey", year=2006, cover="co2")],
}


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, "download_image", lambda image_id: f"image {image_id}".encode())
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    web = TestClient(app)
    conn = db.connect(path)
    sid, tok = create_source(conn, "folder", "Local")

    def put(*titles):
        items = [{"key": t, "category": "games", "subcategory": "P2P", "title": t,
                  "releases": [{"label": "P2P", "delivery": "files"}]} for t in titles]
        r = web.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {tok}"},
                    json={"generated_at": "2026-12-01T00:00:00Z", "items": items})
        assert r.status_code == 200

    put("Halo- Reach", "HALO- REACH ", "Prey", "Unknown Thing")
    catalog = FakeCatalog(CATALOG)
    covers = app.state.covers
    assert enrich.enrich_pending(conn, catalog, covers) == 3
    ids = {r["folder_title"]: r["id"] for r in conn.execute("SELECT id, folder_title FROM works")}
    items = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM items")}
    yield web, conn, catalog, ids, items, put, covers
    conn.close()


def work(conn, work_id):
    return conn.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()


def test_one_work_per_title_group_and_the_results(site):
    _web, conn, catalog, ids, _items, _put, covers = site
    assert set(ids) == {"Halo- Reach", "Prey", "Unknown Thing"}  # the two Halo folders are one game
    # Without an exact hit the exact name is asked for too.
    assert catalog.terms == ["Halo: Reach", "Prey", "Unknown Thing", "named Unknown Thing"]
    halo = work(conn, ids["Halo- Reach"])
    assert (halo["status"], halo["title"], halo["release_year"], halo["cover"]) == ("matched", "Halo: Reach", 2010, "co1")
    assert json.loads(halo["genres"]) == ["RPG"]
    assert conn.execute("SELECT value FROM external_ids WHERE work_id = ? AND system = 'igdb'",
                        (halo["id"],)).fetchone()[0] == "1"
    assert (covers / "co1.jpg").read_bytes() == b"image co1"
    assert work(conn, ids["Prey"])["status"] == "review"
    assert work(conn, ids["Unknown Thing"])["status"] == "not_found"
    assert enrich.counts(conn) == {"matched": 1, "review": 1, "not_found": 1, "pending": 0}
    assert enrich.enrich_pending(conn, catalog, covers) == 0


def test_a_rescan_keeps_the_works_and_a_new_title_gets_one(site):
    _web, conn, catalog, ids, _items, put, covers = site
    put("Halo- Reach", "Prey", "Unknown Thing", "New Game")
    assert work(conn, ids["Halo- Reach"])["status"] == "matched"
    assert enrich.enrich_pending(conn, catalog, covers) == 1
    assert catalog.terms[-2:] == ["New Game", "named New Game"]


def test_the_game_page_and_the_list_show_the_catalog_data(site):
    web, _conn, _catalog, ids, items, _put, _covers = site
    page = web.get(f"/games/{items['Halo- Reach']}").text
    assert '<img src="/covers/co1.jpg"' in page and "About Halo: Reach" in page
    facts = page.split('<p class="meta catalog">')[1].split("</p>")[0]
    notes = page.split('<p class="meta catalog-notes">')[1].split("</p>")[0]
    # Row 1 holds the facts; row 2 the catalog's title (not repeated here: "Halo- Reach" is IGDB's "Halo: Reach"
    # in folder spelling), the link and the way to change it.
    assert facts.startswith("2010 · ") and "IGDB" not in facts
    assert "IGDB: " not in notes and '>IGDB</a>' in notes
    assert notes.endswith(f' · matched by name · <a href="/review/{ids["Halo- Reach"]}">Change</a>')
    assert "not sure which game" in web.get(f"/games/{items['Prey']}").text
    listing = web.get("/games?view=grid").text
    assert listing.count('src="/covers/co1.jpg"') == 1  # one entry for both Halo folders


def test_sort_by_release_year_and_filter_by_genre(site):
    web, conn, _catalog, ids, *_ = site
    web.post(f"/review/{ids['Prey']}/pick", data={"igdb_id": "3"})  # Prey (2017)
    conn.execute("UPDATE works SET genres = '[\"Shooter\"]' WHERE id = ?", (ids["Prey"],))
    conn.commit()
    titles = re.findall(r'<div class="ptitle">([^<]+)<', web.get("/games?view=grid&sort=year").text)
    assert titles == ["Prey", "Halo- Reach", "Unknown Thing"]  # newest first, unknown year last
    titles = re.findall(r'<div class="ptitle">([^<]+)<', web.get("/games?view=grid&sort=year&dir=asc").text)
    assert titles == ["Halo- Reach", "Prey", "Unknown Thing"]
    page = web.get("/games?view=grid&genre=Shooter").text
    assert re.findall(r'<div class="ptitle">([^<]+)<', page) == ["Prey"]
    assert '<option value="RPG" >RPG</option>' in page and '<option value="Shooter" selected>' in page


def test_an_agents_own_description_wins(site):
    _web, conn, *_ = site
    web = site[0]
    conn.execute("UPDATE items SET description = 'Own words' WHERE title = 'Prey'")
    conn.execute("UPDATE works SET description = 'Catalog words' WHERE folder_title = 'Prey'")
    conn.commit()
    assert "Own words" in web.get(f"/games/{site[4]['Prey']}").text


def test_the_review_page_lists_what_needs_a_person(site):
    web, *_ = site
    page = web.get("/review").text
    assert "Prey" in page and "Unknown Thing" in page and "Halo" not in page.split("<h2")[1]
    assert page.count('name="igdb_id"') == 2
    assert '<span class="count">2</span>' in page
    assert '<p class="rv-why">2 games have this name.</p>' in page


def test_picking_a_candidate_confirms_it(site):
    web, conn, catalog, ids, _items, _put, covers = site
    r = web.post(f"/review/{ids['Prey']}/pick", data={"igdb_id": "3", "back": "/review"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/review"
    prey = work(conn, ids["Prey"])
    assert (prey["status"], prey["confirmed"], prey["release_year"]) == ("matched", 1, 2017)
    assert (covers / "co3.jpg").exists()
    # A confirmed work is never looked up again, even after a new search wish would be needed.
    assert enrich.enrich_pending(conn, catalog, covers) == 0
    assert web.post(f"/review/{ids['Prey']}/pick", data={"igdb_id": "99"}).status_code == 400
    assert web.post("/review/999/pick", data={"igdb_id": "3"}).status_code == 404


def test_not_on_igdb_stops_asking(site):
    web, conn, _catalog, ids, *_ = site
    web.post(f"/review/{ids['Unknown Thing']}/none", data={"back": "//evil.example"}, follow_redirects=False)
    w = work(conn, ids["Unknown Thing"])
    assert (w["status"], w["confirmed"]) == ("not_found", 1)
    assert "Unknown Thing" not in web.get("/review").text


def test_a_redirect_only_goes_to_this_site(site):
    web, _conn, _catalog, ids, *_ = site
    r = web.post(f"/review/{ids['Unknown Thing']}/none", data={"back": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/review"


def test_searching_again_ends_in_review(site):
    web, conn, catalog, ids, _items, _put, covers = site
    r = web.post(f"/review/{ids['Prey']}/search", data={"q": "Prey 2006", "back": f"/review/{ids['Prey']}"},
                 follow_redirects=False)
    assert r.headers["location"] == f"/review/{ids['Prey']}"
    assert work(conn, ids["Prey"])["status"] == "pending"
    assert 'http-equiv="refresh"' not in web.get(f"/review/{ids['Prey']}").text  # no IGDB set up in tests
    enrich.enrich_pending(conn, catalog, covers)
    prey = work(conn, ids["Prey"])
    # One exact hit, but a person's own search is never accepted for them.
    assert (prey["status"], prey["search_title"]) == ("review", "Prey 2006")
    assert catalog.terms[-1] == "Prey 2006"
    assert "Searched under another name" in web.get(f"/review/{ids['Prey']}").text


def test_the_single_review_page_marks_the_current_match(site):
    web, _conn, _catalog, ids, items, *_ = site
    page = web.get(f"/review/{ids['Halo- Reach']}").text
    assert 'class="cand on"' in page and "matched by name" in page
    assert f'href="/games/{items["Halo- Reach"]}"' in page
    assert web.get("/review/999").status_code == 404


def test_covers_are_served_only_when_a_work_names_them(site):
    web, _conn, _catalog, _ids, _items, _put, covers = site
    assert web.get("/covers/co1.jpg").content == b"image co1"
    assert not (covers / "co2.jpg").exists()
    r = web.get("/covers/co2.jpg")  # a candidate of Prey: fetched on first view
    assert r.status_code == 200 and r.content == b"image co2"
    assert web.get("/covers/co9.jpg").status_code == 404
    assert web.get("/covers/..%2Fsecret.jpg").status_code == 404


def test_a_match_keeps_the_companies_and_the_page_shows_them(site):
    web, conn, catalog, ids, items, _put, covers = site
    # The fixture's candidates carry no companies (as stored before they were read): NULL, to be asked for.
    assert work(conn, ids["Halo- Reach"])["developers"] is None
    catalog.answers["Halo: Reach"] = [cand(1, "Halo: Reach", year=2010, cover="co1") | {
        "developers": ["Bungie"], "publishers": ["Microsoft", "Bungie"]}]
    conn.execute("UPDATE works SET status = 'pending' WHERE id = ?", (ids["Halo- Reach"],))
    conn.commit()
    assert enrich.enrich_pending(conn, catalog, covers) == 1
    halo = work(conn, ids["Halo- Reach"])
    assert json.loads(halo["developers"]) == ["Bungie"] and json.loads(halo["publishers"]) == ["Microsoft", "Bungie"]
    page = web.get(f"/games/{items['Halo- Reach']}").text
    # The publisher is named only when it is someone other than the developer.
    assert "Developer: Bungie" in page and "Publisher: Microsoft" in page and "Publisher: Microsoft, Bungie" not in page


def test_companies_of_games_matched_earlier_are_filled_in_when_nothing_else_waits(site):
    _web, conn, catalog, ids, _items, _put, covers = site
    # Halo and Prey are matched without companies (NULL); Prey is not matched alone, so only Halo has an igdb id.
    assert enrich.fill_companies(conn, catalog) == 1
    assert catalog.asked == [[1]]
    halo = work(conn, ids["Halo- Reach"])
    assert json.loads(halo["developers"]) == ["Bungie"] and json.loads(halo["publishers"]) == ["Microsoft", "Bungie"]
    assert enrich.fill_companies(conn, catalog) == 0  # nothing left: not asked again
    assert len(catalog.asked) == 1
    # The worker does it too once no work waits.
    conn.execute("UPDATE works SET developers = NULL WHERE id = ?", (ids["Halo- Reach"],))
    conn.commit()
    worker = enrich.Worker(":memory:", covers, catalog)
    assert worker.round(conn) == 1 and len(catalog.asked) == 2


def test_the_game_page_poster_has_the_same_role_labels_as_the_list(site):
    web, conn, _catalog, _ids, items, _put, _covers = site
    assert 'class="tags"' not in web.get(f"/games/{items['Prey']}").text
    conn.execute("UPDATE releases SET role = 'extra' WHERE item_id = ?", (items["Prey"],))
    conn.commit()
    page = web.get(f"/games/{items['Prey']}").text
    assert '<span class="tags"><span class="tag">EXTRA</span></span>' in page


def test_company_names_are_shortened():
    from hoard.web import company_names

    assert company_names(["A", "B", "C"]) == "A, B, C"
    assert company_names(["A", "B", "C", "D", "E"]) == "A, B, C and 2 more"


def test_without_credentials_no_worker_starts(tmp_path, monkeypatch):
    monkeypatch.delenv("IGDB_CLIENT_ID", raising=False)
    with TestClient(create_app(str(tmp_path / "w.sqlite3"))) as web:
        assert web.app.state.worker is None  # type: ignore[attr-defined]
        assert "IGDB is not set up" in web.get("/review").text


def test_the_worker_looks_up_in_the_background(tmp_path, monkeypatch):
    path = str(tmp_path / "w.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    try:
        sid, _tok = create_source(conn, "folder", "Local")
        conn.execute("INSERT INTO items (source_id, key, category, title, last_seen, first_seen)"
                     " VALUES (?, 'k', 'games', 'Halo- Reach', 'x', 'x')", (sid,))
        conn.commit()
        monkeypatch.setattr(enrich, "download_image", lambda image_id: b"x")
        worker = enrich.Worker(path, tmp_path / "covers", FakeCatalog(CATALOG))
        worker.start()
        for _ in range(200):
            if enrich.counts(conn)["matched"]:
                break
            worker.poke()
            time.sleep(0.02)
        worker.stop()
        assert enrich.counts(conn)["matched"] == 1
    finally:
        conn.close()


def test_titles_matched_to_the_same_igdb_game_are_one_game(site):
    web, conn, catalog, _ids, _items, put, covers = site
    catalog.answers["Halo Reach GOTY"] = [cand(1, "Halo: Reach", year=2010, cover="co1")]
    put("Halo- Reach", "Prey", "Unknown Thing", "Halo Reach GOTY")
    enrich.enrich_pending(conn, catalog, covers)
    items = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM items")}
    listing = web.get("/games?view=grid").text
    assert re.findall(r'<div class="ptitle">([^<]+)<', listing) == ["Halo- Reach", "Prey", "Unknown Thing"]
    assert "3 games &middot;" in listing and "1 with more than one copy" in listing  # the two Halo spellings
    page = web.get(f"/games/{items['Halo Reach GOTY']}").text
    assert "2 folders" in page
    assert '"tile-count">3 games</span>' in (home := web.get("/").text)
    assert '"tile-count">1 with more than one copy</span>' in home
    # Picking another game for one of them splits it off again.
    conn.execute("UPDATE works SET candidates = ? WHERE folder_title = 'Halo Reach GOTY'",
                 (json.dumps([cand(1, "Halo: Reach"), cand(9, "Halo Reach GOTY Edition")]),))
    conn.commit()
    work_id = conn.execute("SELECT id FROM works WHERE folder_title = 'Halo Reach GOTY'").fetchone()[0]
    web.post(f"/review/{work_id}/pick", data={"igdb_id": "9"})
    assert "4 games" in web.get("/games?view=grid").text


def test_a_joined_game_can_be_split_and_joined_again(site):
    web, conn, catalog, ids, items, put, covers = site
    catalog.answers["Halo Reach GOTY"] = [cand(1, "Halo: Reach", year=2010, cover="co1")]
    put("Halo- Reach", "Prey", "Unknown Thing", "Halo Reach GOTY")
    enrich.enrich_pending(conn, catalog, covers)
    items = {r["title"]: r["id"] for r in conn.execute("SELECT id, title FROM items")}
    goty = conn.execute("SELECT id FROM works WHERE folder_title = 'Halo Reach GOTY'").fetchone()[0]
    page = web.get(f"/games/{items['Halo- Reach']}").text
    # Both folder names are listed, each with its own way to change it or split it off.
    assert "Joined folders" in page and page.count(">Split off</button>") == 2
    assert f'href="/review/{goty}"' in page and f'action="/review/{ids["Halo- Reach"]}/split"' in page
    assert "Joined folders" not in web.get(f"/games/{items['Prey']}").text

    back = f"/games/{items['Halo Reach GOTY']}"
    r = web.post(f"/review/{goty}/split", data={"alone": "1", "back": back}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == back
    assert "4 games" in web.get("/games?view=grid").text
    alone = web.get(back).text
    # It keeps the match and its cover, and offers the way back; the other page is whole without it.
    assert "2 folders" not in alone and ">Join again</button>" in alone and '<img src="/covers/co1.jpg"' in alone
    assert "Joined folders" not in web.get(f"/games/{items['Halo- Reach']}").text
    # A rescan keeps the split.
    put("Halo- Reach", "Prey", "Unknown Thing", "Halo Reach GOTY")
    assert "4 games" in web.get("/games?view=grid").text

    web.post(f"/review/{goty}/split", data={"alone": "0", "back": back})
    assert "3 games &middot;" in web.get("/games?view=grid").text
    # A new decision ends a split too.
    web.post(f"/review/{goty}/split", data={"alone": "1"})
    web.post(f"/review/{goty}/pick", data={"igdb_id": "1"})
    assert work(conn, goty)["alone"] == 0
    assert web.post("/review/999/split", data={"alone": "1"}).status_code == 404


def test_a_split_game_keeps_its_folder_name_in_a_catalog_titled_library(site):
    web, conn, catalog, _ids, _items, put, covers = site
    catalog.answers["Halo Reach GOTY"] = [cand(1, "Halo: Reach", year=2010, cover="co1")]
    put("Halo- Reach", "Halo Reach GOTY")
    enrich.enrich_pending(conn, catalog, covers)
    conn.execute("INSERT INTO libraries (name, titles) VALUES ('Local', '[\"igdb\", \"folder\"]')")
    conn.commit()
    titles = lambda: re.findall(r'<div class="ptitle">([^<]+)<', web.get("/games?view=grid").text)
    assert titles() == ["Halo: Reach"]
    goty = conn.execute("SELECT id FROM works WHERE folder_title = 'Halo Reach GOTY'").fetchone()[0]
    web.post(f"/review/{goty}/split", data={"alone": "1"})
    assert titles() == ["Halo Reach GOTY", "Halo: Reach"]


def test_a_user_can_neither_see_nor_use_the_split(site, visitor, monkeypatch):
    web, conn, catalog, ids, _items, put, covers = site
    catalog.answers["Halo Reach GOTY"] = [cand(1, "Halo: Reach", year=2010)]
    put("Halo- Reach", "Halo Reach GOTY")
    enrich.enrich_pending(conn, catalog, covers)
    item = conn.execute("SELECT id FROM items WHERE title = 'Halo- Reach'").fetchone()["id"]
    monkeypatch.setenv("HOARD_USER_PASSWORDS", "pw")
    web.post("/login", data={"password": "pw"})
    page = web.get(f"/games/{item}").text
    assert "2 folders" in page and "Split off" not in page
    r = web.post(f"/review/{ids['Halo- Reach']}/split", data={"alone": "1"}, follow_redirects=False)
    assert work(conn, ids["Halo- Reach"])["alone"] == 0 and r.status_code in (303, 403)


def test_a_name_search_misses_is_found_by_its_exact_name(site):
    _web, conn, catalog, _ids, _items, put, covers = site
    catalog.answers["CONTROL"] = [cand(5, "Control: Ultimate Edition", main=False)]
    catalog.answers["named CONTROL"] = [cand(6, "Control", year=2019), cand(5, "Control: Ultimate Edition")]
    put("Halo- Reach", "Prey", "Unknown Thing", "CONTROL")
    enrich.enrich_pending(conn, catalog, covers)
    w = conn.execute("SELECT * FROM works WHERE folder_title = 'CONTROL'").fetchone()
    assert (w["status"], w["title"], w["release_year"]) == ("matched", "Control", 2019)
    assert [c["igdb_id"] for c in json.loads(w["candidates"])] == [6, 5]  # merged without doubles


def test_the_exact_name_query_is_cached(tmp_path):
    path = str(tmp_path / "c.sqlite3")
    db.init_db(path)
    conn = db.connect(path)
    try:
        s = FakeSession(token(), Answer(200, [{"id": 1, "name": "Control"}]))
        c = client(s)
        assert c.named(conn, "CONTROL")[0]["name"] == "Control" == c.named(conn, "CONTROL")[0]["name"]
        assert len(s.calls) == 2 and 'where name ~ "CONTROL";' in s.calls[1][1]["data"].decode()
    finally:
        conn.close()


@pytest.mark.parametrize("term, plain", [
    ("Grandia II Anniversary Edition", "Grandia II"),
    ("Neverwinter Nights: Diamond Edition", "Neverwinter Nights"),
    ("King's Bounty: Crossworlds GOTY", "King's Bounty: Crossworlds"),
    ("8-Bit Adventures 1: The Forgotten Journey Remastered Edition", "8-Bit Adventures 1: The Forgotten Journey"),
    ("Dead Cells", "Dead Cells"),
])
def test_without_editions(term, plain):
    from hoard.matching import without_editions
    assert without_editions(term) == plain


def test_a_name_with_edition_words_is_searched_again_without_them(site):
    _web, conn, catalog, _ids, _items, put, covers = site
    catalog.answers["Grandia II"] = [cand(7, "Grandia II", year=2000), cand(8, "Grandia III")]
    put("Halo- Reach", "Prey", "Unknown Thing", "Grandia II Anniversary Edition")
    enrich.enrich_pending(conn, catalog, covers)
    w = conn.execute("SELECT * FROM works WHERE folder_title = 'Grandia II Anniversary Edition'").fetchone()
    assert (w["status"], w["title"]) == ("matched", "Grandia II")
    assert catalog.terms[-3:] == ["Grandia II Anniversary Edition", "named Grandia II Anniversary Edition",
                                  "Grandia II"]


def test_rivals_with_the_shared_front_are_only_other_games():
    # StarCraft II's bundles and expansions start with the folder name too, but they are not another game.
    wol = {**cand(1, "StarCraft II: Wings of Liberty", alt=["StarCraft II"]), "computer": True}
    trilogy = {**cand(2, "StarCraft II: Trilogy", main=False), "type": "Bundle", "computer": True}
    deluxe = {**cand(3, "StarCraft II Deluxe Edition", main=False), "computer": True}
    d = decide("StarCraft II", [wol, trilogy, deluxe])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 1


def test_a_full_game_wins_over_its_browser_version():
    jam = {**cand(1, "Toodee and Topdee", year=2018), "computer": True, "browser_only": True}
    full = {**cand(2, "Toodee and Topdee", main=False, year=2021), "computer": True, "browser_only": False}
    d = decide("Toodee and Topdee", [jam, full])
    assert d.status == "matched" and d.chosen and d.chosen["igdb_id"] == 2
    assert candidate({"id": 1, "name": "x", "platforms": [82]})["browser_only"] is True
    assert candidate({"id": 1, "name": "x", "platforms": [82, 6]})["browser_only"] is False


def test_a_review_card_shows_what_the_folder_holds_and_decides_in_place(site):
    web, _conn, _catalog, ids, *_ = site
    page = web.get("/review").text
    card = page.split(f'id="w{ids["Prey"]}"')[1].split("</section>")[0]
    assert '<p class="rv-has" title="P2P">Folder: P2P</p>' in card
    assert f'hx-post="/review/{ids["Prey"]}/pick" hx-target="#w{ids["Prey"]}"' in card
    # From the list page's htmx the answer is the decided card, not a redirect.
    r = web.post(f"/review/{ids['Prey']}/pick", data={"igdb_id": "3", "back": "/review"},
                 headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 200
    assert f'<section class="rv done" id="w{ids["Prey"]}">' in r.text and "&rarr; Prey (2017)" in r.text
    r = web.post(f"/review/{ids['Unknown Thing']}/none", data={"back": "/review"}, headers={"HX-Request": "true"})
    assert "not on IGDB" in r.text and f'href="/review/{ids["Unknown Thing"]}">Change' in r.text
    # The single page still redirects (its forms have no htmx).
    assert "hx-post" not in web.get(f"/review/{ids['Prey']}").text


def test_a_candidate_only_on_consoles_is_marked(site):
    web, conn, _catalog, ids, *_ = site
    cands = json.loads(work(conn, ids["Prey"])["candidates"])
    cands[0]["computer"] = False
    conn.execute("UPDATE works SET candidates = ? WHERE id = ?", (json.dumps(cands), ids["Prey"]))
    conn.commit()
    assert web.get("/review").text.count('<span class="console">consoles only</span>') == 1


def test_igdbs_title_shows_when_the_folder_has_another_of_its_names(site):
    web, conn, catalog, _ids, _items, put, covers = site
    catalog.answers["Biohazard 4"] = [cand(9, "Resident Evil 4", alt=["Biohazard 4"], year=2005)]
    put("Halo- Reach", "HALO- REACH ", "Prey", "Unknown Thing", "Biohazard 4")
    enrich.enrich_pending(conn, catalog, covers)
    item = conn.execute("SELECT id FROM items WHERE title = 'Biohazard 4'").fetchone()["id"]
    page = web.get(f"/games/{item}").text
    assert "2005 · RPG</p>" in page and "IGDB: “Resident Evil 4” · <a" in page
    # The catalog row comes before the source line.
    assert page.index('class="meta catalog"') < page.index("Library: Local")
