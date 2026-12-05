import os
import re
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
    (version,) = item["releases"]

    assert version["modified_at"] == "2023-11-14T22:13:20Z"
    created = version["created_at"]
    # Windows reports a creation date; a platform that does not leaves it out (None).
    assert created is None or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created)


def item(key, title, **version):
    return {"key": key, "category": "games", "title": title,
            "releases": [{"label": "v", "delivery": "files", **version}]}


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
    row = conn.execute("SELECT created_at, modified_at FROM releases").fetchone()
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


def test_aware_datetime_helper_is_utc():
    from hoard.snapshot import _iso

    assert _iso(datetime(2024, 1, 1, tzinfo=UTC)) == "2024-01-01T00:00:00Z"
    assert _iso(None) is None


def versioned(key, title, *versions):
    """A game with several versions, each given as (role, created_at)."""
    return {"key": key, "category": "games", "title": title, "releases": [
        {"label": f"{role}: v{i}", "delivery": "files", "role": role, "created_at": created}
        for i, (role, created) in enumerate(versions)]}


def test_an_update_changes_updated_but_not_added(app_env):
    client, conn, put = app_env
    put(versioned("old", "Old Game", ("main", "2020-01-01T00:00:00Z"), ("update", "2025-06-06T00:00:00Z")),
        versioned("new", "New Game", ("main", "2024-05-05T00:00:00Z")),
        versioned("extras", "Extras Only", ("extra", "2023-03-03T00:00:00Z"), ("extra", "2023-09-09T00:00:00Z")))

    def order(url):
        return re.findall(r'class="ptitle">([^<]*)', client.get(url).text)

    # Added: the oldest copy of the game (or of anything, without one); the update does not count.
    assert order("/games?sort=added") == ["New Game", "Extras Only", "Old Game"]
    # Updated: the newest version of any kind.
    assert order("/games?sort=updated") == ["Old Game", "New Game", "Extras Only"]

    old = client.get(f"/games/{_id(conn, 'old')}").text
    assert "Added: 2020-01-01" in old and "Updated: 2025-06-06" in old
    # Nothing arrived after the game itself, so no Updated line.
    assert "Updated:" not in client.get(f"/games/{_id(conn, 'new')}").text


def test_list_and_poster_show_the_right_date(app_env):
    client, _conn, put = app_env
    put(versioned("old", "Old Game", ("main", "2020-01-01T00:00:00Z"), ("update", "2025-06-06T00:00:00Z")))
    listing = " ".join(client.get("/games?view=list").text.split())
    assert ">Added</a>" in listing and ">Updated</a>" in listing
    assert '<span class="num c-added">2020-01-01</span> <span class="num c-upd">2025-06-06</span>' in listing
    # The list view was remembered in a cookie, so ask for the posters explicitly.
    assert "added 2020-01-01" in client.get("/games?view=grid").text
    assert "updated 2025-06-06" in client.get("/games?sort=updated").text


def test_version_rows_show_their_own_date(app_env):
    client, conn, put = app_env
    put(versioned("old", "Old Game", ("main", "2020-01-01T00:00:00Z"), ("update", "2025-06-06T00:00:00Z")))
    page = client.get(f"/games/{_id(conn, 'old')}").text
    assert 'title="When this appeared on its disk">2020-01-01<' in page
    assert 'title="When this appeared on its disk">2025-06-06<' in page
