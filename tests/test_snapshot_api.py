from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def item(key, title="Game", **kw):
    return {"key": key, "category": "games", "subcategory": "GOG", "title": title, **kw}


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


def test_snapshot_stores_item_and_versions(env):
    body = snap(item("gog:qomp", "qomp", external_ids={"gog": "1"}, versions=[
        {"label": "GOG installer 1.0", "kind": "files",
         "location": {"type": "server_path", "path": "/srv/Storage1/qomp/@GOG"},
         "size_bytes": 123}]))
    r = put(env, body)
    assert r.status_code == 200
    assert r.json() == {"added": 1, "updated": 0, "marked_missing": 0, "purged": 0}
    v = env["conn"].execute("SELECT * FROM versions").fetchone()
    assert (v["label"], v["kind"], v["size_bytes"]) == ("GOG installer 1.0", "files", 123)


def test_second_snapshot_updates_and_replaces_versions(env):
    v = {"label": "a", "kind": "files"}
    put(env, snap(item("k", versions=[v, {"label": "b", "kind": "files"}])))
    r = put(env, snap(item("k", "New title", versions=[v])))
    assert r.json()["updated"] == 1
    assert env["conn"].execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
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
    bad = snap(item("b", versions=[{"label": "x", "kind": "bogus"}]))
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


def test_sample_snapshot_file_is_valid(env):
    import json
    from pathlib import Path

    body = json.loads(Path("samples/snapshot.json").read_text(encoding="utf-8"))
    r = put(env, body)
    assert r.status_code == 200 and r.json()["added"] == 3


def test_heartbeat(env):
    url = f"/api/v1/sources/{env['sid']}/heartbeat"
    assert env["client"].post(url).status_code == 401
    r = env["client"].post(url, headers={"Authorization": f"Bearer {env['token']}"})
    assert r.status_code == 204
    row = env["conn"].execute("SELECT last_heartbeat_at FROM sources WHERE id=?",
                              (env["sid"],)).fetchone()
    assert row[0] is not None


def test_crack_and_doc_roles_are_accepted(env):
    versions = [{"label": "Crack: c", "kind": "files", "role": "crack"},
                {"label": "Dox: d", "kind": "files", "role": "doc"}]
    assert put(env, snap(item("k", versions=versions))).status_code == 200
    roles = {r["role"] for r in env["conn"].execute("SELECT role FROM versions")}
    assert roles == {"crack", "doc"}
