import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from agents.folder_agent.check import check_library, check_spelling, run_check
from agents.folder_agent.scanner import Library, scan_library
from hoard import db
from hoard.admin import create_source
from hoard.grouping import copy_ids
from hoard.main import create_app
from modules.titles import group_key


def test_group_key_ignores_case_and_extra_spaces():
    assert group_key("ZERO PARADES") == group_key("Zero  Parades ") == "zero parades"
    assert group_key("Zero Parades 2") != group_key("Zero Parades")


def ver(label, origin=None, role="main", created="2024-01-01T00:00:00Z", size=100, **extra):
    return {"label": label, "delivery": "files", "role": role, "origin": origin, "created_at": created,
            "size_bytes": size, "file_count": 1, **extra}


def game(key, title, origin, *releases, fields=None):
    """A game whose releases came from `origin` unless they say otherwise."""
    return {"key": key, "category": "games", "title": title, "fields": fields or {},
            "releases": [{**r, "origin": r.get("origin") or origin} for r in releases]}


@pytest.fixture
def site(tmp_path):
    """Two libraries of one source and a second source, with the same game under different case."""
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    sid2, token2 = create_source(conn, "folder", "Store")

    def put(source, token_, *items):
        r = client.put(f"/api/v1/sources/{source}/snapshot",
                       json={"generated_at": "2026-12-01T00:00:00Z", "items": list(items)},
                       headers={"Authorization": f"Bearer {token_}"})
        assert r.status_code == 200, r.text

    put(sid, token,
        game("gog", "ZERO PARADES", "GOG", ver("GOG", "GOG", created="2026-10-01T00:00:00Z", size=1000)),
        game("scene", "Zero Parades", "Scene",
             ver("ZP.v1-GRP", "Scene", created="2026-11-01T00:00:00Z", size=500),
             ver("ZP.Update.v2-GRP", "Scene", role="update", created="2026-12-01T00:00:00Z", size=50)),
        game("solo", "Solo Game", "P2P", ver("P2P: g", "P2P")))
    # A fixed date: without one the version falls back to the item's first_seen, which is today.
    store_version = {"label": "Steam", "delivery": "store", "role": "main", "created_at": "2026-11-15T00:00:00Z"}
    put(sid2, token2, game("store", "zero  parades", "Steam", store_version))
    ids = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM items")}
    yield client, conn, ids, sid
    conn.close()


def test_copies_of_a_game_are_found_across_libraries_and_sources(site):
    _client, conn, ids, _sid = site
    assert copy_ids(conn, ids["scene"]) == [ids["gog"], ids["scene"], ids["store"]]
    assert copy_ids(conn, ids["solo"]) == [ids["solo"]]
    assert copy_ids(conn, 99999) == []


def test_list_shows_a_game_once_with_all_its_origins_and_summed_numbers(site):
    client, _conn, ids, _sid = site
    html = client.get("/games?view=list").text
    assert html.count('class="ptitle"') == 2  # ZERO PARADES (three copies) and Solo Game
    # The entry of the merged game: the block of the poster or row that holds its title.
    entry = next(block for block in html.split('<a class="game"') if "ZERO PARADES" in block)
    entry = entry[:entry.index("</a>")]
    assert f'href="/games/{ids["gog"]}"' in entry  # links to the first copy
    assert ">GOG<" in entry and ">Scene<" in entry and ">Steam<" in entry
    assert "2 games" in html and "1 with more than one copy" in html  # ZERO PARADES
    # Downloads and size add up: 1 + 2 + 1 versions, 1000 + 500 + 50 bytes.
    cells = re.findall(r'<span class="num c-(?:dl|size)">([^<]*)</span>', entry)
    assert cells == ["4", "1.51 KiB"]
    # Added is the earliest main version, Updated the latest version of any kind.
    assert '<span class="num c-added">2026-10-01</span>' in entry
    assert '<span class="num c-upd">2026-12-01</span>' in entry
    tabs = re.findall(r">(All|Local|Store) <span>(\d+)</span>", html)
    assert tabs == [("All", "2"), ("Local", "2"), ("Store", "1")]


def test_a_filter_matches_the_game_and_shows_all_its_copies(site):
    client, _conn, _ids, _sid = site
    html = client.get("/games?origin=Steam&view=grid").text
    assert html.count('class="ptitle"') == 1
    entry = html[html.index('class="game"'):html.index('class="ptitle"')]
    assert ">GOG<" in entry and ">Scene<" in entry  # every origin, not only the filtered one
    assert "Solo Game" not in html


def test_sort_by_updated_uses_the_newest_version_of_any_copy(site):
    client, _conn, _ids, _sid = site
    titles = re.findall(r'class="ptitle">([^<]*)', client.get("/games?sort=updated&view=grid").text)
    assert titles == ["ZERO PARADES", "Solo Game"]


def test_game_page_shows_every_copy_with_sub_headings(site):
    client, _conn, ids, _sid = site
    page = client.get(f"/games/{ids['scene']}").text
    assert "Libraries: Local, Store" in page and "3 folders" in page
    assert "Origins: GOG, Scene, Steam" in page
    # The "Game" section holds GOG, Scene and the store entry: one sub-heading each.
    section = page[page.index("<h2>Game</h2>"):page.index("<h2>Updates</h2>")]
    assert section.count('class="vsub"') == 3
    assert section.index('class="vsub"') < section.index("ZP.v1-GRP")
    # The "Updates" section only has Scene: no sub-heading there.
    assert 'class="vsub"' not in page[page.index("<h2>Updates</h2>"):]


