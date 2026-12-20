import pytest
from fastapi.testclient import TestClient
from helpers import Library, build_snapshot, scan_library

from agents.folder_agent.scanner import ScanError
from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def make(root, rel, size=10):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def by_title(items):
    return {i["title"]: i for i in items}


def test_gog_library_bundles_installer_parts_into_one_release(tmp_path, decide):
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651).exe", 100)
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651)-1.bin", 400)
    make(tmp_path, "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    lib = Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"])

    items = by_title(scan_library(lib))

    zwei = items["Zwei- The Arges Adventure"]
    assert zwei["key"] == "folder:Zwei- The Arges Adventure"
    (v,) = zwei["releases"]
    assert (v["label"], v["folder"], v["size_bytes"], v["file_count"]) == ("GOG (v1.0.10)", "GOG", 500, 2)
    assert "role" not in v  # the server decides
    assert decide(zwei) == {"GOG (v1.0.10)": ("main", None, "GOG")}
    assert v["location"]["path"].endswith("@GOG")
    assert len(items["qomp"]["releases"]) == 1


def test_a_bundle_without_a_clear_version_keeps_the_folder_name(tmp_path):
    make(tmp_path, "Two Games/@GOG/setup_one_game_1.0_(1).exe", 5)
    make(tmp_path, "Two Games/@GOG/setup_other_game_2.0_(2).exe", 5)
    make(tmp_path, "Plain/@GOG/readme.txt", 5)

    items = by_title(scan_library(Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"])))

    assert [r["label"] for r in items["Two Games"]["releases"] + items["Plain"]["releases"]] == ["GOG", "GOG"]


def test_games_library_origins_patches_and_xtras(tmp_path, decide):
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
    got = {v["label"]: (v["folder"], v["file_count"]) for v in game["releases"]}
    assert got == {"GameA-1.2.zip": ("GitHub", 1), "Game.A-GROUP": ("P2P", 1), "patch-1.1.exe": ("Patches", 1),
                   "update-1.2.exe": ("Update", 1), "Dox": ("Xtra", 1), "Maps": ("Xtra", 2)}
    assert decide(game) == {
        "GameA-1.2.zip": ("main", None, "GitHub"),
        "Game.A-GROUP": ("main", None, "P2P"),
        "patch-1.1.exe": ("extra", "patch", None),
        "update-1.2.exe": ("update", None, None),
        "Dox": ("extra", "doc", None),
        "Maps": ("extra", "maps", None),
    }


def test_loose_link_files_are_never_releases(tmp_path):
    make(tmp_path, "Game/@GitHub/Release/game.exe")
    make(tmp_path, "Game/@GitHub/Release/docs.html")  # inside a folder: part of the release
    make(tmp_path, "Game/@GitHub/Repo page.url")
    make(tmp_path, "Game/@GitHub/readme.html")
    make(tmp_path, "Game/@GitHub/old.htm")
    make(tmp_path, "Game/Home.url")

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert [v["label"] for v in game["releases"]] == ["Release"]
    assert game["releases"][0]["file_count"] == 2


def test_releases_say_whether_they_are_folders(tmp_path):
    make(tmp_path, "Game/@P2P/Game.7z")
    make(tmp_path, "Game/@Xtra/Crack/a.dll")

    (game,) = scan_library(Library("Games", str(tmp_path)))

    is_dir = {v["label"]: v["location"]["is_dir"] for v in game["releases"]}
    assert is_dir == {"Game.7z": False, "Crack": True}


def test_dlc_folder_is_a_role_not_an_origin(tmp_path, decide):
    make(tmp_path, "The Sims 4/@DLC/dlc-ep05.rar", 30)
    make(tmp_path, "The Sims 4/@P2P/Sims4.zip", 100)
    make(tmp_path, "The Sims 4/@Xtra/Crack/a.dll", 1)

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert decide(game) == {"dlc-ep05.rar": ("dlc", None, None), "Sims4.zip": ("main", None, "P2P"),
                            "Crack": ("extra", "crack", None)}


def test_game_with_only_extras_has_no_origin(tmp_path, decide):
    make(tmp_path, "Beyond Shadowgate/@Xtra/Dox/manual.pdf")
    make(tmp_path, "Beyond Shadowgate/@Xtra/OST/track1.mp3")

    (game,) = scan_library(Library("Games", str(tmp_path)))

    assert set(decide(game).values()) == {("extra", "doc", None), ("extra", "ost", None)}


def test_scene_library_each_release_folder_is_a_release(tmp_path):
    make(tmp_path, "Some Game/Some.Game-CODEX/data.bin", 7)
    make(tmp_path, "Some Game/Some.Game.v1.2-CODEX/data.bin", 9)
    lib = Library("Games (Scene)", str(tmp_path), layout="release-folders", origin="Scene")

    (game,) = scan_library(lib)

    assert [(v["label"], v["origin"], v["folder"]) for v in game["releases"]] == [
        ("Some.Game-CODEX", "Scene", None), ("Some.Game.v1.2-CODEX", "Scene", None)]


def test_both_game_layouts_are_read_alike(tmp_path, decide):
    # A Scene game may keep extras in @Xtra next to its release folders.
    make(tmp_path / "scene", "Some Game/Some.Game-CODEX/data.bin")
    make(tmp_path / "scene", "Some Game/@Xtra/Dox/manual.pdf")
    # A folder without @ in another library is misplaced, but still scanned (with the library's origin).
    make(tmp_path / "p2p", "Steam/Client (Steam)/setup.exe")
    make(tmp_path / "p2p", "Paprium/Release/game.exe")
    make(tmp_path / "p2p", "Paprium/@P2P/game.7z")

    (scene,) = scan_library(Library("Games (Scene)", str(tmp_path / "scene"), layout="release-folders", origin="Scene"))
    p2p = by_title(scan_library(Library("Games", str(tmp_path / "p2p"))))

    assert decide(scene) == {"Some.Game-CODEX": ("main", None, "Scene"), "Dox": ("extra", "doc", "Scene")}
    assert decide(p2p["Steam"]) == {"Client (Steam)": ("main", None, "Games")}
    assert decide(p2p["Paprium"]) == {"Release": ("main", None, "Games"), "game.7z": ("main", None, "P2P")}


def test_scene_library_without_an_origin_uses_its_name(tmp_path):
    make(tmp_path, "Some Game/Some.Game-CODEX/data.bin", 7)
    (game,) = scan_library(Library("Games (Scene)", str(tmp_path), layout="release-folders"))
    assert game["releases"][0]["origin"] == "Games (Scene)"


def test_a_missing_library_folder_fails_the_scan(tmp_path):
    with pytest.raises(ScanError, match="not found"):
        build_snapshot(Library("Games", str(tmp_path / "offline-share")))


def test_scan_result_is_accepted_by_the_server(tmp_path):
    make(tmp_path / "lib", "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    make(tmp_path / "lib", "Game A/@Patches/p.exe", 5)
    make(tmp_path / "lib", "Game A/@P2P/Game.A/setup.exe", 5)
    snapshot = build_snapshot(Library("Games", str(tmp_path / "lib"), bundle=["GOG"]))

    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    r = client.put(f"/api/v1/sources/{sid}/snapshot", json=snapshot,
                   headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 200 and r.json()["added"] == 2
    roles = sorted(tuple(x) for x in conn.execute("SELECT role, COALESCE(tag, '') FROM releases"))
    assert roles == [("extra", "patch"), ("main", ""), ("main", "")]
    conn.close()


def test_renaming_a_library_is_no_news(tmp_path):
    make(tmp_path / "lib", "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    try:
        sid, token = create_source(conn, "folder", "Games (GOG)")
        for name in ("Games (GOG)", "GOG games"):  # the first scan is the baseline, then the config renames it
            r = client.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {token}"},
                           json=build_snapshot(Library(name, str(tmp_path / "lib"), bundle=["GOG"])))
            assert r.status_code == 200
        assert r.json()["added"] == 0 and r.json()["marked_missing"] == 0
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()


def test_read_token_prefers_the_file_then_the_environment(tmp_path, monkeypatch):
    import json

    from agents.folder_agent.__main__ import read_token

    creds = tmp_path / "c.json"
    creds.write_text(json.dumps({"agent_id": 1, "token": "abc"}))
    monkeypatch.setenv("HOARD_AGENT_TOKEN", "env-token")
    assert read_token(str(creds)) == "abc"
    assert read_token(None) == "env-token"
    creds.write_text(json.dumps({"agent_id": 1}))
    with pytest.raises(RuntimeError, match="restart the server"):
        read_token(str(creds))
    monkeypatch.delenv("HOARD_AGENT_TOKEN")
    with pytest.raises(RuntimeError, match="HOARD_AGENT_TOKEN"):
        read_token(None)


class Served:
    """The agent's requests.get/put/post answered by a test server (an httpx answer has no .ok, so it gets one)."""

    def __init__(self, client, monkeypatch):
        import requests

        self.client, self.calls = client, []
        for verb in ("get", "put", "post"):
            monkeypatch.setattr(requests, verb, self._call(verb))

    def _call(self, verb):
        import requests

        def call(url, headers=None, json=None, data=None, timeout=None):
            self.calls.append((verb, url.removeprefix("http://hoard")))
            kwargs = {"json": json} if json is not None else {"content": data} if data is not None else {}
            answer = getattr(self.client, verb)(url.removeprefix("http://hoard"), headers=headers, **kwargs)
            answer.ok = answer.is_success

            def raise_for_status():
                if not answer.is_success:
                    raise requests.HTTPError(f"{answer.status_code} {answer.text}")

            answer.raise_for_status = raise_for_status
            return answer
        return call


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server with a folder agent (its token in the credentials file) and the agent's requests going to it."""
    from hoard.admin import FOLDER_AGENT, ensure_agent

    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    creds = tmp_path / "folder-agent.json"
    ensure_agent(conn, *FOLDER_AGENT, creds)
    from agents.folder_agent.__main__ import Agent, read_token

    agent = Agent("http://hoard", read_token(str(creds)))
    try:
        yield {"client": client, "conn": conn, "agent": agent, "served": Served(client, monkeypatch)}
    finally:
        conn.close()


def add_place(client, **fields):
    r = client.post("/admin/places", data={"action": "add", **fields}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r


def test_the_agent_scans_the_places_set_on_the_admin_page(tmp_path, server):
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "disk1/Game A/@GOG/setup.exe", 100)
    make(tmp_path, "disk2/Game B/Game.B.v2-GRP/setup.exe", 100)
    make(tmp_path, "disk2/Game B/setup_b.exe", 100)
    client, conn = server["client"], server["conn"]
    # One library spread over two disks; the second holds release folders (the Scene layout).
    add_place(client, library="Games (GOG)", path=str(tmp_path / "disk1"), layout="group-folders", origin="GOG",
              bundle="@GOG")
    add_place(client, library="Games (GOG)", path=str(tmp_path / "disk2"), layout="release-folders", origin="GOG")

    assert run_once(server["agent"]) is True
    puts = [url for verb, url in server["served"].calls if verb == "put"]
    assert puts == ["/api/v1/sources/1/tree", "/api/v1/sources/2/tree"]
    rows = conn.execute("SELECT s.label, i.title, r.label AS release, r.origin FROM releases r"
                        " JOIN items i ON i.id = r.item_id JOIN sources s ON s.id = i.source_id").fetchall()
    # @GOG is read whole (its name is the release); in disk2 a release folder is a release, a loose file a note.
    assert sorted(tuple(r) for r in rows) == [("Games (GOG)", "Game A", "GOG", "GOG"),
                                              ("Games (GOG)", "Game B", "Game.B.v2-GRP", "GOG")]
    notes = conn.execute("SELECT path, kind FROM notes WHERE source_id = 2").fetchall()
    assert [tuple(n) for n in notes] == [("Game B/setup_b.exe", "loose-file")]


def test_the_agent_says_so_when_there_is_nothing_to_scan(server, capsys):
    from agents.folder_agent.__main__ import run_once

    assert run_once(server["agent"]) is True
    assert "No places to scan yet" in capsys.readouterr().out


@pytest.mark.usefixtures("folders_exist")
def test_another_agent_s_token_gets_no_places_and_cannot_send(server):
    from hoard.admin import create_source

    client = server["client"]
    add_place(client, library="Games", path="/srv/Games", layout="group-folders")
    other, token = create_source(server["conn"], "gog", "GOG")
    r = client.get("/api/v1/agents/me/places", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["places"] == []
    snap = {"generated_at": "2026-12-05T00:00:00Z", "items": [], "allow_empty": True}
    r = client.put("/api/v1/sources/1/snapshot", json=snap, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    r = client.put(f"/api/v1/sources/{other}/snapshot", json=snap, headers=server["agent"].headers())
    assert r.status_code == 403
    assert client.get("/api/v1/agents/me/places", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_run_once_reports_a_failed_round_when_the_server_is_unreachable(monkeypatch, capsys):
    import requests

    from agents.folder_agent.__main__ import Agent, run_once

    def refuse(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", refuse)
    assert run_once(Agent("http://x", "tok")) is False
    assert "Could not ask the server for the places: down" in capsys.readouterr().err


def test_stat_uses_statx_where_it_answers_and_lstat_otherwise(tmp_path, monkeypatch):
    import os

    from agents.folder_agent import scanner

    folder = tmp_path / "Game"
    folder.mkdir()
    monkeypatch.setattr(scanner, "_statx", lambda p: (5, 1700000000.0, 1700000000.5))
    assert scanner._stat(str(folder)) == (5, 1700000000.0, 1700000000.5)

    # Without statx (other platforms) os.lstat answers; an st_birthtime is used when the platform has one.
    real = os.lstat(folder)
    monkeypatch.setattr(scanner, "_statx", lambda p: None)
    monkeypatch.setattr(scanner.os, "lstat", lambda p: os.stat_result(tuple(real)))
    assert scanner._stat(str(folder))[2] is None


def test_statx_is_none_or_plausible(tmp_path):
    import os
    import sys
    import time

    from agents.folder_agent import scanner

    (tmp_path / "f").write_text("xyz")
    found = scanner._statx(str(tmp_path / "f"))
    if not sys.platform.startswith("linux"):
        assert found is None
    else:
        assert found is not None
        size, modified, born = found
        assert size == 3 and abs(modified - os.lstat(tmp_path / "f").st_mtime) < 0.01
        # Not every filesystem stores a birth time (tmpfs often does not).
        assert born is None or abs(time.time() - born) < 3600


def _hang_on(monkeypatch, name):
    """Make os.scandir block on any path containing `name` until the returned event is set."""
    import threading

    from agents.folder_agent import scanner

    release = threading.Event()
    real = scanner.os.scandir

    def scandir(path):
        if name in str(path):
            release.wait(10)
        return real(path)

    monkeypatch.setattr(scanner.os, "scandir", scandir)
    return release


def test_a_hanging_share_fails_the_scan_and_later_rounds_wait_for_it(tmp_path, monkeypatch):
    from agents.folder_agent import scanner

    make(tmp_path, "Slow/Game B/@P2P/setup.exe")
    place = scanner.Place(1, "Slow", str(tmp_path / "Slow"), 3)
    release = _hang_on(monkeypatch, "Slow")
    try:
        with pytest.raises(ScanError, match="No answer .* while reading .*Slow"):
            scanner.watched_tree(place, stall_seconds=0.3)
        # The stuck read cannot be cancelled: the next round refuses to start another one.
        with pytest.raises(ScanError, match="still stuck"):
            scanner.watched_tree(place, stall_seconds=0.3)
    finally:
        release.set()
    stuck, path = scanner._stuck[place.path]
    assert "Slow" in path
    stuck.join(5)
    # Once the share answers again, scanning works as before.
    body = scanner.watched_tree(place, stall_seconds=5)
    assert [f["name"] for f in body["tree"]["folders"]] == ["Game B"]


def test_a_slow_but_moving_scan_is_not_a_hang(tmp_path, monkeypatch):
    from agents.folder_agent import scanner

    for n in range(6):
        make(tmp_path, f"Game {n}/@P2P/setup.exe")
    real = scanner.os.scandir

    def slow(path):
        import time
        time.sleep(0.1)
        return real(path)

    monkeypatch.setattr(scanner.os, "scandir", slow)
    # Each read takes a third of the limit, the whole scan much longer than it.
    body = scanner.watched_tree(scanner.Place(1, "Games", str(tmp_path), 3), stall_seconds=0.3)
    assert len(body["tree"]["folders"]) == 6


def test_scan_errors_come_through_the_watchdog(tmp_path):
    from agents.folder_agent import scanner

    with pytest.raises(ScanError, match="not found"):
        scanner.watched_tree(scanner.Place(1, "Gone", str(tmp_path / "gone")), stall_seconds=5)


def test_the_loop_scans_only_what_the_server_asks_for(monkeypatch, capsys):
    from agents.folder_agent import __main__ as agent

    a, b = Library("Games", "/a"), Library("Games", "/b")
    scanned, waits = [], []
    asks = iter([[], [(b, "due")], [], [(a, "asked"), (b, "due")]])

    def asked(me):
        try:
            return next(asks)
        except StopIteration:
            raise KeyboardInterrupt from None

    monkeypatch.setattr(agent, "run_once", lambda me: pytest.fail("the loop never scans everything by itself"))
    monkeypatch.setattr(agent, "run_place", lambda me, lib: scanned.append((lib.path, len(waits))) or True)
    monkeypatch.setattr(agent, "asked_places", asked)
    with pytest.raises(KeyboardInterrupt):
        agent.run_forever(agent.Agent("http://x", "t"), sleep=waits.append)
    # Nothing at start; each heartbeat round scans what its answers named, then waits half a minute.
    assert scanned == [("/b", 1), ("/a", 3), ("/b", 3)]
    assert waits == [agent.POLL_SECONDS] * 4
    out = capsys.readouterr().out
    assert "[/b] Scanning: its interval is up" in out and "[/a] Scanning: asked on the Admin page" in out


@pytest.mark.usefixtures("folders_exist")
def test_asked_places_reads_each_heartbeat_and_stays_quiet_on_errors(server, monkeypatch, capsys):
    import requests

    from agents.folder_agent.__main__ import Agent, asked_places

    client = server["client"]
    for path in ("/a", "/b", "/c"):
        add_place(client, library="Games", path=path, layout="group-folders")
    # Adding a place asks for its first scan; the first heartbeats take those requests.
    assert [(lib.path, why) for lib, why in asked_places(server["agent"])] == [
        ("/a", "asked"), ("/b", "asked"), ("/c", "asked")]
    assert asked_places(server["agent"]) == []
    client.post("/admin/rescan", data={"source": "2"})
    real = requests.post

    def flaky(url, headers=None, timeout=None):
        if url.endswith("/3/heartbeat"):
            raise requests.ConnectionError("server restarting")
        return real(url, headers=headers, timeout=timeout)

    monkeypatch.setattr(requests, "post", flaky)
    assert [lib.path for lib, _ in asked_places(server["agent"])] == ["/b"]
    assert capsys.readouterr().err == ""
    assert asked_places(Agent("http://hoard", "wrong token")) == []
    assert asked_places(Agent("http://hoard", "t", dry_run=True)) == []


def test_a_hanging_library_fails_only_its_own_source(tmp_path, server, monkeypatch, capsys):
    from agents.folder_agent import scanner
    from agents.folder_agent.__main__ import Agent, run_once

    make(tmp_path, "Games/Game A/@P2P/setup.exe")
    make(tmp_path, "Slow/Game B/@P2P/setup.exe")
    add_place(server["client"], library="Slow", path=str(tmp_path / "Slow"), layout="group-folders")
    add_place(server["client"], library="Games", path=str(tmp_path / "Games"), layout="group-folders")
    agent = Agent("http://hoard", server["agent"].token, stall_seconds=0.3)
    puts = server["served"].calls
    release = _hang_on(monkeypatch, "Slow")
    try:
        assert run_once(agent) is False
        assert [url for verb, url in puts if verb == "put"] == ["/api/v1/sources/2/tree"]
        assert "Slow] Scan failed, nothing sent: No answer" in capsys.readouterr().err
        # While Slow's read is stuck, its next round fails at once and Games still goes out.
        assert run_once(agent) is False
        assert [url for verb, url in puts if verb == "put"] == ["/api/v1/sources/2/tree"] * 2
        assert "Slow] Scan failed, nothing sent: The previous scan is still stuck" in capsys.readouterr().err
    finally:
        release.set()
        scanner._stuck.pop(str(tmp_path / "Slow"))[0].join(5)


def test_the_scan_notes_empty_folders_and_stray_files(tmp_path):
    make(tmp_path, "Game/@P2P/g.exe")
    make(tmp_path, "Game/notes.txt")
    make(tmp_path, "Game/Home.url")  # a link file is fine
    make(tmp_path, "Game/desktop.ini")
    (tmp_path / "Game/@Update").mkdir()
    (tmp_path / "Nothing").mkdir()
    make(tmp_path, "stray.zip")

    snapshot = build_snapshot(Library("Games", str(tmp_path)))

    assert sorted((n["path"], n["kind"]) for n in snapshot["notes"]) == [
        ("Game/@Update", "empty"), ("Game/notes.txt", "loose-file"), ("Nothing", "empty"), ("stray.zip", "loose-file")]


def test_the_scan_notes_folders_it_skips_for_holding_no_files(tmp_path):
    make(tmp_path, "Game/@P2P/g.exe")
    (tmp_path / "Game/@Xtra/Setup Video/sub").mkdir(parents=True)
    (tmp_path / "Game/Old release/sub").mkdir(parents=True)
    (tmp_path / "Bundled/@GOG/parts").mkdir(parents=True)

    snapshot = build_snapshot(Library("Games", str(tmp_path), bundle=["GOG"]))

    assert sorted(n["path"] for n in snapshot["notes"]) == [
        "Bundled/@GOG", "Game/@Xtra/Setup Video", "Game/Old release"]
    assert [i["title"] for i in snapshot["items"]] == ["Game"]


def test_new_settings_are_previewed_on_the_last_scan_then_applied_without_a_rescan(tmp_path, server):
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "lib/Game A/@GOG/setup.exe", 100)
    make(tmp_path, "lib/Game A/@GOG/setup-1.bin", 100)
    make(tmp_path, "lib/Game B/@P2P/Game.B.v1/game.exe", 100)
    client, conn = server["client"], server["conn"]
    path = str(tmp_path / "lib")
    add_place(client, library="Games", path=path, layout="group-folders")
    assert run_once(server["agent"]) is True
    assert conn.execute("SELECT COUNT(*) FROM trees").fetchone()[0] == 1
    fields = {"action": "edit", "id": "1", "library": "Games", "path": path, "layout": "group-folders", "origin": ""}

    # Reading @GOG whole: its two files become one release. The preview says so and saves nothing.
    page = client.post("/admin/places/preview", data={**fields, "bundle": "GOG"}).text
    assert "Games 2 &rarr; 2" in page and "releases 3 &rarr; 2" in page and "Releases that would change" in page
    assert "setup-1.bin" in page and conn.execute("SELECT bundle FROM sources").fetchone()[0] == "[]"
    # Unchanged settings change nothing; a layout that needs a deeper scan, or a new folder, cannot be previewed.
    assert "Nothing would change." in client.post("/admin/places/preview", data=fields).text
    assert "not list folders deep enough" in client.post("/admin/places/preview",
                                                         data={**fields, "layout": "shows"}).text
    other = tmp_path / "other"
    other.mkdir()
    assert "no scan of it to preview yet" in client.post("/admin/places/preview",
                                                         data={**fields, "path": str(other)}).text

    # Saving applies it to the kept tree at once: no rescan asked, no news, and the last scan keeps its time; a
    # rescan the agent is running stays on the page.
    conn.execute("DELETE FROM rescans")
    conn.execute("UPDATE sources SET last_snapshot_at = '2026-12-01T10:00:00Z'")
    conn.execute("INSERT INTO rescans VALUES (1, '2026-12-01T10:00:00Z', '2026-12-01T10:00:20Z')")
    conn.commit()
    r = client.post("/admin/places", data={**fields, "bundle": "GOG"}, follow_redirects=False)
    assert r.headers["location"] == "/admin?done=reread#libraries"
    labels = sorted(row[0] for row in conn.execute("SELECT label FROM releases"))
    assert labels == ["GOG", "Game.B.v1"]
    assert [r[0] for r in conn.execute("SELECT taken_at FROM rescans")] == ["2026-12-01T10:00:20Z"]
    assert conn.execute("SELECT last_snapshot_at FROM sources").fetchone()[0] == "2026-12-01T10:00:00Z"
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    # A new folder drops the kept tree and asks the agent for a scan instead.
    r = client.post("/admin/places", data={**fields, "bundle": "GOG", "path": str(other)}, follow_redirects=False)
    assert r.headers["location"] == "/admin?done=rescan#libraries"
    assert conn.execute("SELECT COUNT(*) FROM trees").fetchone()[0] == 0
    assert conn.execute("SELECT last_snapshot_at FROM sources").fetchone()[0] is None  # that scan is a baseline
    assert [r[0] for r in conn.execute("SELECT taken_at FROM rescans")] == [None]


def test_the_tree_endpoint_refuses_what_it_cannot_read(tmp_path, server):
    import gzip
    import json

    client = server["client"]
    make(tmp_path, "lib/Game A/@P2P/setup.exe", 100)
    add_place(client, library="Games", path=str(tmp_path / "lib"), layout="shows")
    headers = {"Authorization": f"Bearer {server['agent'].token}"}
    tree = {"name": "lib", "created": None, "folders": [], "files": []}

    def put(body, gz=False):
        data = json.dumps(body).encode()
        extra = {"Content-Encoding": "gzip"} if gz else {}
        return client.put("/api/v1/sources/1/tree", content=gzip.compress(data) if gz else data,
                          headers={**headers, **extra})

    # The shows layout needs everything listed; a tree cut at 3 levels is refused, as is an empty one.
    assert "needs folders listed" in put({"generated_at": "2026-12-05T00:00:00Z", "depth": 3, "tree": tree}).text
    assert put({"generated_at": "2026-12-05T00:00:00Z", "depth": None, "tree": tree}, gz=True).status_code == 422
    assert put({"tree": tree}).status_code == 422
    assert client.put("/api/v1/sources/1/tree", content=b"not gzip", headers={**headers, "Content-Encoding": "gzip"}
                      ).status_code == 422


def test_a_movies_layouts_video_types_are_edited_and_applied_at_once(tmp_path, server):
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "movies/Old (1990) {tmdb-1}/Old (1990) [DVD - 576p].divx", 100)
    client, conn = server["client"], server["conn"]
    add_place(client, library="Movies", path=str(tmp_path / "movies"), layout="movies")
    assert run_once(server["agent"]) is True
    assert conn.execute("SELECT label FROM releases").fetchone()[0] == "Movie"
    page = client.get("/admin/layouts?edit=movies").text
    assert 'name="videos"' in page and ".mkv .mp4" in page and "videos: .mkv" in page

    scanned = conn.execute("SELECT last_snapshot_at FROM sources").fetchone()[0]
    form = {"old": "movies", "name": "movies", "about": "", "videos": "mkv divx"}
    assert "error" not in client.post("/admin/layouts/preview", data=form).text.lower()
    assert "Give at least one" in client.post("/admin/layouts/apply", data={**form, "videos": " "}).text
    conn.execute("DELETE FROM rescans")
    conn.commit()
    r = client.post("/admin/layouts/apply", data=form, follow_redirects=False)
    assert r.headers["location"] == "/admin/layouts?done=saved"
    assert conn.execute("SELECT videos FROM layouts WHERE name = 'movies'").fetchone()[0] == ".mkv .divx"
    # Applied to the kept tree at once: no rescan, no news.
    assert conn.execute("SELECT label FROM releases").fetchone()[0] == "DVD 576p"
    assert conn.execute("SELECT last_snapshot_at FROM sources").fetchone()[0] == scanned
    assert conn.execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_a_layout_is_edited_previewed_and_applied_to_every_place_that_uses_it(tmp_path, server):
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "lib/Game A/@P2P/Game.A.v1/game.exe", 100)
    make(tmp_path, "lib/Game A/setup.exe", 100)
    client, conn = server["client"], server["conn"]
    add_place(client, library="Games", path=str(tmp_path / "lib"), layout="group-folders")
    assert run_once(server["agent"]) is True
    page = client.get("/admin/layouts").text
    assert "group-folders" in page and "release-folders" in page and "{game}/{folder}" in page and "Games" in page

    # A pattern for files straight in a game folder: the preview shows the installer becoming a release.
    form = {"old": "group-folders", "name": "group-folders", "about": "",
            "pattern_0": "{game}/@{group}/{release}", "mode_0": "expected",
            "pattern_1": "{game}/{folder}", "mode_1": "misplaced", "pattern_2": "{game}/{file}", "mode_2": "expected"}
    page = client.post("/admin/layouts/preview", data=form).text
    assert "releases 1 &rarr; 2" in page and "setup.exe" in page
    assert conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 1
    # Saving under a new name renames it for the place and applies the patterns to the kept tree: no rescan, no news.
    conn.execute("DELETE FROM rescans")
    conn.commit()
    r = client.post("/admin/layouts/apply", data={**form, "name": "mine"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/layouts?done=saved"
    assert conn.execute("SELECT layout FROM sources").fetchone()[0] == "mine"
    assert sorted(row[0] for row in conn.execute("SELECT label FROM releases")) == ["Game.A.v1", "setup.exe"]
    assert conn.execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    # The Folder check reads each pattern's mark: the installer is expected now, an @ folder no longer is.
    page = client.get("/admin/folders").text
    assert "Game A/setup.exe" not in page
    client.post("/admin/layouts/apply", data={**form, "old": "mine", "name": "mine", "mode_0": "misplaced"})
    page = client.get("/admin/folders").text
    assert "Group folder the layout does not expect" in page and "Game A/@P2P" in page
    # The agent is told how deep the patterns need; a layout in use cannot be deleted, an unused one can.
    headers = {"Authorization": f"Bearer {server['agent'].token}"}
    places = client.get("/api/v1/agents/me/places", headers=headers).json()["places"]
    assert [(p["layout"], p["depth"]) for p in places] == [("mine", 3)]
    assert "is used by a place" in client.post("/admin/layouts/delete", data={"name": "mine"}).text
    assert client.post("/admin/layouts/delete", data={"name": "release-folders"}, follow_redirects=False).status_code == 303
    assert "release-folders" not in [r[0] for r in conn.execute("SELECT name FROM layouts")]


def test_misplaced_advice_and_anything_else_reach_the_folder_check(tmp_path, server):
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "lib/Game A/@P2P/Game.A.v1/game.exe", 100)
    make(tmp_path, "lib/Game A/Extras/readme.txt", 10)
    client, conn = server["client"], server["conn"]
    add_place(client, library="Games", path=str(tmp_path / "lib"), layout="group-folders")
    assert run_once(server["agent"]) is True
    # Nothing takes the Extras folder: anything else (misplaced by default) still reads it, and the check reports it.
    form = {"old": "group-folders", "name": "group-folders", "pattern_0": "{game}/@{group}/{release}",
            "mode_0": "expected", "rest": "misplaced"}
    client.post("/admin/layouts/apply", data=form)
    assert "Game A/Extras" in client.get("/admin/folders").text
    # A pattern for it with advice: the advice is the finding's text, {name} the folder.
    client.post("/admin/layouts/apply", data={**form, "pattern_1": "{game}/{folder}", "mode_1": "misplaced",
                                              "advice_1": "put {name} in an @ folder"})
    page = client.get("/admin/folders").text
    assert "put Extras in an @ folder" in page
    # Ignore skips it without a word.
    client.post("/admin/layouts/apply", data={**form, "rest": "ignore"})
    assert "Game A/Extras" not in client.get("/admin/folders").text
    assert [r[0] for r in conn.execute("SELECT label FROM releases")] == ["Game.A.v1"]
    assert "Anything else is either" in client.post("/admin/layouts/apply", data={**form, "rest": "x"}).text
    assert "Expected, Misplaced or Ignore" in client.post(
        "/admin/layouts/apply", data={**form, "pattern_1": "{game}/{folder}", "mode_1": "bogus"}).text


def test_the_layout_form_refuses_bad_patterns_and_names(server):
    client = server["client"]
    form = {"name": "x", "pattern_0": "{title}/{release}"}
    assert "Not a game pattern" in client.post("/admin/layouts/apply", data=form).text
    assert "at least one pattern" in client.post("/admin/layouts/apply", data={"name": "x"}).text
    assert "already a layout called" in client.post("/admin/layouts/apply",
                                                    data={"name": "movies", "pattern_0": "{game}/{file}"}).text
    r = client.post("/admin/layouts/apply", data={"name": "flat", "pattern_0": "{game}/{file}", "mode_0": "expected"},
                    follow_redirects=False)
    assert r.headers["location"] == "/admin/layouts?done=added"
    from hoard import layouts

    flat = layouts.get(server["conn"], "flat")
    assert flat is not None and flat.depth == 2
    # Movies and shows keep their built-in reading: only the name and note change.
    client.post("/admin/layouts/apply", data={"old": "movies", "name": "films", "about": "mine",
                                              "pattern_0": "{game}/{file}"})
    films = layouts.get(server["conn"], "films")
    assert films is not None
    assert (films.kind, films.patterns, films.about) == ("movies", (("{title} ({year}) {catalog-ID}", "expected", ""),), "mine")


def test_a_gog_folder_with_dlc_installers_is_split_into_releases(tmp_path, decide):
    base = "Against the Storm/@GOG/"
    for name, size in [("setup_against_the_storm_1.11_(1).exe", 100), ("setup_against_the_storm_1.11_(1)-1.bin", 400),
                       ("setup_against_the_storm_-_nightwatchers_1.11_(1).exe", 10),
                       ("setup_against_the_storm_-_nightwatchers_1.11_(1).exe.md5", 1), ("readme.txt", 2)]:
        make(tmp_path, base + name, size)

    items = by_title(scan_library(Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"])))

    game, dlc = items["Against the Storm"]["releases"]
    assert (game["label"], game["size_bytes"], game["file_count"]) == ("GOG (v1.11)", 502, 3)
    assert (dlc["label"], dlc["role"], dlc["size_bytes"], dlc["file_count"]) == ("Nightwatchers (v1.11)", "dlc", 11, 2)
    assert dlc["location"]["only"] == ["setup_against_the_storm_-_nightwatchers_1.11_(1).exe",
                                       "setup_against_the_storm_-_nightwatchers_1.11_(1).exe.md5"]
    assert dlc["location"]["path"] == game["location"]["path"] and dlc["folder"] == "GOG"
    assert decide(items["Against the Storm"])["Nightwatchers (v1.11)"][0] == "dlc"


def test_an_unclear_gog_folder_stays_one_release_with_a_note(tmp_path):
    make(tmp_path, "Two/@GOG/setup_one_1.0_(1).exe", 5)
    make(tmp_path, "Two/@GOG/setup_other_2.0_(2).exe", 5)
    make(tmp_path, "NoVersion/@GOG/setup_inside_10_(16955).exe", 5)
    found = []
    scan_library(Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"]), found)
    notes = {(n["path"], n["kind"]) for n in found}

    assert notes == {("Two/@GOG", "gog-unclear"), ("NoVersion/@GOG", "gog-version")}
