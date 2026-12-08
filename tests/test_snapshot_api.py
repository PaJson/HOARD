from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def item(key, title="Game", **kw):
    return {"key": key, "category": "games", "title": title, **kw}


def snap(*items, **kw):
    return {"generated_at": "2026-10-24T18:00:00Z", "items": list(items), **kw}


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    sid2, token2 = create_source(conn, "folder", "Other")
    client = TestClient(app)
    yield {"client": client, "conn": conn, "sid": sid, "token": token,
           "sid2": sid2, "token2": token2}
    conn.close()


def put(env, body, sid=None, token=None):
    sid = sid or env["sid"]
    token = token or env["token"]
    return env["client"].put(f"/api/v1/sources/{sid}/snapshot", json=body,
                             headers={"Authorization": f"Bearer {token}"})


def test_snapshot_stores_item_and_releases(env):
    body = snap(item("gog:qomp", "qomp", external_ids={"gog": "1"}, releases=[
        {"label": "GOG installer 1.0", "delivery": "files",
         "location": {"type": "server_path", "path": "/srv/Storage1/qomp/@GOG"},
         "size_bytes": 123}]))
    r = put(env, body)
    assert r.status_code == 200
    assert r.json() == {"added": 1, "updated": 0, "marked_missing": 0, "purged": 0}
    v = env["conn"].execute("SELECT * FROM releases").fetchone()
    assert (v["label"], v["delivery"], v["size_bytes"]) == ("GOG installer 1.0", "files", 123)


def test_second_snapshot_updates_and_replaces_releases(env):
    v = {"label": "a", "delivery": "files"}
    put(env, snap(item("k", releases=[v, {"label": "b", "delivery": "files"}])))
    r = put(env, snap(item("k", "New title", releases=[v])))
    assert r.json()["updated"] == 1
    assert env["conn"].execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 1
    assert env["conn"].execute("SELECT title FROM items").fetchone()[0] == "New title"


def test_missing_item_is_marked_then_recovers(env):
    put(env, snap(item("a"), item("b")))
    r = put(env, snap(item("a")))
    assert r.json()["marked_missing"] == 1
    row = env["conn"].execute("SELECT missing_since FROM items WHERE key='b'").fetchone()
    assert row[0] is not None
    put(env, snap(item("a"), item("b")))
    row = env["conn"].execute("SELECT missing_since FROM items WHERE key='b'").fetchone()
    assert row[0] is None


def test_missing_item_purged_after_30_days(env):
    first = SnapshotIn(**snap(item("a"), item("b")))
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    apply_snapshot(env["conn"], env["sid"], first, now=t0)
    only_a = SnapshotIn(**snap(item("a")))
    apply_snapshot(env["conn"], env["sid"], only_a, now=t0 + timedelta(days=1))
    res = apply_snapshot(env["conn"], env["sid"], only_a, now=t0 + timedelta(days=40))
    assert res.purged == 1
    keys = [r[0] for r in env["conn"].execute("SELECT key FROM items")]
    assert keys == ["a"]


def test_snapshot_only_touches_own_source(env):
    put(env, snap(item("a")))
    put(env, snap(item("x")), env["sid2"], env["token2"])
    put(env, snap(item("a")))
    assert env["conn"].execute("SELECT COUNT(*) FROM items").fetchone()[0] == 2


def test_empty_snapshot_rejected_unless_allowed(env):
    put(env, snap(item("a")))
    assert put(env, snap()).status_code == 422
    assert env["conn"].execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    r = put(env, snap(allow_empty=True))
    assert r.status_code == 200 and r.json()["marked_missing"] == 1


def test_duplicate_keys_rejected(env):
    assert put(env, snap(item("a"), item("a"))).status_code == 422


def test_invalid_snapshot_leaves_catalog_untouched(env):
    put(env, snap(item("a")))
    bad = snap(item("b", releases=[{"label": "x", "delivery": "bogus"}]))
    assert put(env, bad).status_code == 422
    keys = [r[0] for r in env["conn"].execute("SELECT key FROM items WHERE missing_since IS NULL")]
    assert keys == ["a"]


def test_auth(env):
    c = env["client"]
    url = f"/api/v1/sources/{env['sid']}/snapshot"
    assert c.put(url, json=snap(item("a"))).status_code == 401
    assert put(env, snap(item("a")), token="wrong").status_code == 401
    assert put(env, snap(item("a")), token=env["token2"]).status_code == 403