def test_a_section_with_one_origin_has_no_sub_headings(site):
    client, _conn, ids, _sid = site
    page = client.get(f"/games/{ids['solo']}").text
    assert 'class="vsub"' not in page
    assert "P2P: g" in page


def test_section_zip_covers_every_copy(tmp_path):
    for rel, data in (("lib1/Game/@GOG/a.txt", b"AAA"), ("lib2/GAME/rel/b.txt", b"BBBB")):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")

    def where(rel):
        return {"type": "server_path", "path": str(tmp_path / rel), "is_dir": True}

    items = [game("a", "Game", "GOG", ver("GOG", "GOG", location=where("lib1/Game/@GOG"))),
             game("b", "GAME", "Scene", ver("rel", "Scene", location=where("lib2/GAME/rel")))]
    client.put(f"/api/v1/sources/{sid}/snapshot", json={"generated_at": "2026-12-01T00:00:00Z", "items": items},
               headers={"Authorization": f"Bearer {token}"})
    item_id = conn.execute("SELECT id FROM items WHERE key = 'a'").fetchone()[0]
    conn.close()
    r = client.get(f"/zip/{item_id}/main")
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert sorted(names) == ["@GOG/a.txt", "rel/b.txt"]


def test_origin_is_part_of_the_api_and_optional(site):
    _client, conn, _ids, _sid = site
    rows = {r["label"]: r["origin"] for r in conn.execute("SELECT label, origin FROM releases")}
    assert rows["GOG"] == "GOG" and rows["ZP.v1-GRP"] == "Scene" and rows["Steam"] == "Steam"


def test_sub_headings_are_the_origin_else_the_at_folder(tmp_path, decide):
    for rel in ("G/@P2P/Game-GRP/g.exe", "G/@GitHub/Repos/r.txt", "G/@Update/u.exe", "S/Rel.v1-GRP/x.bin"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
    at = scan_library(Library("Games", str(tmp_path), layout="at-folders"))
    (g,) = [item for item in at if item["title"] == "G"]
    assert {label: d[2] for label, d in decide(g).items()} == {"Game-GRP": "P2P", "Repos": "GitHub", "u.exe": None}
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    client.put(f"/api/v1/sources/{sid}/snapshot", json={"generated_at": "2026-12-01T00:00:00Z", "items": [g]},
               headers={"Authorization": f"Bearer {token}"})
    item_id = conn.execute("SELECT id FROM items").fetchone()[0]
    conn.close()
    page = client.get(f"/games/{item_id}").text
    # The game itself comes from two origins: a sub-heading each. The update has no origin: its @ folder names it.
    game_part = page[page.index("<h2>Game</h2>"):page.index("<h2>Updates</h2>")]
    assert ">GitHub</span>" in game_part and ">P2P</span>" in game_part
    assert "u.exe" in page[page.index("<h2>Updates</h2>"):]



def test_a_sub_heading_never_repeats_its_section(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    releases = [{"label": "Pack.zip", "delivery": "files", "folder": "DLC"},
                {"label": "Game.Expansion-GRP", "delivery": "files", "origin": "Scene"},
                {"label": "Bonus.zip", "delivery": "files", "folder": "DLC", "origin": "P2P"},
                {"label": "Game-GRP", "delivery": "files", "origin": "Scene"}]
    client.put(f"/api/v1/sources/{sid}/snapshot", json={"generated_at": "2026-12-01T00:00:00Z", "items": [
        {"key": "g", "category": "games", "title": "Game", "releases": releases}]},
        headers={"Authorization": f"Bearer {token}"})
    item_id = conn.execute("SELECT id FROM items").fetchone()[0]
    conn.close()
    page = client.get(f"/games/{item_id}").text
    dlc = page[page.index("<h2>DLC</h2>"):]
    # @DLC with no origin has no name of its own; with the library's origin (P2P) it is filed under that.
    assert ">Other</span>" in dlc and ">Scene</span>" in dlc and ">P2P</span>" in dlc
    assert ">DLC</span>" not in dlc


def lib_with(tmp_path, name, *games):
    root = tmp_path / name
    for g in games:
        (root / g / "@P2P" / "x").mkdir(parents=True)
        (root / g / "@P2P" / "x" / "f.bin").write_bytes(b"x")
    return Library(name, str(root))


def test_check_reports_the_same_game_spelled_differently(tmp_path, capsys):
    one = lib_with(tmp_path, "Games", "Zero Parades", "Same Name")
    two = lib_with(tmp_path, "Games (GOG)", "ZERO PARADES", "Same Name")
    three = lib_with(tmp_path, "Games (Scene)", "Zero  Parades")
    found = check_spelling([check_library(one), check_library(two), check_library(three)])
    assert len(found) == 1 and found[0].rule == "spelling"
    assert "'ZERO PARADES' in Games (GOG)" in found[0].message and "'Zero Parades' in Games" in found[0].message
    assert "'Zero  Parades' in Games (Scene)" in found[0].message and "Same Name" not in found[0].message

    assert run_check([one, two, three]) is False
    out = capsys.readouterr().out
    assert "== Across the libraries ==" in out and "1 problems" in out
    assert "Same game, different spelling in different libraries (1):" in out


def test_check_is_quiet_when_the_spelling_is_the_same(tmp_path, capsys):
    one = lib_with(tmp_path, "Games", "Same Name")
    two = lib_with(tmp_path, "Games (GOG)", "Same Name")
    assert run_check([one, two]) is True
    assert "0 problems: all good" in capsys.readouterr().out
