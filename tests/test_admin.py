import json
import os
import stat
from contextlib import closing

from hoard import db
from hoard.admin import create_source, delete_source, ensure_agent
from hoard.auth import hash_token
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def open_db(tmp_path):
    path = str(tmp_path / "hoard.sqlite3")
    db.init_db(path)
    return closing(db.connect(path))


def saved(creds):
    return json.loads(creds.read_text())


def test_ensure_agent_makes_the_folder_agent_and_its_credentials(tmp_path):
    creds = tmp_path / "data" / "folder-agent.json"
    with open_db(tmp_path) as conn:
        assert ensure_agent(conn, "folder", "Folder agent", creds) is True
        (row,) = conn.execute("SELECT id, kind, label, token_hash FROM agents").fetchall()
    entry = saved(creds)
    assert entry["agent_id"] == row["id"] and (row["kind"], row["label"]) == ("folder", "Folder agent")
    assert hash_token(entry["token"]) == row["token_hash"]
    if os.name == "posix":
        assert stat.S_IMODE(creds.stat().st_mode) == 0o600


def test_ensure_agent_is_idempotent_and_gives_a_lost_token_back_to_the_same_agent(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_agent(conn, "folder", "Folder agent", creds)
        first = saved(creds)
        assert ensure_agent(conn, "folder", "Folder agent", creds) is False
        assert saved(creds) == first
        creds.unlink()
        assert ensure_agent(conn, "folder", "Folder agent", creds) is True
        again = saved(creds)
        count = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
        old = conn.execute("SELECT 1 FROM agents WHERE token_hash = ?", (hash_token(first["token"]),)).fetchone()
    assert count == 1 and again["agent_id"] == first["agent_id"]
    assert again["token"] != first["token"] and old is None


def test_ensure_agent_replaces_stale_or_broken_credentials(tmp_path):
    creds = tmp_path / "folder-agent.json"
    for broken in (json.dumps({"agent_id": 1, "token": "stale"}), "not json", "[1]",
                   json.dumps({"sources": {"/x": {"source_id": 1, "token": "x"}}})):
        creds.write_text(broken)
        with open_db(tmp_path) as conn:
            assert ensure_agent(conn, "folder", "Folder agent", creds) is True
        assert saved(creds)["token"] != "stale"
        (tmp_path / "hoard.sqlite3").unlink()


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


def test_the_command_line_makes_the_folder_agent_and_deletes_a_source(tmp_path, monkeypatch, capsys):
    from hoard import admin

    creds = tmp_path / "folder-agent.json"
    base = ["admin", "--db", str(tmp_path / "hoard.sqlite3")]
    monkeypatch.setattr("sys.argv", [*base, "ensure-agent", "--credentials", str(creds)])
    admin.main()
    assert "new token" in capsys.readouterr().out and saved(creds)["agent_id"] == 1
    admin.main()
    assert "up to date" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*base, "create-source", "--kind", "gog", "--label", "GOG"])
    admin.main()
    assert "Source 1 created" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*base, "list-sources"])
    admin.main()
    assert "1	gog	GOG	-	-	agent 2" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*base, "delete-source", "--id", "1"])
    admin.main()
    assert "Deleted source 1 (GOG) and its 0 items." in capsys.readouterr().out
