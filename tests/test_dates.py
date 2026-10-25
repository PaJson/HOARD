import os
import re
import sqlite3
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agents.folder_agent.scanner import Library, scan_library
from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def test_scanner_reports_newest_file_date_and_creation_date(tmp_path):
    game = tmp_path / "Game" / "@P2P" / "Release"
    game.mkdir(parents=True)
    old, new = game / "old.bin", game / "new.bin"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    os.utime(old, (1_600_000_000, 1_600_000_000))  # 2020-09-13
    os.utime(new, (1_700_000_000, 1_700_000_000))  # 2023-11-14

    (item,) = scan_library(Library("Games", str(tmp_path)))
    (version,) = item["versions"]

    assert version["modified_at"] == "2023-11-14T22:13:20Z"
    created = version["created_at"]
    # Windows reports a creation date; a platform that does not leaves it out (None).
    assert created is None or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created)


def item(key, title, **version):
    return {"key": key, "category": "games", "title": title,
            "versions": [{"label": "v", "kind": "files", **version}]}


@pytest.fixture
def app_env(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")

    def put(*items):
        r = client.put(f"/api/v1/sources/{sid}/snapshot",
                       json={"generated_at": "2026-10-24T18:00:00Z", "items": list(items)},
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200, r.text

    yield client, conn, put
    conn.close()


def test_server_stores_dates_as_utc_and_treats_naive_as_utc(app_env):
    _client, conn, put = app_env
    put(item("a", "A", created_at="2024-02-18T10:00:00+02:00", modified_at="2024-02-19T10:00:00"))
    row = conn.execute("SELECT created_at, modified_at FROM versions").fetchone()
    assert tuple(row) == ("2024-02-18T08:00:00Z", "2024-02-19T10:00:00Z")


def test_first_seen_is_set_once(app_env):
    _client, conn, put = app_env
    put(item("a", "A"))
    conn.execute("UPDATE items SET first_seen = '2020-01-01T00:00:00Z'")
    conn.commit()
    put(item("a", "A"))
    assert conn.execute("SELECT first_seen FROM items").fetchone()[0] == "2020-01-01T00:00:00Z"


def test_sort_by_newly_added(app_env):
    client, _conn, put = app_env
    put(item("a", "Alpha", created_at="2020-01-01T00:00:00Z"),
        item("b", "Beta", created_at="2024-05-05T00:00:00Z"),
        item("c", "Gamma", modified_at="2022-02-02T00:00:00Z"))  # no creation date: file date

    def order(url):
        return re.findall(r'class="ptitle">([^<]*)', client.get(url).text)

    assert order("/games") == ["Alpha", "Beta", "Gamma"]
    assert order("/games?sort=added") == ["Beta", "Gamma", "Alpha"]
    assert order("/games?sort=nonsense") == ["Alpha", "Beta", "Gamma"]
    assert "sort=added" in client.get("/games?sort=added&q=a").text  # kept by the links
    assert "Added: 2024-05-05" in client.get(
        f"/games/{_id(_conn, 'b')}").text


def _id(conn, key):
    return conn.execute("SELECT id FROM items WHERE key = ?", (key,)).fetchone()[0]


def test_old_database_is_migrated_in_place(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE sources (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL,
            badge_text TEXT, badge_color TEXT, root_path TEXT, token_hash TEXT NOT NULL UNIQUE,
            last_snapshot_at TEXT, last_heartbeat_at TEXT);
        CREATE TABLE items (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, key TEXT NOT NULL,
            category TEXT NOT NULL, subcategory TEXT, title TEXT NOT NULL, description TEXT,
            external_ids TEXT NOT NULL DEFAULT '{}', links TEXT NOT NULL DEFAULT '[]',
            fields TEXT NOT NULL DEFAULT '{}', last_seen TEXT NOT NULL, missing_since TEXT,
            UNIQUE (source_id, key));
        CREATE TABLE versions (id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL,
            label TEXT NOT NULL, kind TEXT NOT NULL, location TEXT, size_bytes INTEGER,
            file_count INTEGER);
        INSERT INTO sources (kind, label, token_hash) VALUES ('folder', 'Local', 'h');
        INSERT INTO items (source_id, key, category, title, last_seen)
            VALUES (1, 'k', 'games', 'T', '2025-01-02T03:04:05Z');
        INSERT INTO versions (item_id, label, kind) VALUES (1, 'v', 'files');
    """)
    old.commit()
    old.close()

    db.init_db(path)
    db.init_db(path)  # running it again must be harmless

    conn = db.connect(path)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(versions)")}
        assert {"role", "created_at", "modified_at"} <= cols
        assert conn.execute("SELECT first_seen FROM items").fetchone()[0] == "2025-01-02T03:04:05Z"
        assert conn.execute("SELECT role FROM versions").fetchone()[0] == "main"
    finally:
        conn.close()


def test_aware_datetime_helper_is_utc():
    from hoard.snapshot import _iso

    assert _iso(datetime(2024, 1, 1, tzinfo=UTC)) == "2024-01-01T00:00:00Z"
    assert _iso(None) is None
