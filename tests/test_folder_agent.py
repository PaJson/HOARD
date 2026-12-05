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


def test_gog_library_bundles_installer_parts_into_one_release(tmp_path, decide):
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651).exe", 100)
    make(tmp_path, "Zwei- The Arges Adventure/@GOG/setup_zwei_1.0.10_(18651)-1.bin", 400)
    make(tmp_path, "qomp/@GOG/setup_qomp_1.0_(60610).exe", 50)
    lib = Library("Games (GOG)", str(tmp_path), origin="GOG", bundle=["GOG"])

    items = by_title(scan_library(lib))

    zwei = items["Zwei- The Arges Adventure"]
    assert zwei["key"] == "folder:Zwei- The Arges Adventure"
    (v,) = zwei["releases"]
    assert (v["label"], v["folder"], v["size_bytes"], v["file_count"]) == ("GOG", "GOG", 500, 2)
    assert "role" not in v  # the server decides
    assert decide(zwei) == {"GOG": ("main", None, "GOG")}
    assert v["location"]["path"].endswith("@GOG")
    assert len(items["qomp"]["releases"]) == 1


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
    lib = Library("Games (Scene)", str(tmp_path), layout="children", origin="Scene")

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

    (scene,) = scan_library(Library("Games (Scene)", str(tmp_path / "scene"), layout="children", origin="Scene"))
    p2p = by_title(scan_library(Library("Games", str(tmp_path / "p2p"))))

    assert decide(scene) == {"Some.Game-CODEX": ("main", None, "Scene"), "Dox": ("extra", "doc", "Scene")}
    assert decide(p2p["Steam"]) == {"Client (Steam)": ("main", None, "Games")}
    assert decide(p2p["Paprium"]) == {"Release": ("main", None, "Games"), "game.7z": ("main", None, "P2P")}


def test_scene_library_without_an_origin_uses_its_name(tmp_path):
    make(tmp_path, "Some Game/Some.Game-CODEX/data.bin", 7)
    (game,) = scan_library(Library("Games (Scene)", str(tmp_path), layout="children"))
    assert game["releases"][0]["origin"] == "Games (Scene)"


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
                           json=build_snapshot([Library(name, str(tmp_path / "lib"), bundle=["GOG"])]))
            assert r.status_code == 200
        assert r.json()["added"] == 0 and r.json()["marked_missing"] == 0
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()


def test_blocks_sharing_one_snapshot_keep_the_library_in_the_key(tmp_path):
    make(tmp_path / "a", "Same Game/@P2P/setup.exe")
    make(tmp_path / "b", "Same Game/@GOG/setup.exe")
    snapshot = build_snapshot([Library("Games", str(tmp_path / "a")), Library("Games (GOG)", str(tmp_path / "b"))])
    assert sorted(i["key"] for i in snapshot["items"]) == ["folder:Games (GOG)/Same Game", "folder:Games/Same Game"]


def test_read_credentials_prefers_the_file_then_the_environment(tmp_path, monkeypatch):
    import json

    from agents.folder_agent.__main__ import read_credentials

    creds = tmp_path / "c.json"
    creds.write_text(json.dumps({"sources": {"/srv/Games": {"source_id": 3, "token": "abc"}}}))
    assert read_credentials(str(creds), {"source_id": 1}, "/srv/Games") == (3, "abc")
    with pytest.raises(RuntimeError, match="restart the server"):
        read_credentials(str(creds), {"source_id": 1}, "/srv/Movies")

    monkeypatch.setenv("HOARD_AGENT_TOKEN", "env-token")
    assert read_credentials(None, {"source_id": 1}) == (1, "env-token")

    monkeypatch.delenv("HOARD_AGENT_TOKEN")
    with pytest.raises(RuntimeError):
        read_credentials(None, {"source_id": 1})


