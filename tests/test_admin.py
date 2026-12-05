import json
import os
import stat
from contextlib import closing

from hoard import db
from hoard.admin import create_source, delete_source, ensure_sources
from hoard.auth import hash_token
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def open_db(tmp_path):
    path = str(tmp_path / "hoard.sqlite3")
    db.init_db(path)
    return closing(db.connect(path))


def tokens(creds):
    return json.loads(creds.read_text())["sources"]


GOG1, GOG2 = ("Games (GOG)", "/srv/Storage1/Games (GOG)"), ("Games (GOG)", "/srv/Storage2/Games (GOG)")
MOVIES = ("Movies", "/srv/Media/Movies")


def test_ensure_sources_makes_a_source_per_place_and_the_credentials(tmp_path):
    creds = tmp_path / "data" / "folder-agent.json"
    with open_db(tmp_path) as conn:
        assert ensure_sources(conn, "folder", [GOG1, GOG2, MOVIES], creds) == [GOG1[1], GOG2[1], MOVIES[1]]
        rows = {r["root_path"]: r for r in conn.execute("SELECT id, kind, label, root_path, token_hash FROM sources")}
    saved = tokens(creds)
    assert set(saved) == {GOG1[1], GOG2[1], MOVIES[1]}
    assert [rows[p]["label"] for p in (GOG1[1], GOG2[1], MOVIES[1])] == ["Games (GOG)", "Games (GOG)", "Movies"]
    for root, entry in saved.items():
        assert entry["source_id"] == rows[root]["id"] and rows[root]["kind"] == "folder"
        assert hash_token(entry["token"]) == rows[root]["token_hash"]
    if os.name == "posix":
        assert stat.S_IMODE(creds.stat().st_mode) == 0o600


def test_ensure_sources_is_idempotent_adds_a_place_and_follows_a_rename(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", [GOG1], creds)
        first = creds.read_text()
        assert ensure_sources(conn, "folder", [GOG1], creds) == []
        assert creds.read_text() == first
        assert ensure_sources(conn, "folder", [GOG1, GOG2], creds) == [GOG2[1]]
        assert tokens(creds)[GOG1[1]] == json.loads(first)["sources"][GOG1[1]]
        # A new name in the config renames the place's source; its id and token stay.
        assert ensure_sources(conn, "folder", [("GOG", GOG1[1]), GOG2], creds) == []
        assert conn.execute("SELECT label FROM sources WHERE root_path = ?", (GOG1[1],)).fetchone()[0] == "GOG"
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2


def test_ensure_sources_gives_a_lost_token_back_without_a_new_source(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", [GOG1], creds)
        old = tokens(creds)[GOG1[1]]
        creds.unlink()
        assert ensure_sources(conn, "folder", [GOG1], creds) == [GOG1[1]]
        new = tokens(creds)[GOG1[1]]
        count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        old_hash = conn.execute("SELECT 1 FROM sources WHERE token_hash = ?",
                                (hash_token(old["token"]),)).fetchone()
    assert count == 1 and new["source_id"] == old["source_id"]
    assert new["token"] != old["token"] and old_hash is None


def test_ensure_sources_replaces_stale_or_broken_credentials(tmp_path):
    creds = tmp_path / "folder-agent.json"
    root = GOG1[1]
    for broken in (json.dumps({"sources": {root: {"source_id": 1, "token": "stale"}}}), "not json",
                   '{"source_id": 1, "token": "x"}', json.dumps({"sources": {root: "x"}})):
        creds.write_text(broken)
        with open_db(tmp_path) as conn:
            assert ensure_sources(conn, "folder", [GOG1], creds) == [root]
        assert tokens(creds)[root]["token"] != "stale"
        (tmp_path / "hoard.sqlite3").unlink()


def test_a_place_dropped_from_the_config_stays_but_loses_its_token(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", [GOG1, GOG2], creds)
        assert ensure_sources(conn, "folder", [GOG1], creds) == []
        assert set(tokens(creds)) == {GOG1[1]}
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2


def test_delete_source_takes_its_items_and_events_but_not_the_works(tmp_path):
    with open_db(tmp_path) as conn:
        sid, _ = create_source(conn, "folder", "Local")
        keep, _ = create_source(conn, "folder", "Games")
        snap = SnapshotIn.model_validate({"generated_at": "2026-12-05T00:00:00Z", "items": [
            {"key": "a", "category": "games", "title": "A", "releases": [{"label": "v", "delivery": "files"}]}]})
        for source in (sid, keep):
            apply_snapshot(conn, source, snap)
        conn.execute("INSERT INTO works (category, group_key, folder_title) VALUES ('games', 'a', 'A')")
        conn.execute("INSERT INTO events (type, source_id, category, title, created_at)"
                     " VALUES ('missing', ?, 'games', 'A', 'x')", (sid,))
        conn.commit()
        assert delete_source(conn, sid) == 1
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM works").fetchone()[0] == 1


CONFIG = """
[[library]]
name = "Games"
path = "/x"
[[library]]
name = "Movies"
path = "/m"
layout = "movies"
[[library]]
name = "Movies"
path = "/u"
layout = "movies"
"""


def test_the_command_line_reads_the_places_from_the_agent_config(tmp_path, monkeypatch, capsys):
    from hoard import admin

    config = tmp_path / "folder-agent.toml"
    config.write_text(CONFIG)
    creds = tmp_path / "folder-agent.json"
    base = ["admin", "--db", str(tmp_path / "hoard.sqlite3")]
    monkeypatch.setattr("sys.argv", [*base, "ensure-sources", "--config", str(config), "--credentials", str(creds)])
    admin.main()
    assert "New tokens for: /x, /m, /u." in capsys.readouterr().out
    assert set(tokens(creds)) == {"/x", "/m", "/u"}
    admin.main()
    assert "up to date (3 sources)" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*base, "delete-source", "--id", "1"])
    admin.main()
    assert "Deleted source 1 (Games) and its 0 items." in capsys.readouterr().out