def test_info_reports_version(env):
    from modules import app_info

    r = env["client"].get("/api/v1/info")
    assert r.status_code == 200
    assert r.json() == {"name": "HOARD", "version": app_info.__version__, "api": "v1"}


def test_health_answers_without_sign_in(env):
    from modules import app_info

    r = env["client"].get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": app_info.__version__}
    head = env["client"].head("/health")
    assert head.status_code == 200 and head.content == b""


def test_health_is_503_when_the_database_cannot_be_read(env):
    env["conn"].execute("PRAGMA foreign_keys = OFF")
    env["conn"].execute("DROP TABLE sources")
    env["conn"].commit()
    r = env["client"].get("/health")
    assert r.status_code == 503
    assert r.json()["status"] == "error"
    assert env["client"].head("/health").status_code == 503


def test_favicon_and_logo_are_served(env):
    r = env["client"].get("/favicon.ico")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/x-icon"
    page = env["client"].get("/").text
    assert 'rel="icon" href="/static/favicon.ico?v=' in page
    assert 'rel="apple-touch-icon"' in page
    assert '/static/logo.png?v=' in page


def test_sample_snapshot_file_is_valid(env):
    import json
    from pathlib import Path

    body = json.loads(Path("samples/snapshot.json").read_text(encoding="utf-8"))
    r = put(env, body)
    assert r.status_code == 200 and r.json()["added"] == 3


def scanned_now(env):
    # Both places were just scanned, so neither is due.
    with env["conn"]:
        env["conn"].execute("UPDATE sources SET last_snapshot_at = ?", (db.utcnow_iso(),))


def test_heartbeat(env):
    scanned_now(env)
    url = f"/api/v1/sources/{env['sid']}/heartbeat"
    assert env["client"].post(url).status_code == 401
    r = env["client"].post(url, headers={"Authorization": f"Bearer {env['token']}"})
    assert r.status_code == 200 and r.json() == {"rescan": False, "reason": None}
    row = env["conn"].execute("SELECT last_heartbeat_at FROM sources WHERE id=?",
                              (env["sid"],)).fetchone()
    assert row[0] is not None


def test_the_heartbeat_hands_out_a_rescan_once_and_only_to_its_source(env):
    scanned_now(env)
    with env["conn"]:
        env["conn"].execute("INSERT INTO rescans (source_id, requested_at) VALUES (?, '2026-12-05T12:00:00Z')",
                            (env["sid"],))

    def beat(sid, token):
        return env["client"].post(f"/api/v1/sources/{sid}/heartbeat",
                                  headers={"Authorization": f"Bearer {token}"}).json()["rescan"]

    assert beat(env["sid2"], env["token2"]) is False
    assert beat(env["sid"], env["token"]) is True
    assert beat(env["sid"], env["token"]) is False


def test_the_heartbeat_says_why_and_a_new_place_is_due_at_once(env):
    url = f"/api/v1/sources/{env['sid']}/heartbeat"
    headers = {"Authorization": f"Bearer {env['token']}"}
    assert env["client"].post(url, headers=headers).json() == {"rescan": True, "reason": "due"}
    assert env["client"].post(url, headers=headers).json() == {"rescan": False, "reason": None}
    with env["conn"]:
        env["conn"].execute("UPDATE rescans SET taken_at = NULL")  # the admin asks again
    assert env["client"].post(url, headers=headers).json() == {"rescan": True, "reason": "asked"}


def test_a_place_is_due_when_its_interval_is_up_and_a_failed_scan_waits_one_more(env, monkeypatch):
    from hoard import places

    monkeypatch.delenv("HOARD_SCAN_EVERY_MINUTES", raising=False)
    conn, sid = env["conn"], env["sid"]
    t0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    with conn:
        conn.execute("UPDATE sources SET last_snapshot_at = '2026-12-05T12:00:00Z', scan_every = 60 WHERE id = ?",
                     (sid,))
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=59)) is None
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=60)) == "due"
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=61)) is None  # taken: being scanned
    # No tree came (the share was asleep): tried again one interval after the scan was taken, not sooner.
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=119)) is None
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=120)) == "due"
    # A tree arrives: the taken scan is done and the interval counts from the tree.
    put(env, snap(item("a")))
    assert conn.execute("SELECT COUNT(*) FROM rescans").fetchone()[0] == 0
    stamp = db.parse_utc(conn.execute("SELECT last_snapshot_at FROM sources WHERE id = ?", (sid,)).fetchone()[0])
    assert places.take_scan(conn, sid, stamp + timedelta(minutes=59)) is None
    assert places.take_scan(conn, sid, stamp + timedelta(minutes=60)) == "due"
    # Without an interval of its own the default applies (HOARD_SCAN_EVERY_MINUTES, else 360).
    with conn:
        conn.execute("DELETE FROM rescans")
        conn.execute("UPDATE sources SET last_snapshot_at = '2026-12-05T12:00:00Z', scan_every = NULL")
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=359)) is None
    assert places.take_scan(conn, sid, t0 + timedelta(minutes=360)) == "due"
    monkeypatch.setenv("HOARD_SCAN_EVERY_MINUTES", "15")
    assert places.take_scan(conn, env["sid2"], t0 + timedelta(minutes=15)) == "due"


