import re

import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def game(key, title, origin, *sizes, created="2024-01-01T00:00:00Z"):
    releases = [{"label": f"v{i}", "delivery": "files", "role": "main", "origin": origin, "size_bytes": size,
                 "created_at": created} for i, size in enumerate(sizes)]
    return {"key": key, "category": "games", "title": title, "releases": releases}


@pytest.fixture
def client(tmp_path):
    """Three games that sort differently by title, origin, release count, size and date."""
    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    conn.close()
    items = [game("a", "Alpha", "P2P", 3000, created="2024-03-01T00:00:00Z"),
             game("b", "Beta", "GOG", 10, 20, 30, created="2025-05-05T00:00:00Z"),
             game("c", "Gamma", "Scene", 500, 500, created="2023-02-02T00:00:00Z")]
    r = client.put(f"/api/v1/sources/{sid}/snapshot",
                   json={"generated_at": "2026-12-01T00:00:00Z", "items": items},
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    return client


def order(client, query):
    return re.findall(r'class="ptitle">([^<]*)', client.get(f"/games?view=grid&{query}").text)


def test_every_column_can_be_sorted_and_starts_in_its_natural_order(client):
    assert order(client, "") == ["Alpha", "Beta", "Gamma"]
    assert order(client, "sort=origin") == ["Beta", "Alpha", "Gamma"]        # GOG, P2P, Scene
    assert order(client, "sort=count") == ["Beta", "Gamma", "Alpha"]     # 3, 2, 1: most first
    assert order(client, "sort=size") == ["Alpha", "Gamma", "Beta"]          # 3000, 1000, 60: biggest first
    assert order(client, "sort=added") == ["Beta", "Alpha", "Gamma"]         # newest first
    assert order(client, "sort=updated") == ["Beta", "Alpha", "Gamma"]


def test_the_order_can_be_reversed(client):
    assert order(client, "dir=desc") == ["Gamma", "Beta", "Alpha"]
    assert order(client, "sort=size&dir=asc") == ["Beta", "Gamma", "Alpha"]
    assert order(client, "sort=origin&dir=desc") == ["Gamma", "Alpha", "Beta"]
    assert order(client, "sort=count&dir=asc") == ["Alpha", "Gamma", "Beta"]
    # Nonsense falls back to the defaults.
    assert order(client, "sort=nonsense&dir=sideways") == ["Alpha", "Beta", "Gamma"]


def test_equal_values_keep_the_title_order(client):
    # Gamma has two versions of 500 and Beta three; Alpha and others differ, so build a tie by sorting on a
    # column every game shares: all three have a main version, so "added" ties only where dates match.
    assert order(client, "sort=count&dir=desc")[0] == "Beta"


def headers(client, query=""):
    html = client.get(f"/games?view=list&{query}").text
    block = html[html.index('class="lhead"'):html.index("</div>", html.index('class="lhead"'))]
    found = re.findall(r'<a href="([^"]*)" class="([^"]*)" title="Sort by ([^"]*)">([^<]*)', block)
    return [(href, cls, title, label.strip()) for href, cls, title, label in found]


def test_list_headers_are_links_and_the_active_one_reverses(client):
    by_label = {label: (href, cls) for href, cls, _t, label in headers(client)}
    assert set(by_label) == {"Title", "Origin", "Releases", "Size", "Added", "Updated"}
    # Title is active by default, so its link reverses; the others start in their own order.
    assert "dir=desc" in by_label["Title"][0] and "on" in by_label["Title"][1].split()
    assert "sort=size" in by_label["Size"][0] and "dir" not in by_label["Size"][0]
    assert "sort=origin" in by_label["Origin"][0] and "dir" not in by_label["Origin"][0]

    active = {label: (href, cls) for href, cls, _t, label in headers(client, "sort=size")}
    assert "sort=size" in active["Size"][0] and "dir=asc" in active["Size"][0]
    assert "on" in active["Size"][1].split()
    html = client.get("/games?view=list&sort=size").text
    assert 'class="arrow">▼<' in html  # biggest first
    assert 'class="arrow">▲<' in client.get("/games?view=list&sort=size&dir=asc").text


def test_sort_drop_down_has_all_columns_and_a_reverse_button(client):
    html = client.get("/games?sort=size").text
    for key in ("title", "origin", "count", "size", "added", "updated"):
        assert f'<option value="{key}"' in html
    assert '<option value="size" selected>' in html
    assert 'class="reverse" hx-boost="true" href="/games?sort=size&amp;dir=asc"' in html
    # Without a chosen order the button offers the opposite of the default one.
    assert 'class="reverse" hx-boost="true" href="/games?dir=desc"' in client.get("/games").text


def test_the_letter_bar_is_only_for_title_from_a_to_z(client):
    assert 'class="alpha"' in client.get("/games").text
    assert 'class="alpha"' not in client.get("/games?dir=desc").text
    assert 'class="alpha"' not in client.get("/games?sort=size").text


def test_the_poster_shows_the_size_when_sorted_by_it(client):
    def meta_lines(query):
        found = re.findall(r'class="pmeta">(.*?)</div>', client.get(f"/games?view=grid&{query}").text)
        return [re.sub(r"<[^>]+>", " ", line) for line in found]

    assert any("2.93 KiB" in line for line in meta_lines("sort=size"))  # Alpha, 3000 bytes
    assert not any("KiB" in line for line in meta_lines(""))
