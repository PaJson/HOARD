from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from hoard import db, events
from hoard.admin import create_client, create_source
from hoard.classify import Rules
from hoard.main import create_app
from hoard.rule_set import template_rules
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def item(key, title=None, releases=()):
    return {"key": key, "category": "games", "title": title or key.title(),
            "releases": [{"label": label, "delivery": "files", "role": role} for label, role in releases]}


def snap(*items):
    return SnapshotIn.model_validate({"generated_at": "2026-12-03T18:00:00Z", "items": list(items),
                                      "allow_empty": True})


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    _, client_token = create_client(conn, "Desktop")
    yield {"client": TestClient(app), "conn": conn, "sid": sid, "token": token, "client_token": client_token}
    conn.close()


def all_events(conn):
    return [(r["type"], r["title"], r["release"], r["role"]) for r in conn.execute("SELECT * FROM events ORDER BY id")]


def test_the_first_snapshot_is_only_the_baseline(env):
    apply_snapshot(env["conn"], env["sid"], snap(item("a", releases=[("A-Group", "main")])))
    assert all_events(env["conn"]) == []


def test_a_category_new_to_the_source_is_only_a_baseline_too(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a")))
    movie = {"key": "m", "category": "movies", "title": "Alien", "releases": []}
    # A movies library joins the folder agent: its movies are not news, a new game in the same snapshot is.
    apply_snapshot(conn, sid, snap(item("a"), item("b"), movie))
    assert all_events(conn) == [("new_item", "B", None, None)]
    apply_snapshot(conn, sid, snap(item("a"), item("b"), movie, {**movie, "key": "m2", "title": "Heat"}))
    assert all_events(conn)[-1] == ("new_item", "Heat", None, None)


def test_new_games_new_releases_and_missing_items_are_events(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a", releases=[("A-Group", "main")]), item("b")))
    apply_snapshot(conn, sid, snap(item("a", releases=[("A-Group", "main"), ("A.Update.v2-Group", "update")]),
                                   item("c", releases=[("C-Group", "main")])))
    assert all_events(conn) == [("new_release", "A", "A.Update.v2-Group", "update"), ("new_item", "C", "C-Group", None),
                                ("missing", "B", None, None)]
    # The same snapshot again changes nothing, and an item already missing is not reported twice.
    apply_snapshot(conn, sid, snap(item("a", releases=[("A-Group", "main"), ("A.Update.v2-Group", "update")]),
                                   item("c", releases=[("C-Group", "main")])))
    assert len(all_events(conn)) == 3


def test_a_release_is_new_when_its_origin_or_folder_differs(env):
    conn, sid = env["conn"], env["sid"]
    v = {"label": "Game-Group", "delivery": "files", "origin": "P2P"}
    apply_snapshot(conn, sid, SnapshotIn.model_validate(
        {"generated_at": "2026-12-03T18:00:00Z", "items": [{"key": "a", "category": "games", "title": "A",
                                                            "releases": [v]}]}))
    apply_snapshot(conn, sid, SnapshotIn.model_validate(
        {"generated_at": "2026-12-03T18:00:00Z", "items": [{"key": "a", "category": "games", "title": "A",
                                                            "releases": [v, {**v, "origin": "Scene"}, {**v, "folder": "Xtra"}]}]}))
    assert [e[0] for e in all_events(conn)] == ["new_release", "new_release"]


def test_a_changed_rule_is_no_news(env):
    conn, sid = env["conn"], env["sid"]
    first = {"label": "Game.Fix-GRP", "delivery": "files", "origin": "Scene"}
    apply_snapshot(conn, sid, snap({"key": "a", "category": "games", "title": "A", "releases": [first]}))
    # The same release, now read differently (the word switched off): the same folder, origin and label.
    rules = Rules(tuple(replace(r, enabled=False) if r.pattern == "fix" else r for r in template_rules()))
    apply_snapshot(conn, sid, snap({"key": "a", "category": "games", "title": "A", "releases": [first]}), rules=rules)
    assert all_events(conn) == []
    assert conn.execute("SELECT role, rule FROM releases").fetchone()[:] == ("main", "no rule")


def test_a_new_release_event_carries_its_tag(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a")))
    crack = {"label": "A.NoCD-GRP", "delivery": "files", "origin": "Scene"}
    apply_snapshot(conn, sid, snap({"key": "a", "category": "games", "title": "A", "releases": [crack]}))
    row = conn.execute("SELECT role, tag FROM events").fetchone()
    assert row[:] == ("extra", "crack")
    assert "Crack" in env["client"].get("/updates").text


def test_an_event_outlives_its_purged_item(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a"), item("b")))
    apply_snapshot(conn, sid, snap(item("a")))
    apply_snapshot(conn, sid, snap(item("a")), now=datetime.now(UTC) + timedelta(days=31))
    row = conn.execute("SELECT title, item_id FROM events WHERE type = 'missing'").fetchone()
    assert (row["title"], row["item_id"]) == ("B", None)


def test_the_bell_counts_unread_news_only(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a"), item("b")))
    apply_snapshot(conn, sid, snap(item("a"), item("c")))
    assert events.unread_count(conn) == 1  # c is new; b missing does not count
    page = env["client"].get("/games").text
    assert 'href="/updates"' in page and '<span class="count">1</span>' in page


# --- The events API --------------------------------------------------------------------------------------------

def api(env, method, path, token=None, **kw):
    headers = {"Authorization": f"Bearer {token or env['client_token']}"}
    return env["client"].request(method, path, headers=headers, **kw)


def make_events(env, count):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("base")))
    apply_snapshot(conn, sid, snap(item("base"), *(item(f"g{i}") for i in range(count))))


def test_events_need_a_client_token(env):
    assert env["client"].get("/api/v1/events").status_code == 401
    assert api(env, "GET", "/api/v1/events", token="nope").status_code == 401
    # An agent's token is no client token.
    assert api(env, "GET", "/api/v1/events", token=env["token"]).status_code == 401
    # And a client's token cannot send a snapshot.
    r = api(env, "PUT", f"/api/v1/sources/{env['sid']}/snapshot",
            json={"generated_at": "2026-12-03T18:00:00Z", "items": [item("x")]})
    assert r.status_code == 401


def test_events_since_an_id_in_pages(env, monkeypatch):
    make_events(env, 5)
    r = api(env, "GET", "/api/v1/events?since=0&limit=3").json()
    assert [e["title"] for e in r["events"]] == ["G0", "G1", "G2"] and r["more"] is True
    first = r["events"][0]
    assert first["type"] == "new_item" and first["url"] == f"/games/{first['item_id']}"
    assert first["source"] == {"id": env["sid"], "label": "Local"} and first["read"] is False
    r = api(env, "GET", f"/api/v1/events?since={r['last_id']}&limit=3").json()
    assert [e["title"] for e in r["events"]] == ["G3", "G4"] and r["more"] is False
    r = api(env, "GET", f"/api/v1/events?since={r['last_id']}").json()
    assert r["events"] == [] and r["unread"] == 5


def test_marking_events_read(env):
    make_events(env, 4)
    ids = [e["id"] for e in api(env, "GET", "/api/v1/events").json()["events"]]
    assert api(env, "POST", "/api/v1/events/read", json={"ids": ids[:1]}).json() == {"marked": 1, "unread": 3}
    assert api(env, "POST", "/api/v1/events/read", json={"up_to": ids[2]}).json() == {"marked": 2, "unread": 1}
    assert api(env, "POST", "/api/v1/events/read", json={}).status_code == 422
    assert api(env, "POST", "/api/v1/events/read", json={"ids": [1], "up_to": 2}).status_code == 422


# --- The Updates page ------------------------------------------------------------------------------------------

def test_updates_page_lists_news_by_day(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a", releases=[("A-Group", "main")]), item("b")))
    apply_snapshot(conn, sid, snap(item("a", releases=[("A-Group", "main"), ("A.DLC-Group", "dlc")]),
                                   item("c")))
    page = env["client"].get("/updates").text
    assert "New game" in page and "DLC" in page and "A.DLC-Group" in page
    assert "B" not in page.split("<h2>")[1]  # the missing item is not news
    item_c = conn.execute("SELECT id FROM items WHERE key = 'c'").fetchone()[0]
    assert f'href="/games/{item_c}"' in page and page.count('class="unread"') == 2
    newest = conn.execute("SELECT MAX(id) FROM events WHERE type != 'missing'").fetchone()[0]
    r = env["client"].post("/updates/read", data={"up_to": str(newest)}, follow_redirects=False)
    assert r.status_code == 303 and events.unread_count(conn) == 0
    assert 'class="unread"' not in env["client"].get("/updates").text


def test_only_the_admin_sees_what_is_unread(env, monkeypatch):
    from hoard import admin_auth

    apply_snapshot(env["conn"], env["sid"], snap(item("a")))
    apply_snapshot(env["conn"], env["sid"], snap(item("a"), item("c")))
    page = env["client"].get("/updates").text
    assert 'class="unread"' in page and "1 unread" in page and 'class="count"' in page
    # A signed-in user keeps the list, but the read flag is not theirs: no dots, no counts, no bell number.
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    page = env["client"].get("/updates").text
    assert "New game" in page
    assert 'class="unread"' not in page and "unread" not in page and 'class="count"' not in page


def test_updates_page_tells_where_to_subscribe(env, monkeypatch):
    for name in ("HOARD_NTFY_URL", "HOARD_NTFY_TOPIC", "HOARD_NTFY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert "ntfy app" not in env["client"].get("/updates").text
    monkeypatch.setenv("HOARD_NTFY_URL", "https://ntfy.sh")
    monkeypatch.setenv("HOARD_NTFY_TOPIC", "hoard-abc123")
    monkeypatch.setenv("HOARD_NTFY_TOKEN", "tk_secret")
    page = env["client"].get("/updates").text
    assert "hoard-abc123" in page and "https://ntfy.sh" in page and "choose this one" not in page
    assert "tk_secret" not in page and "<svg" in page and 'class="qr"' in page
    # A signed-in user (not the admin) sees it too; a private server gets a hint to pick it in the app.
    from hoard import admin_auth

    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    monkeypatch.setenv("HOARD_NTFY_URL", "http://nas.lan:7780")
    page = env["client"].get("/updates").text
    assert "hoard-abc123" in page and "http://nas.lan:7780" in page and "choose this one" in page


def test_subscribe_link_opens_the_android_app():
    from hoard.notify import Ntfy, subscribe_link

    assert subscribe_link(Ntfy("https://ntfy.sh/", "a b")) == "ntfy://ntfy.sh/a%20b"
    assert subscribe_link(Ntfy("http://nas.lan:7780", "t")) == "ntfy://nas.lan:7780/t?secure=false"


def test_updates_page_without_events_and_older_pages(env, monkeypatch):
    assert "Nothing new yet" in env["client"].get("/updates").text
    monkeypatch.setattr(events, "PAGE", 2)
    make_events(env, 3)
    page = env["client"].get("/updates").text
    assert "G2" in page and "G1" in page and "G0" not in page and "/updates?before=" in page
    before = page.split("/updates?before=")[1].split('"')[0]
    older = env["client"].get(f"/updates?before={before}").text
    assert "G0" in older and "Mark all as read" not in older


def test_only_the_admin_can_mark_updates_as_read(env, monkeypatch):
    from hoard import admin_auth

    make_events(env, 1)
    assert "Mark all as read" in env["client"].get("/updates").text
    # A user sees the list but has no button, and the action is refused.
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    page = env["client"].get("/updates").text
    assert "G0" in page and "Mark all as read" not in page
    assert env["client"].post("/updates/read", data={"up_to": "99"}, follow_redirects=False).status_code == 403
    assert events.unread_count(env["conn"]) == 1


def test_the_admin_can_delete_every_update_now(env, monkeypatch):
    from hoard import admin_auth

    make_events(env, 2)
    assert "Delete all" in env["client"].get("/updates").text
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    assert "Delete all" not in env["client"].get("/updates").text
    assert env["client"].post("/updates/clear", follow_redirects=False).status_code == 403
    assert env["conn"].execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.ADMIN_ROLE)
    r = env["client"].post("/updates/clear", follow_redirects=False)
    assert r.status_code == 303
    assert env["conn"].execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert events.unread_count(env["conn"]) == 0


def test_old_read_events_are_purged_but_unread_ones_stay(env, monkeypatch):
    conn = env["conn"]
    make_events(env, 3)
    old = "2020-01-01T00:00:00Z"
    ids = [r[0] for r in conn.execute("SELECT id FROM events ORDER BY id")]
    conn.execute("UPDATE events SET created_at = ?", (old,))
    conn.execute("UPDATE events SET read = 1 WHERE id = ?", (ids[0],))
    conn.execute("INSERT INTO events (type, source_id, category, title, created_at) VALUES ('missing', ?, 'games', 'M', ?)",
                 (env["sid"], old))
    conn.commit()
    monkeypatch.setenv("HOARD_EVENTS_KEEP_DAYS", "0")
    assert events.purge_old(conn) == 0
    monkeypatch.delenv("HOARD_EVENTS_KEEP_DAYS")
    assert events.keep_days() == 365
    # Only the read one and the never-shown missing one go; the two unread news events stay.
    assert events.purge_old(conn) == 2
    assert [r[0] for r in conn.execute("SELECT id FROM events ORDER BY id")] == ids[1:]
    # A recent read event stays too.
    conn.execute("UPDATE events SET read = 1, created_at = ?", (events.db.utcnow_iso(),))
    assert events.purge_old(conn) == 0


def test_updates_days_fold_and_only_the_newest_starts_open(env):
    conn = env["conn"]
    make_events(env, 2)
    first = conn.execute("SELECT MIN(id) FROM events").fetchone()[0]
    conn.execute("UPDATE events SET created_at = '2026-12-01T10:00:00Z' WHERE id = ?", (first,))
    conn.commit()
    page = env["client"].get("/updates").text
    days = page.split('<details class="fold up-day"')[1:]
    assert len(days) == 2
    assert days[0].startswith(" open>") and not days[1].startswith(" open>")
    assert "1 event" in days[1] and "1 unread" in days[1]
    # An older page shows no open day.
    assert " open>" not in env["client"].get(f"/updates?before={first + 1}").text.split("</summary>")[0]


def test_a_new_game_names_its_main_releases(env):
    conn, sid = env["conn"], env["sid"]
    apply_snapshot(conn, sid, snap(item("a")))
    apply_snapshot(conn, sid, snap(
        item("a"),
        item("b", releases=[("GOG (v1.0)", "main"), ("B Expansion", "dlc"), ("B.Update", "update")]),
        item("c", releases=[("One", "main"), ("Two", "main"), ("Two", "main"), ("Three", "main"), ("Four", "main")]),
        item("d", releases=[("D.Trainer", "extra")])))
    assert [r[2] for r in all_events(conn)] == ["GOG (v1.0)", "One / Two / Three / 1 more", None]


@pytest.mark.parametrize(("counts", "text"), [
    ({"1": 8, "2": 8}, "2 seasons · 16 episodes"),
    ({"1": 1, "0": 2}, "1 season · 3 episodes"),
    ({"0": 1}, "Specials · 1 episode"),
])
def test_a_new_show_counts_its_seasons_and_episodes(env, counts, text):
    conn, sid = env["conn"], env["sid"]
    show = {"key": "s", "category": "tv", "title": "S", "fields": {"season_episodes": counts},
            "releases": [{"label": "Season 1", "delivery": "files"}]}
    apply_snapshot(conn, sid, snap({**show, "key": "old"}))
    apply_snapshot(conn, sid, snap({**show, "key": "old"}, show))
    assert [r[2] for r in all_events(conn)] == [text]
