import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from test_files import site  # noqa: F401  (the fixture: a release folder, a single file, a store entry)

from hoard import admin_auth, db, download_log, web


def rows(site):  # noqa: F811
    conn = db.connect(str(site["tmp"] / "t.sqlite3"))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM downloads ORDER BY id")]
    finally:
        conn.close()


def test_every_download_is_logged_with_who_and_where_from(site):  # noqa: F811
    client, ids = site["client"], site["ids"]
    via_proxy = {"X-Forwarded-For": "10.0.0.5, 192.168.0.23"}
    assert client.get(f"/dl/{ids['Release']}/a.txt", headers=via_proxy).status_code == 200
    assert client.get(f"/dl/{ids['Release']}/sub", headers=via_proxy).status_code == 200
    assert client.get(f"/zip/{site['item']}/main", headers=via_proxy).status_code == 200
    log = rows(site)
    assert [(r["kind"], r["title"], r["release"], r["path"]) for r in log] == [
        ("file", "Game", "Release", "a.txt"), ("folder zip", "Game", "Release", "sub"),
        ("section zip", "Game", "Game", None)]
    # The nearest proxy's entry is the visitor's address (nginx replaces the header); the test is signed in as admin.
    assert {r["ip"] for r in log} == {"192.168.0.23"} and {r["who"] for r in log} == {"admin"}
    assert log[0]["created_at"].endswith("Z")


def test_sizes_are_logged_and_totalled_per_day_and_overall(site):  # noqa: F811
    client, ids = site["client"], site["ids"]
    client.get(f"/dl/{ids['Release']}/a.txt")
    client.get(f"/dl/{ids['Release']}/sub")
    sizes = [r["size_bytes"] for r in rows(site)]
    assert all(isinstance(n, int) and n > 0 for n in sizes)
    total = sum(sizes)
    page = client.get("/admin/downloads").text
    assert f"Downloads: <strong>2</strong> &middot; Total: <strong>{web.filesize(total)}</strong></p>" in page
    assert f"2 downloads &middot; {web.filesize(total)}" in page


def test_the_log_holds_the_title_the_pages_show(site):  # noqa: F811
    from hoard import libraries

    conn = db.connect(str(site["tmp"] / "t.sqlite3"))
    libraries.save(conn, libraries.Library("Local", ["igdb", "folder"]))
    conn.execute("INSERT INTO works (category, group_key, folder_title, title, status) VALUES"
                 " ('games', 'game', 'Game', 'Game: The Remaster', 'matched')")
    conn.commit()
    conn.close()
    client, ids = site["client"], site["ids"]
    client.get(f"/dl/{ids['Release']}/a.txt")
    client.get(f"/zip/{site['item']}/main")
    assert {r["title"] for r in rows(site)} == {"Game: The Remaster"}


def test_a_resumed_download_is_not_logged_again(site):  # noqa: F811
    client, ids = site["client"], site["ids"]
    url = f"/dl/{ids['Release']}/a.txt"
    assert client.get(url, headers={"Range": "bytes=0-3"}).status_code == 206
    assert client.get(url, headers={"Range": "bytes=4-"}).status_code == 206
    assert client.get(url, headers={"Range": "bytes=0-"}).status_code in (200, 206)
    assert len(rows(site)) == 2
    # A refused download is not logged either.
    client.get(f"/dl/{ids['Release']}/../secret.txt")
    assert len(rows(site)) == 2


def test_old_rows_are_deleted_with_the_next_download(site, monkeypatch):  # noqa: F811
    client, ids = site["client"], site["ids"]
    conn = db.connect(str(site["tmp"] / "t.sqlite3"))
    old = db.utcnow_iso(datetime.now(UTC) - timedelta(days=400))
    conn.execute("INSERT INTO downloads (created_at, ip, who, kind, title) VALUES (?, '1.2.3.4', 'x', 'file', 'Old')", (old,))
    conn.commit()
    monkeypatch.setenv("HOARD_DOWNLOADS_KEEP_DAYS", "0")
    client.get(f"/dl/{ids['Release']}/a.txt")
    assert [r["title"] for r in rows(site)] == ["Old", "Game"]
    monkeypatch.delenv("HOARD_DOWNLOADS_KEEP_DAYS")
    assert download_log.keep_days() == 365
    client.get(f"/dl/{ids['Release']}/a.txt")
    conn.close()
    assert [r["title"] for r in rows(site)] == ["Game", "Game"]