def test_a_place_scanned_only_on_rescan_and_other_agents_sources_are_never_due(env):
    from hoard import places

    conn = env["conn"]
    other, _ = create_source(conn, "single", "Steam")
    with conn:
        conn.execute("UPDATE sources SET scan_every = 0 WHERE id = ?", (env["sid"],))
    late = datetime(2030, 1, 1, tzinfo=UTC)
    assert places.take_scan(conn, env["sid"], late) is None and places.take_scan(conn, other, late) is None
    with conn:
        places.ask_scan(conn, env["sid"])
        places.ask_scan(conn, other)
    assert places.take_scan(conn, env["sid"], late) == "asked" and places.take_scan(conn, other, late) == "asked"
    assert places.due_at(None, None, 0) is None and places.due_at(None, None, 5) == places.NEVER


def test_an_agent_may_say_role_and_tag(env):
    releases = [{"label": "c", "delivery": "files", "role": "extra", "tag": "crack"},
                {"label": "u", "delivery": "files", "role": "update"}]
    assert put(env, snap(item("k", releases=releases))).status_code == 200
    rows = {r["label"]: (r["role"], r["tag"], r["decided_by"]) for r in env["conn"].execute("SELECT * FROM releases")}
    assert rows == {"c": ("extra", "crack", "agent"), "u": ("update", None, "agent")}


@pytest.mark.parametrize("release", [
    {"label": "x", "delivery": "files", "role": "update", "tag": "crack"},  # a tag only goes with an extra
    {"label": "x", "delivery": "files", "role": "patch"},  # not a role any more: an extra with tag patch
])
def test_bad_roles_and_tags_are_refused(env, release):
    assert put(env, snap(item("k", releases=[release]))).status_code == 422


def test_without_a_role_the_server_decides(env):
    releases = [{"label": "GOG", "delivery": "files", "folder": "GOG"},
                {"label": "u.exe", "delivery": "files", "folder": "Update"},
                {"label": "Game.NoCD.Crack-GRP", "delivery": "files", "origin": "Scene"}]
    assert put(env, snap(item("k", releases=releases))).status_code == 200
    rows = {r["label"]: (r["role"], r["tag"], r["origin"], r["decided_by"], r["rule"])
            for r in env["conn"].execute("SELECT * FROM releases")}
    # The rule text names the rule's number and what it matched.
    assert {k: v[:4] for k, v in rows.items()} == {"GOG": ("main", None, "GOG", "rule"),
                                                   "u.exe": ("update", None, None, "rule"),
                                                   "Game.NoCD.Crack-GRP": ("extra", "crack", "Scene", "rule")}
    assert rows["GOG"][4].endswith(" @GOG") and rows["Game.NoCD.Crack-GRP"][4].endswith(" word nocd")


def test_notes_are_replaced_with_each_snapshot_of_their_source(env):
    put(env, snap(item("k"), notes=[{"path": "Game/@P2P", "kind": "empty"}, {"path": "x.zip", "kind": "loose-file"}]))
    put(env, snap(item("o"), notes=[{"path": "Other", "kind": "empty"}]), env["sid2"], env["token2"])
    put(env, snap(item("k"), notes=[{"path": "x.zip", "kind": "loose-file", "message": "still there"}]))

    rows = env["conn"].execute("SELECT source_id, path, kind, message FROM notes ORDER BY source_id").fetchall()
    assert [tuple(r) for r in rows] == [(env["sid"], "x.zip", "loose-file", "still there"),
                                        (env["sid2"], "Other", "empty", None)]
