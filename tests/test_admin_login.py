import re

import pytest
from fastapi.testclient import TestClient

from hoard import admin_auth, admin_web, db
from hoard.admin import create_source
from hoard.main import create_app


@pytest.fixture
def site(tmp_path, monkeypatch, visitor):
    for name in ("IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET", "TMDB_TOKEN", "HOARD_NTFY_URL", "HOARD_NTFY_TOPIC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(admin_web, "WRONG_DELAY", 0)
    folder = tmp_path / "Halo- Reach" / "@P2P"
    folder.mkdir(parents=True)
    (folder / "setup.exe").write_bytes(b"x")
    path = str(tmp_path / "hoard.sqlite3")
    app = create_app(path)
    with TestClient(app) as web:
        conn = db.connect(path)
        sid, tok = create_source(conn, "folder", "Games")
        r = web.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {tok}"}, json={
            "generated_at": "2026-12-05T00:00:00Z", "items": [{
                "key": "halo", "category": "games", "title": "Halo- Reach", "releases": [{
                    "label": "P2P", "delivery": "files", "location": {"type": "server_path", "path": str(folder)}}]}]})
        assert r.status_code == 200
        conn.execute("INSERT INTO works (category, group_key, folder_title, status, title, url)"
                     " VALUES ('games', 'halo- reach', 'Halo- Reach', 'matched', 'Halo: Reach', 'https://igdb/1')")
        conn.commit()
        item = conn.execute("SELECT id FROM items").fetchone()["id"]
        work = conn.execute("SELECT id FROM works").fetchone()["id"]
        yield web, item, work, str(folder)
        conn.close()


def nav(page):
    return page.split("<nav>")[1].split("</nav>")[0]


def test_a_visitor_cannot_reach_the_admin_pages_or_change_anything(site):
    web, _item, work, _folder = site
    for page in ("/review", f"/review/{work}", "/admin"):
        r = web.get(page, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/login?next={page}"
    for action in (f"/review/{work}/pick", f"/review/{work}/none", f"/review/{work}/search", "/admin/test-notify",
                   "/admin/rescan"):
        assert web.post(action, data={"igdb_id": "1"}, follow_redirects=False).status_code == 403
    # A part of a page that refreshes itself (htmx) is refused instead of redirected, so no login page lands in it.
    assert web.get("/admin/libraries", headers={"HX-Request": "true"}, follow_redirects=False).status_code == 403
    # Browsing and the Updates page stay open.
    assert web.get("/games").status_code == 200 and web.get("/updates").status_code == 200


def test_a_visitor_sees_a_clean_game_page_and_top_bar(site):
    web, item, _work, folder = site
    page = web.get(f"/games/{item}").text
    assert folder not in page and "matched by name" not in page and "/review/" not in page
    assert '>IGDB</a>' in page
    bar = nav(page)
    assert "Sign in" in bar and ">Review" not in bar and ">Admin<" not in bar


def test_without_a_password_nobody_is_admin(site):
    web, *_ = site
    assert "Admin is off: set HOARD_ADMIN_PASSWORD" in web.get("/login").text
    assert web.post("/login", data={"password": ""}, follow_redirects=False).status_code == 401


def test_signing_in_and_out(site, monkeypatch):
    web, item, work, folder = site
    monkeypatch.setenv("HOARD_ADMIN_PASSWORD", "open sesame")
    wrong = web.post("/login", data={"password": "guess", "next": "/admin"}, follow_redirects=False)
    assert wrong.status_code == 401 and "Wrong password." in wrong.text and admin_auth.COOKIE not in web.cookies

    r = web.post("/login", data={"password": "open sesame", "next": "/admin"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert web.get("/admin").status_code == 200 and web.get(f"/review/{work}").status_code == 200
    page = web.get(f"/games/{item}").text
    assert folder in page and "matched by name" in page and f'href="/review/{work}">Change' in page
    assert ">Admin<" in nav(page) and "Sign out" in nav(page)

    # A new password signs everyone out.
    monkeypatch.setenv("HOARD_ADMIN_PASSWORD", "another")
    assert web.get("/admin", follow_redirects=False).status_code == 303
    monkeypatch.setenv("HOARD_ADMIN_PASSWORD", "open sesame")
    assert web.get("/admin").status_code == 200

    out = web.post("/logout", follow_redirects=False)
    assert out.status_code == 303 and out.headers["location"] == "/"
    assert web.get("/admin", follow_redirects=False).status_code == 303


def test_forged_or_expired_cookies_do_not_count(site, monkeypatch):
    web, *_ = site
    monkeypatch.setenv("HOARD_ADMIN_PASSWORD", "open sesame")
    valid = admin_auth.cookie_value("open sesame")
    expires, _, signature = valid.partition(".")
    for value in (f"{int(expires) + 1}.{signature}", f"{expires}.{'0' * 64}", "nonsense", "",
                  admin_auth.cookie_value("open sesame", now=0)):
        web.cookies.set(admin_auth.COOKIE, value)
        assert web.get("/admin", follow_redirects=False).status_code == 303, value
    web.cookies.set(admin_auth.COOKIE, valid)
    assert web.get("/admin").status_code == 200


def test_after_signing_in_only_addresses_on_this_site(site, monkeypatch):
    web, *_ = site
    monkeypatch.setenv("HOARD_ADMIN_PASSWORD", "pw")
    for target in ("//evil.example/", "https://evil.example/", r"/\evil"):
        r = web.post("/login", data={"password": "pw", "next": target}, follow_redirects=False)
        assert r.headers["location"] == "/"
    assert re.search(r'name="next" value="/"', web.get("/login?next=//evil.example").text)