def test_the_downloads_page_is_for_the_admin_with_days_that_fold(site, monkeypatch):  # noqa: F811
    client, ids = site["client"], site["ids"]
    client.get(f"/dl/{ids['Release']}/a.txt")
    client.get(f"/dl/{ids['Release']}/sub/b.txt")
    conn = db.connect(str(site["tmp"] / "t.sqlite3"))
    conn.execute("UPDATE downloads SET created_at = '2026-12-01T10:00:00Z' WHERE id = 1")
    conn.commit()
    conn.close()
    page = client.get("/admin/downloads").text
    days = page.split('<details class="fold up-day"')[1:]
    assert len(days) == 2 and days[0].startswith(" open>") and not days[1].startswith(" open>")
    assert "1 download" in days[1] and "10:00:00" in days[1] and "admin" in days[1] and "a.txt" in days[1]
    assert 'href="/admin/downloads"' in page
    # A user is asked for the admin password; the link is not offered.
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    r = client.get("/admin/downloads", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("&admin=1")
    assert "Downloads</a>" not in client.get("/games").text


def test_the_admin_can_delete_the_whole_log_now(site, monkeypatch):  # noqa: F811
    client, ids = site["client"], site["ids"]
    client.get(f"/dl/{ids['Release']}/a.txt")
    assert "Delete all" in client.get("/admin/downloads").text
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    assert client.post("/admin/downloads/clear", follow_redirects=False).status_code == 403
    assert len(rows(site)) == 1
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.ADMIN_ROLE)
    assert client.post("/admin/downloads/clear", follow_redirects=False).status_code == 303
    assert rows(site) == []
    assert "Delete all" not in client.get("/admin/downloads").text


def badge(client):
    """The count next to Downloads in the top bar, 0 when there is none."""
    link = client.get("/games").text.split('<a href="/admin/downloads"')[1].split("</a>")[0]
    return int(link.split('<span class="count">')[1].split("<")[0]) if "count" in link else 0


def test_the_badge_counts_downloads_until_it_is_cleared(site, monkeypatch):  # noqa: F811
    client, url = site["client"], f"/dl/{site['ids']['Release']}/a.txt"
    assert badge(client) == 0 and "Clear badge" not in client.get("/admin/downloads").text
    client.get(url)
    client.get(url)
    assert badge(client) == 2
    page = client.get("/admin/downloads").text
    assert "Clear badge" in page and 'name="up_to" value="2"' in page
    client.get(url)  # started after the page was shown: it still counts
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    assert client.post("/admin/downloads/clear-badge", data={"up_to": 2}, follow_redirects=False).status_code == 403
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.ADMIN_ROLE)
    assert client.post("/admin/downloads/clear-badge", data={"up_to": 2}, follow_redirects=False).status_code == 303
    assert badge(client) == 1 and len(rows(site)) == 3
    client.post("/admin/downloads/clear-badge", data={"up_to": 3})
    client.post("/admin/downloads/clear-badge", data={"up_to": 1})  # an old page does not bring them back
    assert badge(client) == 0 and "Clear badge" not in client.get("/admin/downloads").text


def test_the_badge_counts_on_after_the_log_is_deleted(site):  # noqa: F811
    client, url = site["client"], f"/dl/{site['ids']['Release']}/a.txt"
    client.get(url)
    client.get(url)
    client.post("/admin/downloads/clear-badge", data={"up_to": 999})
    client.post("/admin/downloads/clear")
    assert badge(client) == 0
    client.get(url)  # its id is one a deleted row had
    assert badge(client) == 1


@pytest.mark.parametrize("raw, names", [
    ('{"laptop": "abc", "desktop": "def"}', {"laptop": "abc", "desktop": "def"}),
    ('["abc", "def"]', {"user 1": "abc", "user 2": "def"}),
    ("abc, def", {"user 1": "abc", "user 2": "def"}),
    ('{"x": "", "": "y", "ok": " pw "}', {"ok": "pw"}),
    ("[1, 2]", {"user 1": "[1", "user 2": "2]"}),
    ("", {}),
])
def test_user_passwords_have_names(monkeypatch, raw, names):
    monkeypatch.setenv("HOARD_USER_PASSWORDS", raw)
    assert admin_auth.users() == names