def test_run_once_sends_the_snapshot_with_the_credentials(tmp_path, monkeypatch):
    import argparse
    import json

    import requests

    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "disk1/Game A/@GOG/setup.exe", 100)
    make(tmp_path, "disk2/Game B/@GOG/setup.exe", 100)
    creds = tmp_path / "c.json"
    creds.write_text(json.dumps({"sources": {str(tmp_path / "disk1"): {"source_id": 5, "token": "tok"},
                                             str(tmp_path / "disk2"): {"source_id": 6, "token": "tok6"}}}))
    sent = []

    class Reply:
        ok, status_code, text = True, 200, "{}"

    def fake_put(url, json, headers, timeout):
        sent.append({"url": url, "headers": headers, "items": [i["title"] for i in json["items"]]})
        return Reply()

    monkeypatch.setattr(requests, "put", fake_put)
    monkeypatch.setenv("HOARD_SERVER_URL", "http://hoard:8000/")
    args = argparse.Namespace(dry_run=False, json=False, credentials=str(creds))
    # One library spread over two disks: each disk is sent on its own.
    libs = [Library("Games (GOG)", str(tmp_path / "disk1")), Library("Games (GOG)", str(tmp_path / "disk2"))]

    assert run_once({"server_url": "http://ignored"}, libs, args) is True
    assert sent == [{"url": "http://hoard:8000/api/v1/sources/5/snapshot",
                     "headers": {"Authorization": "Bearer tok"}, "items": ["Game A"]},
                    {"url": "http://hoard:8000/api/v1/sources/6/snapshot",
                     "headers": {"Authorization": "Bearer tok6"}, "items": ["Game B"]}]


def test_run_once_reports_a_failed_round_when_the_server_is_unreachable(tmp_path, monkeypatch):
    import argparse

    import requests

    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "Game A/@P2P/Game.A-GROUP/setup.exe", 100)
    monkeypatch.setenv("HOARD_AGENT_TOKEN", "tok")

    def refuse(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "put", refuse)
    args = argparse.Namespace(dry_run=False, json=False, credentials=None)
    libs = [Library("Games", str(tmp_path), layout="at-folders")]
    assert run_once({"server_url": "http://x", "source_id": 1}, libs, args) is False


def test_created_uses_statx_when_the_platform_has_no_birthtime(tmp_path, monkeypatch):
    import os

    from agents.folder_agent import scanner

    folder = tmp_path / "Game"
    folder.mkdir()
    # Fake an os.lstat result without st_birthtime, as on Linux.
    real = os.lstat(folder)
    monkeypatch.setattr(scanner.os, "lstat", lambda p: os.stat_result(tuple(real)))
    monkeypatch.setattr(scanner, "_statx_birthtime", lambda p: 1700000000.5)
    assert scanner._created(str(folder)) == 1700000000.5

    # Without any answer the date stays unknown.
    monkeypatch.setattr(scanner, "_statx_birthtime", lambda p: None)
    assert scanner._created(str(folder)) is None


def test_statx_birthtime_is_none_or_plausible(tmp_path):
    import sys
    import time

    from agents.folder_agent import scanner

    (tmp_path / "f").write_text("x")
    born = scanner._statx_birthtime(str(tmp_path / "f"))
    if not sys.platform.startswith("linux"):
        assert born is None
    else:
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

    make(tmp_path, "Games/Game A/@P2P/setup.exe")
    make(tmp_path, "Slow/Game B/@P2P/setup.exe")
    libs = [Library("Games", str(tmp_path / "Games")), Library("Slow", str(tmp_path / "Slow"))]
    release = _hang_on(monkeypatch, "Slow")
    try:
        with pytest.raises(ScanError, match="No answer .* while reading .*Slow"):
            scanner.watched_snapshot(libs, stall_seconds=0.3)
        # The stuck read cannot be cancelled: the next round refuses to start another one.
        with pytest.raises(ScanError, match="still stuck"):
            scanner.watched_snapshot(libs, stall_seconds=0.3)
    finally:
        release.set()
    stuck, path = scanner._stuck[""]
    assert "Slow" in path
    stuck.join(5)
    # Once the share answers again, scanning works as before.
    snapshot = scanner.watched_snapshot(libs, stall_seconds=5)
    assert sorted(i["title"] for i in snapshot["items"]) == ["Game A", "Game B"]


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
    snapshot = scanner.watched_snapshot([Library("Games", str(tmp_path))], stall_seconds=0.3)
    assert len(snapshot["items"]) == 6


