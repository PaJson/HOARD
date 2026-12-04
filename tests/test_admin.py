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


def test_ensure_sources_creates_one_source_per_label_and_the_credentials(tmp_path):
    creds = tmp_path / "data" / "folder-agent.json"
    with open_db(tmp_path) as conn:
        assert ensure_sources(conn, "folder", ["Games", "Movies"], creds) == ["Games", "Movies"]
        rows = {r["label"]: r for r in conn.execute("SELECT id, kind, label, token_hash FROM sources")}
    saved = tokens(creds)
    assert set(saved) == {"Games", "Movies"}
    for label, entry in saved.items():
        assert entry["source_id"] == rows[label]["id"] and rows[label]["kind"] == "folder"
        assert hash_token(entry["token"]) == rows[label]["token_hash"]
    if os.name == "posix":
        assert stat.S_IMODE(creds.stat().st_mode) == 0o600


def test_ensure_sources_is_idempotent_and_adds_a_new_label(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", ["Games"], creds)
        first = creds.read_text()
        assert ensure_sources(conn, "folder", ["Games"], creds) == []
        assert creds.read_text() == first
        assert ensure_sources(conn, "folder", ["Games", "TV Shows"], creds) == ["TV Shows"]
        assert tokens(creds)["Games"] == json.loads(first)["sources"]["Games"]
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2


def test_ensure_sources_gives_a_lost_token_back_without_a_new_source(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", ["Games"], creds)
        old = tokens(creds)["Games"]
        creds.unlink()
        assert ensure_sources(conn, "folder", ["Games"], creds) == ["Games"]
        new = tokens(creds)["Games"]
        count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        old_hash = conn.execute("SELECT 1 FROM sources WHERE token_hash = ?",
                                (hash_token(old["token"]),)).fetchone()
    assert count == 1 and new["source_id"] == old["source_id"]
    assert new["token"] != old["token"] and old_hash is None


def test_ensure_sources_replaces_stale_or_broken_credentials(tmp_path):
    creds = tmp_path / "folder-agent.json"
    for broken in ('{"sources": {"Games": {"source_id": 7, "token": "stale"}}}', "not json",
                   '{"source_id": 1, "token": "x"}', '{"sources": {"Games": "x"}}'):
        creds.write_text(broken)
        with open_db(tmp_path) as conn:
            assert ensure_sources(conn, "folder", ["Games"], creds) == ["Games"]
        assert tokens(creds)["Games"]["token"] != "stale"
        (tmp_path / "hoard.sqlite3").unlink()


def test_a_source_dropped_from_the_config_stays_but_loses_its_token(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_sources(conn, "folder", ["Games", "Old"], creds)
        assert ensure_sources(conn, "folder", ["Games"], creds) == []
        assert set(tokens(creds)) == {"Games"}
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 2


def test_delete_source_takes_its_items_and_events_but_not_the_works(tmp_path):
    with open_db(tmp_path) as conn:
        sid, _ = create_source(conn, "folder", "Local")
        keep, _ = create_source(conn, "folder", "Games")
        snap = SnapshotIn.model_validate({"generated_at": "2026-12-05T00:00:00Z", "items": [
            {"key": "a", "category": "games", "title": "A", "versions": [{"label": "v", "kind": "files"}]}]})
        for source in (sid, keep):
            apply_snapshot(conn, source, snap)
        conn.execute("INSERT INTO works (category, group_key, folder_title) VALUES ('games', 'a', 'A')")
        conn.execute("INSERT INTO events (type, source_id, category, title, created_at)"
                     " VALUES ('missing', ?, 'games', 'A', 'x')", (sid,))
        conn.commit()
        assert delete_source(conn, sid) == 1
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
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
name = "Movies (Unsorted)"
path = "/u"
layout = "movies"
source = "Movies"
"""


def test_the_command_line_reads_the_sources_from_the_agent_config(tmp_path, monkeypatch, capsys):
    from hoard import admin

    config = tmp_path / "folder-agent.toml"
    config.write_text(CONFIG)
    creds = tmp_path / "folder-agent.json"
    base = ["admin", "--db", str(tmp_path / "hoard.sqlite3")]
    monkeypatch.setattr("sys.argv", [*base, "ensure-sources", "--config", str(config), "--credentials", str(creds)])
    admin.main()
    assert "New tokens for: Games, Movies." in capsys.readouterr().out
    assert set(tokens(creds)) == {"Games", "Movies"}
    admin.main()
    assert "up to date (2 sources)" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*base, "delete-source", "--id", "1"])
    admin.main()
    assert "Deleted source 1 (Games) and its 0 items." in capsys.readouterr().out
