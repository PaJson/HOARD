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
    assert ">Local</span>" in page and "Desktop" in page
    # Two current items, one missing; three events: c new, b missing (the first scan was the baseline).
    assert '<td class="num">2</td>' in page and '#libraries" title="Which items, and forget them now">1</a>' in page
    assert "2 events" in page and "1 unread" in page and "1 item went missing" in page
    assert "IGDB_CLIENT_ID" in page and "TMDB_TOKEN" in page  # the lookups are off in tests
    # One Catalogs section: each catalog with the categories it serves.
    catalogs = page[page.index("<h2>Catalogs"):page.index("<h2>Updates")]
    assert "<td>IGDB <span" in catalogs and "<td>Games</td>" in catalogs and "<td>TMDB <span" in catalogs
    assert catalogs.index("<td>Movies</td>") < catalogs.index("<td>TV Shows</td>")
    assert "Catalog lookup" not in page and "Movies and shows (TMDB)" not in page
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


def test_admin_page_groups_the_places_of_a_library_and_shows_their_schedule(env, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from hoard.admin_web import libraries

    monkeypatch.setenv("HOARD_SCAN_EVERY_MINUTES", "120")
    conn = env["conn"]
    for root, stamp, every in (("/srv/Storage1/GOG", "2026-12-05T10:00:00Z", 30),
                               ("/srv/Storage2/GOG", "2026-12-04T22:00:00Z", None)):
        sid, _ = create_source(conn, "folder", "Games (GOG)", root_path=root)
        conn.execute("UPDATE sources SET last_snapshot_at = ?, scan_every = ? WHERE id = ?", (stamp, every, sid))
    conn.execute("UPDATE sources SET scan_every = 0 WHERE id = ?", (env["sid"],))
    conn.commit()
    page = env["client"].get("/admin").text
    table = page.split(">Libraries <span")[1].split("</table>")[0]
    assert table.count(">Games (GOG)</span>") == 1 and 'class="more"' in table
    rows = {row.split("</td>")[1]: row for row in table.split("<tr")[1:] if "</td>" in row}
    one, two, local = (next(row for where, row in rows.items() if name in where)
                       for name in ("/srv/Storage1/GOG", "/srv/Storage2/GOG", "<td>folder<br>"))
    assert table.index("/srv/Storage1/GOG") < table.index("/srv/Storage2/GOG") and "<th>Next scan</th>" in page
    # Its own interval, then the default (HOARD_SCAN_EVERY_MINUTES), each with the next scan; Local only on Rescan.
    assert "every 30 min\n" in one and "next 2026-12-05 10:30 UTC" in one and "(default)" not in one
    assert "every 120 min <span" in two and "(default)" in two and "next 2026-12-05 00:00 UTC" in two
    assert "only on Rescan" in local and "next" not in local.split("</td>")[-3]
    # Due a while ago and not taken: the agent is not asking; a place scanned only on Rescan is never overdue.
    places = {p["where"]: p for lib in libraries(conn, now=datetime(2026, 12, 5, 10, 31, tzinfo=UTC))
              for p in lib["places"]}
    assert not places["/srv/Storage1/GOG"]["overdue"] and places["/srv/Storage2/GOG"]["overdue"]
    assert not places["folder"]["overdue"]
    late = datetime(2026, 12, 5, 10, 30, tzinfo=UTC) + timedelta(minutes=3)
    assert libraries(conn, now=late)[0]["places"][0]["overdue"]


def beat(env):
    return env["client"].post(f"/api/v1/sources/{env['sid']}/heartbeat",
                              headers={"Authorization": f"Bearer {env['token']}"}).json()["rescan"]


def test_rescan_asks_the_agent_and_shows_until_it_is_taken(env):
    other, _ = create_source(env["conn"], "folder", "Games (GOG)", root_path="/srv/Storage1/GOG")
    beat(env)
    r = env["client"].post("/admin/rescan", data={"source": str(env["sid"])}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    page = env["client"].get("/admin").text
    assert page.count("waiting for the agent") == 1 and "is it running?" not in page
    assert page.count('<button type="submit" disabled>Rescan</button>') == 1
    # Asking twice is once, and the first time asked stays.
    asked = env["conn"].execute("SELECT requested_at FROM rescans").fetchall()
    env["client"].post("/admin/rescan", data={"source": str(env["sid"])})
    assert env["conn"].execute("SELECT requested_at FROM rescans").fetchall() == asked
    assert 'hx-trigger="every 5s"' in page  # the table follows the rescan
    assert beat(env) is True
    # Taken: the place is being scanned until its snapshot comes, and the table keeps following it.
    page = env["client"].get("/admin").text
    assert "waiting for the agent" not in page and page.count("scanning since") == 1
    assert '<button type="submit" disabled>Rescan</button>' not in page
    body = env["client"].get("/admin/libraries").text
    assert "scanning since" in body and 'hx-trigger="every 5s"' in body
    put(env, "a")
    body = env["client"].get("/admin/libraries").text
    assert "scanning since" not in body and 'hx-trigger="every 60s"' in body  # back to following scheduled scans
    assert env["conn"].execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 0
    # Rescan all asks every place; a source id that does not exist asks nothing.
    env["client"].post("/admin/rescan", data={"source": "all"})
    env["client"].post("/admin/rescan", data={"source": "999"})
    ids = {row[0] for row in env["conn"].execute("SELECT source_id FROM rescans")}
    assert ids == {env["sid"], other}


def test_a_snapshot_leaves_a_rescan_the_agent_has_not_taken(env):
    env["client"].post("/admin/rescan", data={"source": str(env["sid"])})
    put(env, "a")  # a scheduled scan that began before the agent saw the request
    assert "waiting for the agent" in env["client"].get("/admin/libraries").text
    assert beat(env) is True


def test_a_scan_that_never_reports_back_stops_the_table_following_it(env):
    from datetime import UTC, datetime, timedelta

    from hoard.admin_web import libraries, polling

    env["client"].post("/admin/rescan", data={"source": str(env["sid"])})
    beat(env)
    with env["conn"]:
        env["conn"].execute("UPDATE rescans SET taken_at = '2026-12-05T12:00:00Z'")
    taken = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    found = libraries(env["conn"], now=taken + timedelta(minutes=5))
    assert found[0]["places"][0]["scanning"] and polling(found)
    found = libraries(env["conn"], now=taken + timedelta(minutes=11))
    assert found[0]["places"][0]["slow"] and not polling(found)
    assert "most likely failed" in env["client"].get("/admin").text
    # Asking again hands it out once more.
    env["client"].post("/admin/rescan", data={"source": str(env["sid"])})
    assert beat(env) is True


def test_missing_items_are_listed_and_can_be_forgotten_now(env):
    put(env, "a", "b", "c")
    put(env, "a")
    page = env["client"].get(f"/admin?missing={env['sid']}").text
    box = page[page.index('<div class="warn-box">'):page.index("Cancel</a>")]
    assert "2 items of Local" in box and ">b</a>" in box and ">c</a>" in box and ">a</a>" not in box
    assert "Forget them now" in box
    assert '<div class="warn-box">' not in env["client"].get("/admin?missing=999").text
    r = env["client"].post("/admin/missing/forget", data={"source": str(env["sid"])}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?done=forgot#libraries"
    keys = [row[0] for row in env["conn"].execute("SELECT key FROM items")]
    assert keys == ["a"]
    # The missing events stay in the Updates list with their title, without the link.
    gone = env["conn"].execute("SELECT title, item_id FROM events WHERE type = 'missing' ORDER BY title").fetchall()
    assert [tuple(r) for r in gone] == [("b", None), ("c", None)]
    assert "Which items" not in env["client"].get("/admin").text


def test_rescan_warns_when_the_agent_has_not_checked_in(env):
    from datetime import UTC, datetime, timedelta

    from hoard.admin_web import libraries

    env["client"].post("/admin/rescan", data={"source": str(env["sid"])})
    assert "it has not checked in yet: is it running?" in env["client"].get("/admin").text
    beat_at = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    with env["conn"]:
        env["conn"].execute("UPDATE sources SET last_heartbeat_at = '2026-12-05T12:00:00Z'")
        env["conn"].execute("UPDATE rescans SET requested_at = '2026-12-05T12:00:10Z'")
    place = libraries(env["conn"], now=beat_at + timedelta(minutes=1))[0]["places"][0]
    assert place["rescan"] and not place["quiet"]
    assert libraries(env["conn"], now=beat_at + timedelta(minutes=3))[0]["places"][0]["quiet"]


def places_env(env, tmp_path):
    from hoard.admin import FOLDER_AGENT, ensure_agent

    ensure_agent(env["conn"], *FOLDER_AGENT, tmp_path / "folder-agent.json")
    return env["client"]


def change(client, **fields):
    return client.post("/admin/places", data=fields, follow_redirects=False)


@pytest.mark.usefixtures("folders_exist")
def test_the_place_form_shows_the_hints_of_the_chosen_layout(env, tmp_path):
    client, conn = places_env(env, tmp_path), env["conn"]
    # A new place starts on the first layout (a game layout): its note shows, the others' are hidden.
    page = client.get("/admin").text
    assert '<span data-layout="group-folders"><br>' in page and '<span data-layout="shows" hidden>' in page
    assert '<div class="ctl" data-kind="games">' in page and 'name="bundle" maxlength="200" size="12" placeholder' \
        in page and "disabled" not in page.split('name="bundle"')[1].split(">")[0]
    change(client, action="add", library="TV Shows", path="/srv/Media/TV Shows", layout="shows", origin="")
    sid = conn.execute("SELECT id FROM sources WHERE layout = 'shows'").fetchone()[0]
    page = client.get(f"/admin?edit={sid}").text
    # A show layout: Read whole is hidden and switched off, so it is not sent; the origin hint speaks of copies.
    assert '<span data-layout="shows"><br>' in page and '<span data-layout="group-folders" hidden>' in page
    assert '<div class="ctl" data-kind="games" hidden>' in page
    assert " disabled" in page.split('name="bundle"')[1].split(">")[0]
    assert '<span data-kind="movies shows">A label' in page and '<span data-kind="games" hidden>' in page


@pytest.mark.usefixtures("folders_exist")
def test_a_place_is_added_edited_and_deleted_on_the_admin_page(env, tmp_path):
    client, conn = places_env(env, tmp_path), env["conn"]
    page = client.get("/admin").text
    assert "Add a place" in page and "group-folders (games)" in page and "shows (tv)" in page
    r = change(client, action="add", library=" Games  (GOG) ", path="/srv/Storage1/Games (GOG)", layout="group-folders",
               origin="GOG", bundle="@GOG, Patches")
    assert r.status_code == 303 and r.headers["location"] == "/admin?done=added#libraries"
    row = conn.execute("SELECT * FROM sources WHERE root_path = '/srv/Storage1/Games (GOG)'").fetchone()
    assert (row["label"], row["layout"], row["origin"], row["bundle"]) == ("Games (GOG)", "group-folders", "GOG",
                                                                           '["GOG", "Patches"]')
    sid = row["id"]
    # Its first scan is asked for at once; the agent's list says how to scan it.
    assert conn.execute("SELECT 1 FROM rescans WHERE source_id = ?", (sid,)).fetchone()
    assert "first scan reports no news" in client.get("/admin?done=added").text
    page = client.get(f"/admin?edit={sid}").text
    assert "Change the place /srv/Storage1/Games (GOG)" in page and 'value="GOG, Patches"' in page

    # A new name only renames the tab; a new origin makes the next scan a baseline and asks for it.
    conn.execute("UPDATE sources SET last_snapshot_at = '2026-12-05T10:00:00Z' WHERE id = ?", (sid,))
    conn.execute("DELETE FROM rescans")
    conn.commit()
    fields = {"action": "edit", "id": str(sid), "library": "GOG", "path": "/srv/Storage1/Games (GOG)",
              "layout": "group-folders", "origin": "GOG", "bundle": "GOG, Patches"}
    assert change(client, **fields).headers["location"] == "/admin?done=saved#libraries"
    row = conn.execute("SELECT label, last_snapshot_at FROM sources WHERE id = ?", (sid,)).fetchone()
    assert tuple(row) == ("GOG", "2026-12-05T10:00:00Z")
    assert change(client, **{**fields, "origin": "Good Old Games"}).headers["location"] == "/admin?done=rescan#libraries"
    row = conn.execute("SELECT origin, last_snapshot_at FROM sources WHERE id = ?", (sid,)).fetchone()
    assert tuple(row) == ("Good Old Games", None)
    assert conn.execute("SELECT 1 FROM rescans WHERE source_id = ?", (sid,)).fetchone()

    # The interval is no scan setting: it is saved without a rescan, shown in the form, and empty again is the default.
    conn.execute("UPDATE sources SET last_snapshot_at = '2026-12-05T10:00:00Z' WHERE id = ?", (sid,))
    conn.execute("DELETE FROM rescans")
    conn.commit()
    fields["origin"] = "Good Old Games"
    assert change(client, **{**fields, "every": " 45 "}).headers["location"] == "/admin?done=saved#libraries"
    assert conn.execute("SELECT scan_every FROM sources WHERE id = ?", (sid,)).fetchone()[0] == 45
    assert conn.execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 0
    assert 'name="every" inputmode="numeric" pattern="[0-9]*" maxlength="5" size="5" placeholder="360" value="45"' in (
        client.get(f"/admin?edit={sid}").text)
    change(client, **{**fields, "every": "0"})
    assert conn.execute("SELECT scan_every FROM sources WHERE id = ?", (sid,)).fetchone()[0] == 0
    change(client, **{**fields, "every": ""})
    assert conn.execute("SELECT scan_every FROM sources WHERE id = ?", (sid,)).fetchone()[0] is None

    # Deleting asks first, then takes the place with its items.
    page = client.get(f"/admin?delete={sid}").text
    assert "Delete the place /srv/Storage1/Games (GOG) of GOG with its 0 items" in page
    assert change(client, action="delete", id=str(sid)).headers["location"] == "/admin?done=deleted#libraries"
    assert conn.execute("SELECT 1 FROM sources WHERE id = ?", (sid,)).fetchone() is None


@pytest.mark.parametrize(("fields", "reason"), [
    ({"library": "", "path": "/srv/x", "layout": "group-folders"}, "Give the library a name."),
    ({"library": "Games", "path": "", "layout": "group-folders"}, "Give the folder&#39;s path"),
    ({"library": "Games", "path": "/srv/x", "layout": "nope"}, "Unknown layout"),
    ({"library": "Movies", "path": "/srv/m", "layout": "movies", "bundle": "GOG"}, "Only game libraries"),
    ({"library": "Games", "path": "/srv/Taken", "layout": "group-folders"}, "/srv/Taken is already a place."),
    ({"library": "Games", "path": "/srv/x", "layout": "group-folders", "every": "1h"}, "Scan every takes whole minutes"),
    ({"library": "Games", "path": "/srv/x", "layout": "group-folders", "every": "43201"}, "to 43200 (30 days)"),
])
@pytest.mark.usefixtures("folders_exist")
def test_a_bad_place_is_refused_with_a_reason(env, tmp_path, fields, reason):
    client = places_env(env, tmp_path)
    assert change(client, action="add", library="Games", path="/srv/Taken", layout="group-folders").status_code == 303
    r = change(client, action="add", **fields)
    assert r.status_code == 400 and reason in r.text
    assert env["conn"].execute("SELECT COUNT(*) FROM sources WHERE kind = 'folder' AND agent_id = 2").fetchone()[0] == 1


@pytest.mark.usefixtures("folders_exist")
def test_a_library_may_have_two_places_and_the_agent_lists_them(env, tmp_path):
    client = places_env(env, tmp_path)
    for disk in ("Storage1", "Storage2"):
        change(client, action="add", library="Games (GOG)", path=f"/srv/{disk}/Games (GOG)", layout="group-folders")
    change(client, action="add", library="TV Shows", path="/srv/Media/TV", layout="shows", origin="Sorted", every="15")
    token = (tmp_path / "folder-agent.json").read_text()
    import json

    r = client.get("/api/v1/agents/me/places", headers={"Authorization": f"Bearer {json.loads(token)['token']}"})
    assert [(p["library"], p["path"], p["category"]) for p in r.json()["places"]] == [
        ("Games (GOG)", "/srv/Storage1/Games (GOG)", "games"), ("Games (GOG)", "/srv/Storage2/Games (GOG)", "games"),
        ("TV Shows", "/srv/Media/TV", "tv")]
    # Each place's minutes between scans: its own, else the default.
    assert [p["every"] for p in r.json()["places"]] == [360, 360, 15]


def test_places_are_changed_by_the_admin_only(env, tmp_path, visitor):
    client = places_env(env, tmp_path)
    assert change(client, action="add", library="Games", path="/srv/x", layout="group-folders").status_code == 403
    assert env["conn"].execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1


def srv(tmp_path, monkeypatch):
    """Make a small /srv to pick from: two disks, a hidden folder and a file; the picker's only root."""
    root = tmp_path / "srv"
    for folder in ("Storage1/Games", "Storage1/Games (GOG)", "Storage1/.snapshots", "Storage1/$RECYCLE.BIN",
                   "Storage1/System Volume Information", "Media/Movies"):
        (root / folder).mkdir(parents=True)
    (root / "Storage1" / "notes.txt").write_text("x")
    monkeypatch.setenv("HOARD_PICK_ROOTS", str(root))
    return root


def test_the_picker_walks_down_from_its_root_and_marks_the_places(env, tmp_path, monkeypatch):
    import os
    import re

    root = srv(tmp_path, monkeypatch)
    client = places_env(env, tmp_path)
    games = str(root / "Storage1" / "Games")
    assert change(client, action="add", library="Games", path=games, layout="group-folders").status_code == 303
    page = client.get("/admin").text
    assert 'hx-get="/admin/pick"' in page and 'id="pick"' in page

    # No path: the only root, with its folders.
    top = client.get("/admin/pick").text
    assert "<strong>" + str(root) + "</strong>" in top and ">Media</button>" in top and ">Storage1</button>" in top
    # Down one level: folders only, no hidden ones, sorted; a place is marked and cannot be picked twice.
    disk = client.get("/admin/pick", params={"path": str(root / "Storage1")}).text
    names = re.findall(r'outerHTML" hx-indicator="#pick-wait">([^<]+)</button>', disk)
    assert names == [str(root), "Games", "Games (GOG)"]  # the way back up, then the folders
    assert "already a place of Games" in disk and f'data-pick="{games}"' not in disk
    assert f'data-pick="{os.path.join(root, "Storage1", "Games (GOG)")}"' in disk
    assert ".snapshots" not in disk and "notes.txt" not in disk and "RECYCLE" not in disk and "Volume" not in disk
    # A typed path that is gone says so; one outside the root (also through ..) shows the root instead.
    gone = client.get("/admin/pick", params={"path": str(root / "Storage2")}).text
    assert "There is no folder" in gone and "Use this folder" not in gone
    for outside in (str(tmp_path), str(root / ".." / "elsewhere"), "relative/path"):
        r = client.get("/admin/pick", params={"path": outside}).text
        assert "outside the folders HOARD can show" in r and "<strong>" + str(root) + "</strong>" in r


def test_a_new_folder_is_checked_when_the_place_is_saved(env, tmp_path, monkeypatch):
    from hoard import folder_pick

    root = srv(tmp_path, monkeypatch)
    client = places_env(env, tmp_path)
    r = change(client, action="add", library="Games", path=str(root / "Storage9"), layout="group-folders")
    assert r.status_code == 400 and "There is no folder" in r.text
    r = change(client, action="add", library="Games", path=str(root / "Storage1" / "notes.txt"), layout="group-folders")
    assert r.status_code == 400 and "is a file, not a folder" in r.text
    # A folder outside the picker's root may still be typed: it only has to be there.
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert change(client, action="add", library="Other", path=str(other), layout="group-folders").status_code == 303

    # A share that does not answer in time is saved, with a note.
    monkeypatch.setattr(folder_pick, "look", lambda path, wait=None: folder_pick.Look("slow"))
    r = change(client, action="add", library="Games", path="/srv/Storage2/Games", layout="group-folders")
    assert r.headers["location"] == "/admin?done=added-slow#libraries"
    assert "did not answer in time" in client.get("/admin?done=added-slow").text

    # Editing a place without changing its folder does not look at it (its share may be asleep).
    def never(path, wait=None):
        raise AssertionError(path)

    monkeypatch.setattr(folder_pick, "look", never)
    sid = env["conn"].execute("SELECT id FROM sources WHERE root_path = ?", (str(other),)).fetchone()[0]
    r = change(client, action="edit", id=str(sid), library="Others", path=str(other), layout="group-folders")
    assert r.headers["location"] == "/admin?done=saved#libraries"


def test_a_look_gives_up_after_its_wait_and_the_next_one_joins_it(tmp_path, monkeypatch):
    import threading

    from hoard import folder_pick

    release, calls = threading.Event(), []
    real = folder_pick._read

    def stuck(path):
        calls.append(path)
        release.wait(5)
        return real(path)

    monkeypatch.setattr(folder_pick, "_read", stuck)
    assert folder_pick.look(str(tmp_path), wait=0.05).state == "slow"
    assert folder_pick.look(str(tmp_path), wait=0.05).state == "slow"
    assert len(calls) == 1  # the second look waited on the first, it did not start another read
    release.set()
    assert folder_pick.look(str(tmp_path), wait=5).state == "ok"


def test_the_picker_is_for_the_admin_only(env, tmp_path, monkeypatch, visitor):
    srv(tmp_path, monkeypatch)
    r = env["client"].get("/admin/pick", follow_redirects=False)
    assert r.status_code in (303, 307) and "Storage1" not in r.text


@pytest.mark.usefixtures("folders_exist")
def test_a_library_is_renamed_with_all_its_places_at_once(env, tmp_path):
    client, conn = places_env(env, tmp_path), env["conn"]
    for disk in ("Storage1", "Storage2"):
        change(client, action="add", library="Games (GOG)", path=f"/srv/{disk}/Games (GOG)", layout="group-folders")
    change(client, action="add", library="Scene", path="/srv/Storage1/Scene", layout="release-folders")
    page = client.get("/admin").text
    assert 'href="/admin?library=Games%20%28GOG%29#library-form"' in page
    form = client.get("/admin", params={"library": "Games (GOG)"}).text
    assert 'name="new" required maxlength="100" size="24" value="Games (GOG)"' in form
    # A games library is offered IGDB for its titles, and no other title (that is for movies and shows).
    assert '<option value="igdb"' in form and "tmdb" not in form.split('id="library-form"')[1].split("</form>")[0]
    assert "Show the other title too" not in form

    r = client.post("/admin/libraries/settings", data={"old": "Games (GOG)", "new": " GOG  games "},
                    follow_redirects=False)
    assert r.headers["location"] == "/admin?done=renamed#libraries"
    labels = [row[0] for row in conn.execute("SELECT label FROM sources WHERE kind = 'folder' ORDER BY id")]
    assert labels[-3:] == ["GOG games", "GOG games", "Scene"]
    # Nothing is scanned again: a name only names the tab.
    assert conn.execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 3  # the first scans of the new places

    # The name of another library joins the two; an empty name is refused and changes nothing.
    r = client.post("/admin/libraries/settings", data={"old": "Scene", "new": "GOG games"}, follow_redirects=False)
    assert r.headers["location"] == "/admin?done=joined#libraries"
    r = client.post("/admin/libraries/settings", data={"old": "GOG games", "new": "  "})
    assert r.status_code == 400 and "Give the library a name." in r.text
    r = client.post("/admin/libraries/settings", data={"old": "Nope", "new": "X"})
    assert r.status_code == 400 and "There is no library" in r.text
    assert {row[0] for row in conn.execute("SELECT label FROM sources WHERE kind = 'folder'")} == {"GOG games", "Local"}


def test_renaming_a_library_is_for_the_admin_only(env, visitor):
    r = env["client"].post("/admin/libraries/settings", data={"old": "Local", "new": "X"}, follow_redirects=False)
    assert r.status_code == 403


def test_library_order_moves_with_arrows_and_orders_the_tabs(env):
    from hoard import libraries as lib
    from hoard.admin import create_source
    from hoard.admin_web import libraries

    create_source(env["conn"], "folder", "Alpha", "ALP")
    create_source(env["conn"], "folder", "Zed", "ZED")
    names = lambda: [x["name"] for x in libraries(env["conn"])]
    assert names() == ["Alpha", "Local", "Zed"]
    # Moving places every library, then swaps with the neighbour; the ends stay put.
    assert lib.move(env["conn"], "Zed", up=True) is True
    assert names() == ["Alpha", "Zed", "Local"]
    assert lib.move(env["conn"], "Alpha", up=True) is False and lib.move(env["conn"], "Nope", up=False) is False
    r = env["client"].post("/admin/libraries/move", data={"name": "Zed", "dir": "up"}, follow_redirects=False)
    assert r.status_code == 303 and names() == ["Zed", "Alpha", "Local"]
    # A library without a place yet comes after the placed ones; a rename keeps the position.
    create_source(env["conn"], "folder", "Beta", "BET")
    assert names() == ["Zed", "Alpha", "Local", "Beta"]
    lib.rename(env["conn"], "Zed", "Yak")
    assert names()[0] == "Yak"
    assert 'name="dir" value="down"' in env["client"].get("/admin/libraries").text


@pytest.mark.usefixtures("folders_exist")
def test_editing_a_places_library_name_takes_the_library_settings_along(env, tmp_path):
    client, conn = places_env(env, tmp_path), env["conn"]
    change(client, action="add", library="Games (GOG)", path="/srv/Storage1/Games (GOG)", layout="group-folders")
    change(client, action="add", library="Games (Scene)", path="/srv/Storage1/Games (Scene)", layout="release-folders")
    conn.execute("INSERT INTO libraries (name, position, titles) VALUES ('Games (GOG)', 3, '[\"igdb\", \"folder\"]')")
    conn.commit()
    ids = {r["label"]: r["id"] for r in conn.execute("SELECT id, label FROM sources WHERE kind = 'folder'")}
    # Its only place is renamed on the place form: the settings follow the new name.
    change(client, action="edit", id=ids["Games (GOG)"], library="GOG", path="/srv/Storage1/Games (GOG)",
           layout="group-folders")
    row = conn.execute("SELECT name, position, titles FROM libraries").fetchall()
    assert [tuple(r) for r in row] == [("GOG", 3, '["igdb", "folder"]')]
    # A library with several places keeps its settings when only one place moves out of it.
    change(client, action="add", library="GOG", path="/srv/Storage2/Games (GOG)", layout="group-folders")
    second = conn.execute("SELECT MAX(id) FROM sources").fetchone()[0]
    change(client, action="edit", id=second, library="Other", path="/srv/Storage2/Games (GOG)", layout="group-folders")
    assert [r[0] for r in conn.execute("SELECT name FROM libraries")] == ["GOG"]


@pytest.fixture
def three_categories(env, tmp_path):
    """Places for two game libraries, a movie one and a TV one, made through the Admin page (a layout names each)."""
    client = places_env(env, tmp_path)
    for library, path, layout in (("Games (GOG)", "/srv/S/GOG", "group-folders"),
                                  ("Games (Scene)", "/srv/S/Scene", "release-folders"),
                                  ("Movies", "/srv/M/Movies", "movies"),
                                  ("TV Shows", "/srv/M/TV", "shows")):
        assert change(client, action="add", library=library, path=path, layout=layout).status_code == 303
    return client


def group_names(env):
    from hoard.admin_web import groups, libraries

    return [(g["name"], [lib["name"] for lib in g["libraries"]]) for g in groups(env["conn"], libraries(env["conn"]))]


@pytest.mark.usefixtures("folders_exist")
def test_the_libraries_table_groups_libraries_by_category_and_a_group_moves_as_one(env, three_categories):
    client, conn = three_categories, env["conn"]
    from hoard import categories
    from hoard.web import shown_categories

    # Without a stored order the groups come in code order: Games, Movies, TV Shows; the Local test source has no layout.
    assert group_names(env) == [("Games", ["Games (GOG)", "Games (Scene)"]), ("Movies", ["Movies"]),
                                ("TV Shows", ["TV Shows"]), ("Other", ["Local"])]
    page = client.get("/admin").text
    table = page.split(">Libraries <span")[1].split("</table>")[0]
    heads = [h.split("<span")[0].strip() for h in table.split('<tr class="cat-head"><th colspan="8">')[1:]]
    assert heads == ["Games", "Movies", "TV Shows", "Other"]
    assert table.count('action="/admin/categories/move"') == 3  # the group "Other" has no arrows
    # Move TV Shows up: the whole group passes Movies; an end stays put.
    r = client.post("/admin/categories/move", data={"key": "tv", "dir": "up"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin#libraries"
    assert [g[0] for g in group_names(env)] == ["Games", "TV Shows", "Movies", "Other"]
    assert categories.move(conn, "games", up=True, among={"games", "movies", "tv"}) is False
    assert categories.move(conn, "nope", up=True, among={"games"}) is False
    # The start page's cards and the breadcrumb menu follow (their categories are the ones with items).
    for key in ("games", "movies", "tv"):
        conn.execute("INSERT INTO items (source_id, key, category, title, first_seen, last_seen) VALUES"
                     " (1, ?, ?, ?, '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z')", (f"k-{key}", key, key))
    conn.commit()
    assert [c.key for c in shown_categories(conn)] == ["games", "tv", "movies"]
    home = client.get("/").text
    assert home.index('href="/games"') < home.index('href="/tv-shows"') < home.index('href="/movies"')


@pytest.mark.usefixtures("folders_exist")
def test_a_library_moves_only_among_the_libraries_of_its_category(env, three_categories):
    client = three_categories
    # Scene is the second of the two game libraries: up passes GOG, and the movie library below stays where it is.
    client.post("/admin/libraries/move", data={"name": "Games (Scene)", "dir": "up"})
    assert group_names(env)[0] == ("Games", ["Games (Scene)", "Games (GOG)"])
    # Down from the last game library would pass Movies, but a library never leaves its group: no change.
    client.post("/admin/libraries/move", data={"name": "Games (GOG)", "dir": "down"})
    assert group_names(env)[:2] == [("Games", ["Games (Scene)", "Games (GOG)"]), ("Movies", ["Movies"])]
    # Moving the whole group does not reorder the libraries inside it.
    client.post("/admin/categories/move", data={"key": "games", "dir": "down"})
    assert group_names(env)[1] == ("Games", ["Games (Scene)", "Games (GOG)"])


@pytest.mark.usefixtures("folders_exist")
def test_a_library_holds_one_category(env, three_categories):
    client, conn = three_categories, env["conn"]
    # A place of another category cannot join a library; the form says why and saves nothing.
    r = change(client, action="add", library="Movies", path="/srv/M/Games", layout="group-folders")
    assert r.status_code == 400 and "Movies already holds Movies" in r.text
    assert "a library holds one category" in r.text
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE root_path = '/srv/M/Games'").fetchone()[0] == 0
    # Editing a place of a library with two places so its layout changes category is refused as well.
    change(client, action="add", library="Movies", path="/srv/M/Movies2", layout="movies")
    second = conn.execute("SELECT id FROM sources WHERE root_path = '/srv/M/Movies2'").fetchone()[0]
    r = change(client, action="edit", id=second, library="Movies", path="/srv/M/Movies2", layout="shows")
    assert r.status_code == 400 and "a library holds one category" in r.text
    # A lone place may change its layout to another category (it is the only one in its library).
    r = change(client, action="edit", id=conn.execute("SELECT id FROM sources WHERE label = 'TV Shows'").fetchone()[0],
               library="TV Shows", path="/srv/M/TV", layout="movies")
    assert r.status_code == 303
    # A rename that joins a library of another category is refused, with the library settings form shown again.
    r = client.post("/admin/libraries/settings", data={"old": "Games (GOG)", "new": "Movies"})
    assert r.status_code == 400 and "a library holds one category, so they cannot join" in r.text
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE label = 'Games (GOG)'").fetchone()[0] == 1
    # Joining a library of the same category still works.
    r = client.post("/admin/libraries/settings", data={"old": "Games (GOG)", "new": "Games (Scene)"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?done=joined#libraries"


@pytest.mark.usefixtures("folders_exist")
def test_the_category_order_is_for_the_admin_only(env, three_categories, visitor):
    r = env["client"].post("/admin/categories/move", data={"key": "tv", "dir": "up"}, follow_redirects=False)
    assert r.status_code == 403
