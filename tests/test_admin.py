import json
import os
import stat
from contextlib import closing

from hoard import db
from hoard.admin import ensure_source
from hoard.auth import hash_token


def open_db(tmp_path):
    path = str(tmp_path / "hoard.sqlite3")
    db.init_db(path)
    return closing(db.connect(path))


def test_ensure_source_creates_source_and_credentials(tmp_path):
    creds = tmp_path / "data" / "folder-agent.json"
    with open_db(tmp_path) as conn:
        assert ensure_source(conn, "folder", "Local", creds, badge_text="LOCAL") is True
        saved = json.loads(creds.read_text())
        row = conn.execute("SELECT id, token_hash, badge_text FROM sources").fetchone()
    assert saved["source_id"] == row["id"]
    assert hash_token(saved["token"]) == row["token_hash"]
    assert row["badge_text"] == "LOCAL"
    if os.name == "posix":
        assert stat.S_IMODE(creds.stat().st_mode) == 0o600


def test_ensure_source_is_idempotent(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_source(conn, "folder", "Local", creds)
        first = creds.read_text()
        assert ensure_source(conn, "folder", "Local", creds) is False
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1
    assert creds.read_text() == first


def test_ensure_source_gives_a_lost_token_back_without_a_new_source(tmp_path):
    creds = tmp_path / "folder-agent.json"
    with open_db(tmp_path) as conn:
        ensure_source(conn, "folder", "Local", creds)
        old = json.loads(creds.read_text())
        creds.unlink()
        assert ensure_source(conn, "folder", "Local", creds) is True
        new = json.loads(creds.read_text())
        count = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        old_hash = conn.execute("SELECT 1 FROM sources WHERE token_hash = ?",
                                (hash_token(old["token"]),)).fetchone()
    assert count == 1 and new["source_id"] == old["source_id"]
    assert new["token"] != old["token"] and old_hash is None


def test_ensure_source_replaces_credentials_that_no_longer_match(tmp_path):
    creds = tmp_path / "folder-agent.json"
    creds.write_text(json.dumps({"source_id": 7, "token": "stale"}))
    with open_db(tmp_path) as conn:
        assert ensure_source(conn, "folder", "Local", creds) is True
    assert json.loads(creds.read_text())["token"] != "stale"


def test_ensure_source_survives_a_broken_credentials_file(tmp_path):
    creds = tmp_path / "folder-agent.json"
    creds.write_text("not json")
    with open_db(tmp_path) as conn:
        assert ensure_source(conn, "folder", "Local", creds) is True


def test_ensure_source_command_line(tmp_path, monkeypatch, capsys):
    from hoard import admin

    creds = tmp_path / "folder-agent.json"
    argv = ["admin", "--db", str(tmp_path / "hoard.sqlite3"), "ensure-source", "--kind", "folder",
            "--label", "Local", "--credentials", str(creds)]
    monkeypatch.setattr("sys.argv", argv)
    admin.main()
    assert "Wrote new credentials." in capsys.readouterr().out
    assert json.loads(creds.read_text())["source_id"] == 1
    admin.main()
    assert "up to date" in capsys.readouterr().out
