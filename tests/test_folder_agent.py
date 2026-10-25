import pytest
from fastapi.testclient import TestClient

from agents.folder_agent.scanner import Library, ScanError, build_snapshot, scan_library
from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def make(root, rel, size=10):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def by_title(items):
    return {i["title"]: i for i in items}


def test_gog_library_bundles_installer_parts_into_one_version(tmp_path):
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651).exe", 100)
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651)-1.bin", 400)
    make(tmp_path, "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    lib = Library("Games (GOG)", str(tmp_path), subcategory="GOG", bundle=["GOG"])

    items = by_title(scan_library(lib))

    zwei = items["Zwei- The Arges Adventure"]
    assert zwei["key"] == "folder:Games (GOG)/Zwei- The Arges Adventure"
    assert zwei["subcategory"] == "GOG"
    (v,) = zwei["versions"]
    assert (v["label"], v["role"], v["size_bytes"], v["file_count"]) == ("GOG", "main", 500, 2)
    assert v["location"]["path"].endswith("@GOG")
    assert len(items["qomp"]["versions"]) == 1


def test_games_library_origins_patches_and_xtras(tmp_path):
    make(tmp_path, "Game A/@P2P/Game.A-GROUP/setup.exe", 100)
    make(tmp_path, "Game A/@GitHub/GameA-1.2.zip", 30)
    make(tmp_path, "Game A/@Patches/patch-1.1.exe", 5)
    make(tmp_path, "Game A/@Update/update-1.2.exe", 5)
    make(tmp_path, "Game A/@Xtra/Dox/readme.txt", 1)
    make(tmp_path, "Game A/@Xtra/Maps/map.png", 2)
    make(tmp_path, "Game A/@Xtra/Maps/map2.png", 2)
    (tmp_path / "Empty Game/@P2P").mkdir(parents=True)
    lib = Library("Games", str(tmp_path))

    items = by_title(scan_library(lib))

    assert list(items) == ["Game A"]  # the empty game is skipped
    game = items["Game A"]
    assert game["subcategory"] == "GitHub"  # first main origin, alphabetical
    assert game["fields"]["origins"] == ["GitHub", "P2P"]
    got = {v["label"]: (v["role"], v["file_count"]) for v in game["versions"]}
    assert got == {
        "GitHub: GameA-1.2.zip": ("main", 1),
        "P2P: Game.A-GROUP": ("main", 1),
        "Patches: patch-1.1.exe": ("patch", 1),
        "Update: update-1.2.exe": ("update", 1),
        "Xtra: Dox": ("extra", 1),
        "Xtra: Maps": ("extra", 2),
    }


def test_loose_url_and_html_files_are_links_or_ignored_never_versions(tmp_path):
    def write(rel, text):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    write("Game/@GitHub/Release/game.exe", "x")
    write("Game/@GitHub/Repo page.url", "[InternetShortcut]\nURL=https://github.com/a/b\n")
    write("Game/@GitHub/readme.html", "<html></html>")
    write("Game/@GitHub/old.htm", "<html></html>")
    write("Game/Home.url", "[InternetShortcut]\r\nURL=https://example.com/game\r\n")
    write("Game/Bad.url", "[InternetShortcut]\nURL=javascript:alert(1)\n")
    write("Game/Release/inside.html", "kept: it is part of the release folder")

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert sorted(game["links"]) == ["https://example.com/game", "https://github.com/a/b"]
    assert [v["label"] for v in game["versions"]] == ["GitHub: Release"]


def test_dlc_folder_is_a_role_not_an_origin(tmp_path):
    make(tmp_path, "The Sims 4/@DLC/dlc-ep05.rar", 30)
    make(tmp_path, "The Sims 4/@P2P/Sims4.zip", 100)
    make(tmp_path, "The Sims 4/@Xtra/Crack/a.dll", 1)

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert game["subcategory"] == "P2P"
    assert game["fields"]["origins"] == ["P2P"]
    roles = {v["label"]: v["role"] for v in game["versions"]}
    assert roles == {"DLC: dlc-ep05.rar": "dlc", "P2P: Sims4.zip": "main",
                     "Xtra: Crack": "extra"}


def test_game_with_only_extras_has_no_subcategory(tmp_path):
    make(tmp_path, "Beyond Shadowgate/@Xtra/Dox/manual.pdf")
    make(tmp_path, "Beyond Shadowgate/@Xtra/OST/track1.mp3")

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert game["subcategory"] is None
    assert {v["role"] for v in game["versions"]} == {"extra"}


def test_scene_library_each_release_folder_is_a_version(tmp_path):
    make(tmp_path, "Some Game/Some.Game-CODEX/data.bin", 7)
    make(tmp_path, "Some Game/Some.Game.v1.2-CODEX/data.bin", 9)
    lib = Library("Games (Scene)", str(tmp_path), layout="children", subcategory="Scene")

    (game,) = scan_library(lib)

    assert game["subcategory"] == "Scene"
    assert [v["label"] for v in game["versions"]] == ["Some.Game-CODEX", "Some.Game.v1.2-CODEX"]


def test_missing_library_folder_fails_the_whole_scan(tmp_path):
    good = tmp_path / "good"
    make(good, "G/@GOG/a.exe")
    libs = [Library("Games (GOG)", str(good), bundle=["GOG"]),
            Library("Games", str(tmp_path / "offline-share"))]
    with pytest.raises(ScanError):
        build_snapshot(libs)


def test_scan_result_is_accepted_by_the_server(tmp_path):
    make(tmp_path / "lib", "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    make(tmp_path / "lib", "Game A/@Patches/p.exe", 5)
    make(tmp_path / "lib", "Game A/@P2P/Game.A/setup.exe", 5)
    snapshot = build_snapshot([Library("Games", str(tmp_path / "lib"), bundle=["GOG"])])

    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    r = client.put(f"/api/v1/sources/{sid}/snapshot", json=snapshot,
                   headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 200 and r.json()["added"] == 2
    roles = sorted(x[0] for x in conn.execute("SELECT role FROM versions"))
    assert roles == ["main", "main", "patch"]
    conn.close()