def test_scan_errors_come_through_the_watchdog(tmp_path):
    from agents.folder_agent import scanner

    with pytest.raises(ScanError, match="not found"):
        scanner.watched_snapshot([Library("Gone", str(tmp_path / "gone"))], stall_seconds=5)


class FakeClock:
    """A clock that only moves when the loop sleeps; it stops the loop after `rounds` scans."""

    def __init__(self):
        self.now = 0.0
        self.waits = []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    def __call__(self):
        return self.now


def test_the_loop_retries_a_failed_round_sooner_and_keeps_going(monkeypatch):
    import argparse

    from agents.folder_agent import __main__ as agent

    clock = FakeClock()
    starts = []
    results = iter([False, True, False])

    def run_once(cfg, libs, args):
        starts.append(clock.now)
        if len(starts) == 4:
            raise KeyboardInterrupt
        return next(results)

    monkeypatch.setattr(agent, "run_once", run_once)
    monkeypatch.setattr(agent, "asked_places", lambda cfg, libs, args: [])
    with pytest.raises(KeyboardInterrupt):
        agent.run_forever({}, [], argparse.Namespace(every=360), sleep=clock.sleep, clock=clock)
    # 5 minutes after a failed round, 6 hours after a good one; the waits are cut in heartbeat-sized steps.
    assert starts == [0, 300, 300 + 21600, 300 + 21600 + 300]
    assert max(clock.waits) == agent.POLL_SECONDS


def test_the_loop_scans_a_place_the_admin_asked_for_at_once(monkeypatch):
    import argparse

    from agents.folder_agent import __main__ as agent

    clock = FakeClock()
    libs = [Library("Games", "/a"), Library("Games", "/b")]
    scanned = []
    asks = iter([[], ["/b"], [], [], [None]])

    def asked(cfg, libraries, args):
        try:
            return next(asks)
        except StopIteration:
            raise KeyboardInterrupt from None

    monkeypatch.setattr(agent, "run_once", lambda cfg, libraries, args: scanned.append(("all", clock.now)) or True)
    monkeypatch.setattr(agent, "run_place",
                        lambda cfg, libraries, args, place: scanned.append((place, clock.now, libraries)) or True)
    monkeypatch.setattr(agent, "asked_places", asked)
    with pytest.raises(KeyboardInterrupt):
        agent.run_forever({}, libs, argparse.Namespace(every=360), sleep=clock.sleep, clock=clock)
    assert scanned == [("all", 0), ("/b", 60, [libs[1]]), ("all", 150)]


def test_asked_places_reads_each_heartbeat_and_stays_quiet_on_errors(tmp_path, monkeypatch, capsys):
    import argparse
    import json

    import requests

    from agents.folder_agent.__main__ import asked_places

    creds = tmp_path / "c.json"
    creds.write_text(json.dumps({"sources": {"/a": {"source_id": 1, "token": "ta"},
                                             "/b": {"source_id": 2, "token": "tb"},
                                             "/c": {"source_id": 3, "token": "tc"}}}))
    libs = [Library("A", "/a"), Library("B", "/b"), Library("C", "/c"), Library("D", "/d")]
    calls = []

    class Answer:
        def __init__(self, body):
            self.ok, self.body = True, body

        def json(self):
            return self.body

    def post(url, headers, timeout):
        calls.append((url, headers["Authorization"]))
        if url.endswith("/3/heartbeat"):
            raise requests.ConnectionError("server restarting")
        return Answer({"rescan": url.endswith("/2/heartbeat")})

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setenv("HOARD_SERVER_URL", "http://hoard:7777/")
    args = argparse.Namespace(credentials=str(creds), dry_run=False)
    assert asked_places({}, libs, args) == ["/b"]
    # /d has no token yet: no request, no error.
    assert calls == [(f"http://hoard:7777/api/v1/sources/{i}/heartbeat", f"Bearer t{c}")
                     for i, c in ((1, "a"), (2, "b"), (3, "c"))]
    assert capsys.readouterr().err == ""
    # An older server answers 204 without a body: no rescan.
    monkeypatch.setattr(requests, "post", lambda url, headers, timeout: Answer(None))
    assert asked_places({}, libs, args) == []
    assert asked_places({}, libs, argparse.Namespace(credentials=None, dry_run=True)) == []


