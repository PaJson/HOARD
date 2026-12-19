import re

import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app
from hoard.web import filesize, letter_of, plural, title_order


def item(key, title, origin: str | None = "P2P", releases=(), **kw):
    """A game whose releases came from `origin` unless they say otherwise (an extra in an @ folder has none)."""
    return {"key": key, "category": "games", "title": title, **kw,
            "releases": [{**r, "origin": r.get("origin", origin if r.get("role", "main") == "main" else None)}
                         for r in releases]}


@pytest.fixture
def web(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    sid2, token2 = create_source(conn, "folder", "Other")

    def put(source, token_, *items):
        r = client.put(f"/api/v1/sources/{source}/snapshot",
                       json={"generated_at": "2026-10-24T18:00:00Z", "items": list(items)},
                       headers={"Authorization": f"Bearer {token_}"})
        assert r.status_code == 200

    alpha = item("a", "Alpha Quest", "GOG", releases=[
        {"label": "GOG", "delivery": "files", "size_bytes": 3 * 1024**3, "file_count": 5,
         "location": {"type": "server_path", "path": "/srv/x/@GOG"}},
        {"label": "Xtra: Dox", "delivery": "files", "role": "extra", "size_bytes": 2048}])
    beta = item("b", "Beta <script>alert(1)</script>", "Scene")
    put(sid, token, alpha, beta, item("c", "Gone Game"))
    put(sid, token, alpha, beta)  # "Gone Game" is now missing
    extras_only = item("e", "Extras Only", None, releases=[
        {"label": "Xtra: OST", "delivery": "files", "role": "extra"}])
    with_update = item("u", "Updated Game", "P2P", releases=[
        {"label": "P2P: game.7z", "delivery": "files"},
        {"label": "Update: u1.exe", "delivery": "files", "role": "update"}])
    put(sid2, token2, item("z", "Zeta Game"), extras_only, with_update)
    ids = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM items")}
    yield client, ids, sid, sid2
    conn.close()


def test_home_is_a_start_page_with_a_tile_per_category(web):
    r = web[0].get("/", follow_redirects=False)
    assert r.status_code == 200
    assert 'class="tile" href="/games"' in r.text and "Games" in r.text
    assert "5 games</span>" in r.text  # no title has two copies here
    assert 'class="brand" href="/"' in r.text


def test_games_toolbar_counts_copies_and_filters_titles_in_several_places(web):
    client = web[0]
    conn = db.connect(client.app.state.db_path)
    sid, token = create_source(conn, "folder", "Copies")
    conn.close()

    def put(*items):
        r = client.put(f"/api/v1/sources/{sid}/snapshot", json={"generated_at": "2026-10-24T18:00:00Z",
                                                                "items": list(items)},
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200

    html = client.get("/games").text
    assert "more than one copy" not in html and "Several places" not in html
    # A second folder with only extras (an @Xtra next to the GOG copy): in several places, but no second copy.
    put(item("dup", "ALPHA QUEST", releases=[{"label": "Xtra", "delivery": "files", "role": "extra"}]))
    html = client.get("/games").text
    assert html.count('class="ptitle"') == 5  # still listed once
    assert "more than one copy" not in html
    assert '<option value="places" >Several places</option>' in html
    only = client.get("/games?has=places").text
    assert '<div class="ptitle">Alpha Quest' in only and only.count('class="ptitle"') == 1
    # A second folder that holds the game itself is a second copy.
    put(item("dup", "ALPHA QUEST", releases=[{"label": "P2P", "delivery": "files"}]))
    html = client.get("/games").text
    assert '<a href="/games?has=copies">1 with more than one copy</a>' in html
    assert html.index('value="copies"') < html.index('value="places"') < html.index('value="extra"')
    only = client.get("/games?has=copies").text
    assert '<div class="ptitle">Alpha Quest' in only and only.count('class="ptitle"') == 1
    assert '<option value="copies" selected>' in only and "1 with more than one copy" in only
    one = " ".join(client.get("/games?q=zeta").text.split())
    assert "1 game </div>" in one


def test_games_toolbar_uses_selects_and_keeps_the_choice(web):
    html = web[0].get("/games?origin=GOG&sort=added").text
    assert 'class="chrome"' in html and 'class="toolbar"' in html
    assert '<option value="GOG" selected>' in html and '<option value="added" selected>' in html
    assert 'name="has"' in html and 'class="seg view-group"' in html
    # The genre filter is there even with no catalog lookup (greyed out), and the counts sit on the tab row, so
    # neither the toolbar's shape nor the counts' place changes from tab to tab.
    assert '<select name="genre" disabled>' in html
    start = html.index('class="tabs"')
    tabs = html[start:html.index("</nav>", start)]
    assert 'class="counts"' in tabs and 'class="counts"' not in html[html.index('class="toolbar"'):]


def test_static_files_are_linked_with_a_content_hash(web):
    client = web[0]
    html = client.get("/games").text
    links = re.findall(r'(?:href|src)="(/static/[^"]+\?v=[0-9a-f]{10})"', html)
    assert {link.split("?")[0] for link in links} == {"/static/style.css", "/static/htmx.min.js", "/static/app.js",
                                                     "/static/favicon.ico", "/static/apple-touch-icon.png",
                                                     "/static/logo.png"}
    assert all(client.get(link).status_code == 200 for link in links)


def test_games_page_lists_items_and_hides_missing(web):
    html = web[0].get("/games").text
    assert "Alpha Quest" in html and "Zeta Game" in html
    assert "Gone Game" not in html


def test_titles_are_escaped(web):
    html = web[0].get("/games").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_filter_by_library_origin_and_search(web):
    client, _, _sid, _sid2 = web
    assert "Zeta Game" not in client.get("/games?library=Local").text
    only = client.get("/games?library=Other").text
    assert "Zeta Game" in only and "Alpha Quest" not in only
    gog = client.get("/games?origin=GOG").text
    assert "Alpha Quest" in gog and "Zeta Game" not in gog
    assert "Alpha Quest" in client.get("/games?q=alph").text
    assert "No games found" in client.get("/games?q=nothing-like-this").text


@pytest.mark.parametrize("q, found", [
    ("quest alpha", True),      # any order
    ("  ALPH   ue ", True),     # parts of words, any case, extra spaces
    ("alpha zeta", False),      # every word must be there, in the same title
])
def test_search_matches_each_word_in_any_order(web, q, found):
    page = web[0].get("/games", params={"q": q}).text
    assert ("Alpha Quest" in page) is found
    assert ("No games found" in page) is not found


def card(html, title):
    """The poster block of one game, from its link to the end of its meta line."""
    start = html.index(f'class="ptitle">{title}')
    return html[html.rindex('<a class="game"', 0, start):start]


def test_poster_tags_and_no_game_style(web):
    html = web[0].get("/games").text
    alpha, extras, updated = (card(html, t) for t in ("Alpha Quest", "Extras Only", "Updated Game"))
    assert ">EXTRA<" in alpha and "no-game" not in alpha
    assert ">EXTRA<" in extras and "no-game" in extras
    assert ">UPD<" in updated and "no-game" not in updated
    assert "tag" not in card(html, "Zeta Game").replace("ptitle", "")


def test_every_origin_gets_a_badge_and_a_filter_match(web):
    client = web[0]
    conn = db.connect(client.app.state.db_path)
    token = create_source(conn, "folder", "Multi")
    conn.close()
    two = item("m", "Two Origins", releases=[{"label": "a", "delivery": "files", "origin": "P2P"},
                                             {"label": "b", "delivery": "files", "origin": "SCS"}])
    r = client.put(f"/api/v1/sources/{token[0]}/snapshot",
                   json={"generated_at": "2026-10-24T18:00:00Z", "items": [two]},
                   headers={"Authorization": f"Bearer {token[1]}"})
    assert r.status_code == 200

    html = client.get("/games").text
    block = card(html, "Two Origins")
    assert ">P2P<" in block and ">SCS<" in block
    assert ">SCS<" in html.split('id="games"')[0]  # chip exists for the second origin
    assert "Two Origins" in client.get("/games?origin=SCS").text
    assert "Alpha Quest" not in client.get("/games?origin=SCS").text


def push(client, name, *items):
    conn = db.connect(client.app.state.db_path)
    sid, token = create_source(conn, "folder", name)
    conn.close()
    r = client.put(f"/api/v1/sources/{sid}/snapshot",
                   json={"generated_at": "2026-10-24T18:00:00Z", "items": list(items)},
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def item_id(client, key):
    conn = db.connect(client.app.state.db_path)
    try:
        return conn.execute("SELECT id FROM items WHERE key = ?", (key,)).fetchone()[0]
    finally:
        conn.close()


def test_more_than_three_badges_collapse_into_a_counter(web):
    client = web[0]
    origins = ["GitHub", "GitLab", "P2P", "Release", "SCS"]
    push(client, "Many", item("many", "Many Origins", releases=[
        {"label": o, "delivery": "files", "origin": o} for o in origins]))

    block = card(client.get("/games").text, "Many Origins")

    assert ">GitHub<" in block and ">GitLab<" in block and ">P2P<" in block
    assert ">Release<" not in block and ">+2<" in block
    assert 'title="Release, SCS"' in block
    page = client.get(f"/games/{item_id(client, 'many')}").text
    assert all(f">{o}<" in page for o in origins)  # the item page keeps every badge


def test_item_links_only_allow_web_addresses(web):
    client = web[0]
    push(client, "Links", item("l", "Linked", links=["https://github.com/a/b", "javascript:alert(1)"],
                               releases=[{"label": "x", "delivery": "files"}]))

    page = client.get(f"/games/{item_id(client, 'l')}").text

    assert 'href="https://github.com/a/b"' in page
    assert "javascript:" not in page


def test_releases_with_numbers_are_listed_in_numeric_order(web):
    client = web[0]
    names = ["Game.Update.v1.1.110-RUNE", "Game.Update.v1.1.93-RUNE", "Game.Update.v1.1.9-RUNE"]
    push(client, "Num", item("num", "Num Game", releases=[
        {"label": n, "delivery": "files", "role": "update"} for n in names]))

    page = client.get(f"/games/{item_id(client, 'num')}").text

    found = [page.index(n) for n in sorted(names, key=lambda n: int(n.split(".")[-1].split("-")[0]))]
    assert found == sorted(found)


def test_sections_show_count_total_and_all_start_collapsed(web):
    client = web[0]
    many = [{"label": f"Update: {n}", "delivery": "files", "role": "update", "size_bytes": 1024}
            for n in range(8)]
    push(client, "Long", item("long", "Long Game", releases=[
        {"label": "P2P: game", "delivery": "files", "size_bytes": 2048}, *many,
        {"label": "Xtra: a", "delivery": "files", "role": "extra", "size_bytes": 1}]))

    page = client.get(f"/games/{item_id(client, 'long')}").text
    sections = {m.group(2): m.group(1) for m in re.finditer(
        r'<details class="versions" (open)?>\s*<summary>\s*<h2>([^<]*)</h2>', page)}

    assert "8 &middot; 8.00 KiB" in page
    # Every section starts collapsed, short or long, the game itself too.
    assert set(sections) == {"Game", "Updates", "Extras"} and not any(sections.values())


def test_a_game_page_links_to_the_previous_and_next_game_of_its_list(web):
    client = web[0]
    for key, title in (("pa", "Pa Alpha"), ("pb", "Pa Beta"), ("pc", "Pa Gamma")):
        push(client, f"Src {key}", item(key, title, releases=[{"label": "game", "delivery": "files", "size_bytes": 1}]))
    beta = item_id(client, "pb")
    # The list's game links carry its filters and order, so the game page knows its neighbours there.
    listed = client.get("/games?q=Pa&sort=title&dir=desc").text
    assert f'href="/games/{beta}?q=Pa&amp;dir=desc"' in listed
    page = client.get(f"/games/{beta}?q=Pa&dir=desc").text
    prev = re.search(r'rel="prev" href="([^"]+)"', page)
    nxt = re.search(r'rel="next" href="([^"]+)"', page)
    assert prev and nxt and "2 of 3" in page
    assert prev.group(1) == f"/games/{item_id(client, 'pc')}?q=Pa&amp;dir=desc"  # Z to A: Gamma comes before Beta
    assert nxt.group(1) == f"/games/{item_id(client, 'pa')}?q=Pa&amp;dir=desc"
    assert 'data-back href="/games?q=Pa&amp;dir=desc"' in page
    # At the end of the list there is no next; a game the list leaves out has no neighbours at all.
    first = client.get(f"/games/{item_id(client, 'pc')}?q=Pa&dir=desc").text
    assert 'rel="prev"' not in first and 'rel="next"' in first
    assert "prevnext" not in client.get(f"/games/{beta}?q=Nothing").text


def test_has_filter(web):
    client = web[0]
    html = client.get("/games?has=extra").text
    assert "Alpha Quest" in html and "Extras Only" in html
    assert "Zeta Game" not in html and "Updated Game" not in html
    html = client.get("/games?has=update").text
    assert "Updated Game" in html and "Alpha Quest" not in html
    assert "Zeta Game" in client.get("/games?has=bogus").text  # unknown value is ignored


def test_has_chips_only_list_roles_that_exist(web):
    html = web[0].get("/games?q=zeta").text
    # Nothing to pick: the filter stays in place, greyed out, so the toolbar keeps its shape.
    assert '<select name="has" disabled>' in html and ">Extras<" not in html.split('id="games"')[0]
    html = web[0].get("/games?q=zeta&has=extra").text
    assert '<option value="extra" selected>' in html  # the chosen one stays listed
    html = web[0].get("/games").text
    assert ">Extras<" in html and ">Updates<" in html and ">Patches<" not in html


def test_item_page_shows_sections_sizes_and_paths(web):
    client, ids, _, _ = web
    html = client.get(f"/games/{ids['a']}").text
    assert "Alpha Quest" in html
    assert "<h2>Game</h2>" in html and "<h2>Extras</h2>" in html
    assert "3.00 GiB" in html and "2.00 KiB" in html
    assert "/srv/x/@GOG" in html
    assert "Origin: GOG" in html  # the extra has no origin of its own


def test_missing_item_page_404(web):
    assert web[0].get("/games/99999").status_code == 404


def test_item_without_versions(web):
    client, ids, _, _ = web
    assert "No downloads for this game" in client.get(f"/games/{ids['b']}").text


def test_static_css_served(web):
    assert web[0].get("/static/style.css").status_code == 200


def test_plural():
    assert plural(1, "folder") == "1 folder" and plural(5, "folder") == "5 folders"
    assert plural(0, "different title") == "0 different titles"


def test_filesize():
    assert filesize(None) == "-"
    assert filesize(512) == "512 B"
    assert filesize(1536) == "1.50 KiB"
    assert filesize(5 * 1024**3) == "5.00 GiB"


def test_cards_show_when_a_game_was_added(web):
    html = web[0].get("/games").text
    # Each piece stays whole, so "added" never parts from its date when the card is narrow.
    # The date first, then the releases.
    assert re.search(r"<span>added \d{4}-\d\d-\d\d</span><span>\d+ releases?</span>", card_meta(html, "Zeta Game"))


def card_meta(html, title):
    """The meta line under one poster."""
    start = html.index(f'class="ptitle">{title}')
    return html[start:html.index("</div>", html.index('class="pmeta"', start))]


def test_list_view_has_columns_and_is_remembered_in_a_cookie(web):
    client = web[0]
    client.cookies.set("hoard_badges", "on")
    assert 'class="games grid"' in client.get("/games").text
    listing = client.get("/games?view=list").text
    assert 'class="games list"' in listing and 'class="games grid"' not in listing
    assert ">Releases<" in listing and ">Size<" in listing and ">Added<" in listing
    row = listing[listing.index("Alpha Quest"):]
    assert "3.00 GiB" in row[:600] and re.search(r"\d{4}-\d\d-\d\d", row[:600])
    # The cookie keeps the list on later visits, even through the filters.
    assert 'class="games list"' in client.get("/games?sub=GOG").text
    assert 'class="games grid"' in client.get("/games?view=grid").text
    assert 'class="games grid"' in client.get("/games").text
    # An unknown view is ignored.
    assert 'class="games grid"' in client.get("/games?view=nonsense").text


def test_alphabet_bar_jumps_to_the_first_game_of_each_letter(web):
    client = web[0]
    html = client.get("/games").text
    assert 'href="#letter-A"' in html and 'href="#letter-Z"' in html
    # A to Z are always there, dimmed without games; Å, Ä and Ö only when a title starts with one.
    assert "<span><i>Q</i></span>" in html and 'href="#letter-Q"' not in html
    assert ">Å</i>" not in html and ">Ö</i>" not in html
    assert html.count('id="letter-A"') == 1 and 'id="letter-Z"' in html
    assert html.index('id="letter-A"') < html.index("Alpha Quest")
    # Same anchors in the list view; the bar is hidden in date order and without games.
    assert 'id="letter-A"' in client.get("/games?view=list").text
    assert 'class="alpha"' not in client.get("/games?sort=added").text
    assert 'class="alpha"' not in client.get("/games?q=nothing-like-this").text


def test_title_order_follows_the_letter_bar():
    titles = ["Zwei", "Öoo", "okami", "Über Alles", "Ängel", "Århus", "Ørnen", "Æblet", "Pong", "漢字", "8-Bit"]
    # '#' first (digits and other scripts), A to Z with accents ignored (Ü is U), then Å, Ä (Æ) and Ö (Ø).
    assert sorted(titles, key=title_order) == [
        "8-Bit", "漢字", "okami", "Pong", "Über Alles", "Zwei", "Århus", "Ängel", "Æblet", "Öoo", "Ørnen"]
    assert [letter_of(t) for t in ("Öoo", "ärm", "Ørnen", "Æblet", "Über")] == ["Ö", "Ä", "Ö", "Ä", "U"]


def test_letter_groups():
    assert letter_of("Alpha") == "A" and letter_of("  zed") == "Z"
    assert letter_of("\u00c9lan") == "E"
    assert letter_of("8-Bit Adventures") == "#" and letter_of("") == "#"
    assert letter_of("\u6f22\u5b57") == "#"


def test_extras_are_one_section_sorted_and_labelled_by_their_tag(web):
    client = web[0]
    conn = db.connect(client.app.state.db_path)
    new_sid, new_token = create_source(conn, "folder", "Extra roles")
    conn.close()
    # Folders as the folder agent sends them: the server's rules make the requirement and the installer extras.
    game = item("r", "Needs Things", releases=[
        {"label": "g", "delivery": "files", "folder": "P2P"},
        {"label": "vcredist.exe", "delivery": "files", "folder": "Requirement"},
        {"label": "setup.exe", "delivery": "files", "folder": "Installer"},
        {"label": "a-map.zip", "delivery": "files", "folder": "Xtra"},
        {"label": "Game.DLC-GRP", "delivery": "files", "folder": "DLC"}])
    r = client.put(f"/api/v1/sources/{new_sid}/snapshot",
                   json={"generated_at": "2026-10-24T18:00:00Z", "items": [game]},
                   headers={"Authorization": f"Bearer {new_token}"})
    assert r.status_code == 200
    poster = card(client.get("/games").text, "Needs Things")
    assert ">DLC<" in poster and ">EXTRA<" in poster and ">REQ<" not in poster
    conn = db.connect(client.app.state.db_path)
    item_id = conn.execute("SELECT id FROM items WHERE key = 'r'").fetchone()[0]
    conn.close()
    page = client.get(f"/games/{item_id}").text
    assert re.findall(r"<h2>([^<]+)</h2>", page) == ["Game", "DLC", "Extras"]
    extras = page[page.index("<h2>Extras</h2>"):]
    # Sorted by tag (none first), the tag in front of the name; the admin sees which rule decided.
    assert extras.index("a-map.zip") < extras.index("Online installer") < extras.index("Requirement")
    assert '<span class="tag rtag">Online installer</span>setup.exe' in extras
    assert "@Requirement" in extras


def test_games_page_is_a_fixed_header_over_a_scrolling_panel_with_the_letter_bar_inside(web):
    html = web[0].get("/games").text
    assert '<body class="browse no-badges">' in html
    # Header and toolbar first, then one panel holding the letter bar and the scroller. The bar comes first in the
    # page (CSS shows it on the right), so a long list arriving in parts never gets narrower when the bar arrives.
    chrome, panel = html.index('class="chrome"'), html.index('class="panel"')
    scroller, alpha = html.index('class="scroller"'), html.index('class="alpha"')
    assert chrome < panel < alpha < scroller
    # Other pages keep the ordinary scrolling page. The version and tagline are in the top bar of every page.
    start = web[0].get("/").text
    assert '<body class=" no-badges">' in start and 'class="panel"' not in start
    assert "stay online" in html and "stay online" in start and "<footer>" not in start and "<footer>" not in html


def test_letter_script_ships_with_the_page(web):
    script = web[0].get("/static/app.js").text
    assert "hoard-scroll:" in script and ".alpha" in script and "scrollTo" in script


def test_game_page_has_a_back_button_to_the_list(web):
    client, ids, _, _ = web
    page = client.get(f"/games/{ids['a']}").text
    assert 'class="back" data-back href="/games"' in page and "&larr; Games" in page
    script = client.get("/static/app.js").text
    assert "a[data-back]" in script and "history.back()" in script


def test_grid_and_list_are_the_same_markup_so_the_browser_can_switch_without_asking(web):
    client = web[0]
    client.cookies.set("hoard_badges", "on")
    grid = client.get("/games?view=grid").text
    listing = client.get("/games?view=list").text
    assert 'class="games grid" id="games"' in grid and 'class="games list" id="games"' in listing
    # Same games, same cells; only the class on #games differs.
    strip = lambda html: html.replace("games grid", "games").replace("games list", "games")
    games = lambda html: html[html.index('id="games"'):]
    assert games(strip(grid)).replace(" on", "") == games(strip(listing)).replace(" on", "")
    assert 'data-view="grid"' in grid and 'data-view="list"' in grid
    script = client.get("/static/app.js").text
    assert 'a[data-view]' in script and "hoard_layout=" in script
    # Switching the view must not rewrite the whole class: that dropped no-badges and brought the badges back.
    assert 'games.className = "games "' not in script and 'games.classList.add(choice.dataset.view)' in script


def test_badges_are_off_by_default_and_the_choice_is_remembered(web):
    client = web[0]
    off = client.get("/games?view=grid").text
    assert 'class="games grid no-badges" id="games"' in off and 'aria-pressed="false"' in off
    assert "hoard_badges=" in client.get("/static/app.js").text
    client.cookies.set("hoard_badges", "on")
    on = client.get("/games?view=grid").text
    assert 'class="games grid" id="games"' in on and 'id="badge-toggle" class="badge-switch" aria-pressed="true"' in on
    client.cookies.set("hoard_badges", "off")
    assert 'class="games grid no-badges" id="games"' in client.get("/games?view=grid").text
    assert ".no-badges .badges" in client.get("/static/style.css").text
    # The setting is the body's class, so a game page follows it as well.
    assert "no-badges" in off.split("<body", 1)[1].split(">", 1)[0]


def test_view_cookie_can_be_written_by_the_page_script(web):
    r = web[0].get("/games?view=list")
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("hoard_layout=list") and "httponly" not in cookie.lower()


def test_a_library_in_two_places_is_one_tab(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    try:
        for root, title in (("/srv/Storage1/GOG", "Alpha Quest"), ("/srv/Storage2/GOG", "Beta Quest")):
            sid, token = create_source(conn, "folder", "Games (GOG)", root_path=root)
            r = client.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {token}"},
                           json={"generated_at": "2026-12-05T00:00:00Z", "items": [item(title, title, "GOG")]})
            assert r.status_code == 200
        page = client.get("/games").text
        tabs = page.split('<nav class="tabs">')[1].split("</nav>")[0]
        assert tabs.count("Games (GOG)") == 1 and "Games (GOG) <span>2</span>" in tabs
        one = client.get("/games?library=Games (GOG)").text
        assert "Alpha Quest" in one and "Beta Quest" in one
    finally:
        conn.close()


def test_swedish_letters_join_the_bar_only_when_a_title_has_them(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    try:
        sid, token = create_source(conn, "folder", "Local")
        r = client.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {token}"},
                       json={"generated_at": "2026-12-05T00:00:00Z",
                             "items": [item("o", "\u00d6oo"), item("p", "Pong"), item("u", "\u00dcber Alles")]})
        assert r.status_code == 200
    finally:
        conn.close()
    html = client.get("/games?view=grid").text
    bar = html[html.index('class="alpha"'):]
    assert 'href="#letter-\u00d6"' in bar and ">\u00c5</i>" not in bar and ">\u00c4</i>" not in bar
    # Ö comes after Z in the bar and in the list, and the game carries its anchor.
    assert bar.index(">Z</i>") < bar.index(">\u00d6</i>")
    assert html.index(">Pong<") < html.index('id="letter-\u00d6"')
    # \u00dc is not a letter of its own: "\u00dcber Alles" is the first game under U, between Pong and \u00d6oo.
    assert ">\u00dc</i>" not in bar
    assert html.index(">Pong<") < html.index('id="letter-U"') < html.index("\u00dcber Alles") < html.index(">\u00d6oo")


def test_the_search_field_is_named_after_its_list_and_keeps_a_reversed_order(web):
    client = web[0]
    page = client.get("/games").text
    assert 'placeholder="Search Games"' in page and "data-clear" in page and "data-live" in page
    assert 'name="dir"' not in page  # the order of its own: nothing to keep
    page = client.get("/games?sort=title&dir=desc").text
    assert '<input type="hidden" name="dir" value="desc" data-dir>' in page
    # Inside a library tab the field says which.
    assert 'placeholder="Search Games (GOG)"' in client.get("/games?library=Games+%28GOG%29").text


def test_the_list_swaps_in_place_and_keeps_the_search_field(web):
    page = web[0].get("/games").text
    # Tabs, filters, search and sort swap in only #browse (htmx); the field is kept, game links are page loads.
    assert '<div id="browse" hx-boost="true" hx-target="#browse" hx-select="#browse" hx-swap="outerHTML">' in page
    assert 'id="q" hx-preserve' in page and 'data-search="Search Games"' in page
    assert 'id="games" hx-boost="false"' in page and '<div class="lhead" hx-boost="true">' in page
    assert 'class="seg view-group" aria-label="View" hx-boost="false"' in page
