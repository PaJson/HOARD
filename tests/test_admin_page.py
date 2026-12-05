import pytest
from fastapi.testclient import TestClient

from hoard import db, notify
from hoard.admin import create_client, create_source
from hoard.main import create_app
from hoard.notify import NotifyError, Ntfy


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("HOARD_NTFY_URL", "HOARD_NTFY_TOPIC", "HOARD_NTFY_TOKEN", "HOARD_NTFY_MINIMAL", "HOARD_URL",
                 "HOARD_NTFY_SKIP", "IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local", "LOCAL")
    create_client(conn, "Desktop")
    client = TestClient(app)
    yield {"client": client, "conn": conn, "sid": sid, "token": token}
    conn.close()


def put(env, *keys):
    return env["client"].put(
        f"/api/v1/sources/{env['sid']}/snapshot", headers={"Authorization": f"Bearer {env['token']}"},
        json={"generated_at": "2026-12-03T18:00:00Z", "allow_empty": True,
              "items": [{"key": k, "category": "games", "title": k} for k in keys]})


def test_admin_page_shows_sources_clients_and_counts(env):
    put(env, "a", "b")
    put(env, "a", "c")
    page = env["client"].get("/admin").text
    assert ">Local</span></td>" in page and "Desktop" in page
    # Two current items, one missing; three events: c new, b missing (the first scan was the baseline).
    assert '<td class="num">2</td>' in page and '<td class="num">1</td>' in page
    assert "2 events" in page and "1 unread" in page and "1 item went missing" in page
    assert "IGDB_CLIENT_ID" in page  # the lookup is off in tests
    assert "Off. Set HOARD_NTFY_URL" in page and "disabled" in page
    assert 'href="/admin"' in env["client"].get("/games").text
    # TMDB's logo and notice on Admin; game pages do not use TMDB, so they carry neither.
    assert "/static/tmdb.svg?v=" in page and "otherwise approved by TMDB" in page
    assert "tmdb.svg" not in env["client"].get("/games").text
    logo = env["client"].get("/static/tmdb.svg")
    assert logo.status_code == 200 and logo.headers["content-type"].startswith("image/svg+xml")


def test_admin_page_shows_the_topic_but_never_the_token(env, monkeypatch):
    monkeypatch.setenv("HOARD_NTFY_URL", "https://ntfy.sh")
    monkeypatch.setenv("HOARD_NTFY_TOPIC", "hoard-abc")
    monkeypatch.setenv("HOARD_NTFY_TOKEN", "tk_verysecret")
    page = env["client"].get("/admin").text
    assert "hoard-abc" in page and "access token" in page and "public" in page
    assert "tk_verysecret" not in page
    assert "Not sent</th><td>Extra " in page  # the default: every extra, whatever its tag


def test_admin_page_shows_what_is_not_sent(env, monkeypatch):
    monkeypatch.setenv("HOARD_NTFY_URL", "https://ntfy.sh")
    monkeypatch.setenv("HOARD_NTFY_TOPIC", "hoard-abc")
    monkeypatch.setenv("HOARD_NTFY_SKIP", "none")
    assert "nothing: every kind of news is sent" in env["client"].get("/admin").text
    monkeypatch.setenv("HOARD_NTFY_SKIP", "episode, pacth")
    assert "New episodes, pacth" in env["client"].get("/admin").text


def test_test_button_reports_the_outcome(env, monkeypatch):
    r = env["client"].post("/admin/test-notify", follow_redirects=False)
    assert r.status_code == 303
    assert "Notifications are off" in env["client"].get("/admin").text

    sent = []

    class Fake(Ntfy):
        def send(self, title, message, click=None):
            sent.append(title)

    monkeypatch.setattr(notify, "settings", lambda: notify.Settings(Fake("https://ntfy.sh", "t", "tk_x"), False, None))
    env["client"].post("/admin/test-notify")
    assert sent == ["HOARD: test"] and "Test message sent." in env["client"].get("/admin").text

    class Broken(Ntfy):
        def send(self, title, message, click=None):
            raise NotifyError("ntfy at https://ntfy.sh answered HTTP 403")

    monkeypatch.setattr(notify, "settings", lambda: notify.Settings(Broken("https://ntfy.sh", "t", "tk_x"), False, None))
    page = env["client"].post("/admin/test-notify").text
    assert "answered HTTP 403" in page and "tk_x" not in page


def test_admin_page_groups_the_places_of_a_library_and_flags_one_behind(env):
    conn = env["conn"]
    for root, stamp in (("/srv/Storage1/GOG", "2026-12-05T10:00:00Z"), ("/srv/Storage2/GOG", "2026-12-04T22:00:00Z")):
        sid, _ = create_source(conn, "folder", "Games (GOG)", root_path=root)
        conn.execute("UPDATE sources SET last_snapshot_at = ? WHERE id = ?", (stamp, sid))
    conn.commit()
    page = env["client"].get("/admin").text
    table = page.split("<h2>Libraries")[1].split("</table>")[0]
    assert table.count(">Games (GOG)</span>") == 1 and 'class="more"' in table
    first, second = table.index("/srv/Storage1/GOG"), table.index("/srv/Storage2/GOG")
    assert first < second and "behind the others" in table[second:]
    assert "behind the others" not in table[first:second]