def test_a_hanging_library_fails_only_its_own_source(tmp_path, monkeypatch, capsys):
    import argparse
    import json

    import requests

    from agents.folder_agent import scanner
    from agents.folder_agent.__main__ import run_once

    make(tmp_path, "Games/Game A/@P2P/setup.exe")
    make(tmp_path, "Slow/Game B/@P2P/setup.exe")
    creds = tmp_path / "c.json"
    creds.write_text(json.dumps({"sources": {str(tmp_path / "Games"): {"source_id": 1, "token": "a"},
                                             str(tmp_path / "Slow"): {"source_id": 2, "token": "b"}}}))
    sent = []

    class Reply:
        ok, status_code, text = True, 200, "{}"

    def fake_put(url, **kwargs):
        sent.append(url)
        return Reply()

    monkeypatch.setattr(requests, "put", fake_put)
    args = argparse.Namespace(dry_run=False, json=False, credentials=str(creds))
    libs = [Library("Slow", str(tmp_path / "Slow")), Library("Games", str(tmp_path / "Games"))]
    release = _hang_on(monkeypatch, "Slow")
    try:
        cfg = {"server_url": "http://x", "stall_seconds": 0.3}
        assert run_once(cfg, libs, args) is False
        assert sent == ["http://x/api/v1/sources/1/snapshot"]
        assert "Slow] Scan failed, nothing sent: No answer" in capsys.readouterr().err
        # While Slow's read is stuck, its next round fails at once and Games still goes out.
        assert run_once(cfg, libs, args) is False
        assert sent == ["http://x/api/v1/sources/1/snapshot"] * 2
        assert "Slow] Scan failed, nothing sent: The previous scan is still stuck" in capsys.readouterr().err
    finally:
        release.set()
        scanner._stuck.pop(str(tmp_path / "Slow"))[0].join(5)


def test_without_credentials_a_library_in_two_places_is_refused(tmp_path, monkeypatch, capsys):
    import argparse

    from agents.folder_agent.__main__ import run_once

    monkeypatch.setenv("HOARD_AGENT_TOKEN", "tok")
    args = argparse.Namespace(dry_run=False, json=False, credentials=None)
    libs = [Library("Games (GOG)", str(tmp_path / "a")), Library("Games (GOG)", str(tmp_path / "b"))]
    assert run_once({"server_url": "http://x", "source_id": 1}, libs, args) is False
    assert "need --credentials" in capsys.readouterr().err


def test_the_scan_notes_empty_folders_and_stray_files(tmp_path):
    make(tmp_path, "Game/@P2P/g.exe")
    make(tmp_path, "Game/notes.txt")
    make(tmp_path, "Game/Home.url")  # a link file is fine
    make(tmp_path, "Game/desktop.ini")
    (tmp_path / "Game/@Update").mkdir()
    (tmp_path / "Nothing").mkdir()
    make(tmp_path, "stray.zip")

    snapshot = build_snapshot([Library("Games", str(tmp_path))])

    assert sorted((n["path"], n["kind"]) for n in snapshot["notes"]) == [
        ("Game/@Update", "empty"), ("Game/notes.txt", "loose-file"), ("Nothing", "empty"), ("stray.zip", "loose-file")]


def test_the_scan_notes_folders_it_skips_for_holding_no_files(tmp_path):
    make(tmp_path, "Game/@P2P/g.exe")
    (tmp_path / "Game/@Xtra/Setup Video/sub").mkdir(parents=True)
    (tmp_path / "Game/Old release/sub").mkdir(parents=True)
    (tmp_path / "Bundled/@GOG/parts").mkdir(parents=True)

    snapshot = build_snapshot([Library("Games", str(tmp_path), bundle=["GOG"])])

    assert sorted(n["path"] for n in snapshot["notes"]) == [
        "Bundled/@GOG", "Game/@Xtra/Setup Video", "Game/Old release"]
    assert [i["title"] for i in snapshot["items"]] == ["Game"]
