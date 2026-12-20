import os

import pytest
from fastapi.testclient import TestClient

from hoard import db
from hoard.admin import create_source
from hoard.main import create_app


def write(path, data=b"hello world"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def release(label, path, is_dir, delivery="files", role="main"):
    return {"label": label, "delivery": delivery, "role": role, "file_count": 1,
            "location": {"type": "server_path", "path": str(path), "is_dir": is_dir}}


@pytest.fixture
def site(tmp_path):
    """A release folder with a nested folder, a single-file release and a store entry."""
    root = tmp_path / "share" / "Game"
    write(root / "Release" / "a.txt", b"0123456789")
    write(root / "Release" / "sub" / "b.txt", b"bee")
    write(root / "Release" / "sub" / "deeper" / "c.txt", b"sea")
    write(root / "single.zip", b"ZIPDATA")
    write(tmp_path / "secret.txt", b"top secret")

    path = str(tmp_path / "t.sqlite3")
    client = TestClient(create_app(path))
    conn = db.connect(path)
    sid, token = create_source(conn, "folder", "Local")
    body = {"generated_at": "2026-10-24T18:00:00Z", "items": [{
        "key": "g", "category": "games", "title": "Game", "releases": [
            release("Release", root / "Release", True),
            release("single.zip", root / "single.zip", False),
            {"label": "Steam", "delivery": "store"}]}]}
    r = client.put(f"/api/v1/sources/{sid}/snapshot", json=body,
                   headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    ids = {r["label"]: r["id"] for r in conn.execute("SELECT id, label FROM releases")}
    item = conn.execute("SELECT id FROM items").fetchone()[0]
    conn.close()
    return {"client": client, "ids": ids, "item": item, "tmp": tmp_path, "root": root}


def fake_request():
    """A request the download route can log (no cookie, no Range header)."""
    from starlette.requests import Request

    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": ("127.0.0.1", 1)})


def test_list_top_level_folders_first(site):
    r = site["client"].get(f"/r/{site['ids']['Release']}/list")
    assert r.status_code == 200
    html = r.text
    assert html.index(">sub<") < html.index(">a.txt<")  # folders before files
    assert f'hx-get="/r/{site["ids"]["Release"]}/list?path=sub"' in html
    assert f'href="/dl/{site["ids"]["Release"]}/a.txt"' in html


def test_list_nested_folder(site):
    r = site["client"].get(f"/r/{site['ids']['Release']}/list", params={"path": "sub"})
    assert ">b.txt<" in r.text and ">deeper<" in r.text and ">a.txt<" not in r.text
    assert f'hx-get="/r/{site["ids"]["Release"]}/list?path=sub/deeper"' in r.text
    assert "3 B" in r.text


def test_list_empty_folder(site):
    (site["root"] / "Release" / "empty").mkdir()
    r = site["client"].get(f"/r/{site['ids']['Release']}/list", params={"path": "empty"})
    assert "Empty folder" in r.text


BAD_PATHS = ["..", "../secret.txt", "../../Game/../secret.txt", "sub/../../..", "../../..", "nope",
             "sub/../../../secret.txt", "..\\secret.txt"]


@pytest.mark.parametrize("bad", BAD_PATHS)
def test_list_refuses_paths_outside_or_missing(site, bad):
    vid = site["ids"]["Release"]
    assert site["client"].get(f"/r/{vid}/list", params={"path": bad}).status_code == 404


@pytest.mark.parametrize("bad", BAD_PATHS)
def test_download_refuses_paths_outside_or_missing(site, bad):
    # Called directly: an HTTP client tidies ".." out of the URL before the server sees it.
    from fastapi import HTTPException

    from hoard import files

    conn = db.connect(site["client"].app.state.db_path)
    try:
        with pytest.raises(HTTPException) as err:
            files.download(fake_request(), site["ids"]["Release"], bad, conn)
    finally:
        conn.close()
    assert err.value.status_code == 404


def test_absolute_path_cannot_escape(site):
    from fastapi import HTTPException

    from hoard import files

    outside = str(site["tmp"] / "secret.txt").replace("\\", "/")
    conn = db.connect(site["client"].app.state.db_path)
    try:
        with pytest.raises(HTTPException) as err:
            files.download(fake_request(), site["ids"]["Release"], outside, conn)
    finally:
        conn.close()
    assert err.value.status_code == 404


def test_symlink_pointing_outside_is_refused(site):
    link = site["root"] / "Release" / "evil"
    try:
        os.symlink(site["tmp"] / "secret.txt", link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available here")
    vid = site["ids"]["Release"]
    assert site["client"].get(f"/dl/{vid}/evil").status_code == 404
    assert ">evil<" not in site["client"].get(f"/r/{vid}/list").text  # not even listed


def test_download_file_has_filename_and_content(site):
    r = site["client"].get(f"/dl/{site['ids']['Release']}/sub/b.txt")
    assert r.status_code == 200 and r.content == b"bee"
    assert "attachment" in r.headers["content-disposition"]
    assert "b.txt" in r.headers["content-disposition"]


def test_download_supports_range_requests(site):
    vid = site["ids"]["Release"]
    r = site["client"].get(f"/dl/{vid}/a.txt", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206
    assert r.content == b"2345"
    assert r.headers["content-range"] == "bytes 2-5/10"
    assert site["client"].get(f"/dl/{vid}/a.txt").headers["accept-ranges"] == "bytes"


def test_single_file_release_downloads_without_a_path(site):
    r = site["client"].get(f"/dl/{site['ids']['single.zip']}/")
    assert r.status_code == 200 and r.content == b"ZIPDATA"


def test_folder_downloads_as_one_stored_zip_with_exact_length(site):
    import io
    import zipfile

    r = site["client"].get(f"/dl/{site['ids']['Release']}/sub")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert int(r.headers["content-length"]) == len(r.content)
    assert 'filename="sub.zip"' in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == ["sub/b.txt", "sub/deeper/c.txt"]
        assert z.read("sub/b.txt") == b"bee"


def test_whole_release_zip_is_named_after_the_folder(site):
    r = site["client"].get(f"/dl/{site['ids']['Release']}/")
    assert 'filename="Release.zip"' in r.headers["content-disposition"]


def test_empty_folder_has_nothing_to_zip(site):
    (site["root"] / "Release" / "empty").mkdir()
    assert site["client"].get(f"/dl/{site['ids']['Release']}/empty").status_code == 404


def test_unreadable_share_answers_503_before_sending(site, monkeypatch):
    from hoard import zipstream

    def boom(*_a):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(zipstream, "collect", boom)
    assert site["client"].get(f"/dl/{site['ids']['Release']}/sub").status_code == 503


def test_section_zip_has_one_top_folder_per_release(site):
    import io
    import zipfile

    r = site["client"].get(f"/zip/{site['item']}/main")
    assert r.status_code == 200 and int(r.headers["content-length"]) == len(r.content)
    assert "Game - Game.zip" in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == ["Release/a.txt", "Release/sub/b.txt",
                                        "Release/sub/deeper/c.txt", "single.zip"]


def test_section_zip_unknown_item_or_role_is_404(site):
    c = site["client"]
    assert c.get("/zip/9999/main").status_code == 404
    assert c.get(f"/zip/{site['item']}/nonsense").status_code == 404
    assert c.get(f"/zip/{site['item']}/dlc").status_code == 404  # no such releases


def test_unknown_and_store_releases_are_404(site):
    c = site["client"]
    assert c.get("/dl/9999/x").status_code == 404
    assert c.get("/r/9999/list").status_code == 404
    assert c.get(f"/dl/{site['ids']['Steam']}/").status_code == 404
    assert c.get(f"/r/{site['ids']['Steam']}/list").status_code == 404


def test_listing_a_file_is_404(site):
    r = site["client"].get(f"/r/{site['ids']['Release']}/list", params={"path": "a.txt"})
    assert r.status_code == 404


def test_missing_share_shows_a_message_not_an_error(site, monkeypatch):
    from hoard import files

    def boom(*_a):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(files, "list_dir", boom)
    r = site["client"].get(f"/r/{site['ids']['Release']}/list")
    assert r.status_code == 200 and "Cannot read this folder" in r.text


def test_item_page_rows_expand_for_folders_and_link_files(site):
    html = site["client"].get(f"/games/{site['item']}").text
    ids = site["ids"]
    assert f'<details class="node" hx-get="/r/{ids["Release"]}/list?path="' in html
    assert f'href="/dl/{ids["single.zip"]}/"' in html  # file release: direct link, no expander
    assert f'href="/zip/{site["item"]}/main"' in html  # the section's "Download all as zip"
    assert "aria2c" not in html and "wget" not in html  # one plain Download button per file
    steam_row = html[html.index(">Steam<"):]
    assert "Nothing to download from the server" in steam_row


def test_htmx_is_served_locally(site):
    r = site["client"].get("/static/htmx.min.js")
    assert r.status_code == 200 and b"htmx" in r.content


def test_a_release_limited_to_some_files_lists_zips_and_serves_only_those(site):
    import io
    import zipfile

    from hoard.schemas import SnapshotIn
    from hoard.snapshot import apply_snapshot

    shared = site["root"] / "@GOG"
    for name in ("game.exe", "game-1.bin", "dlc.exe", "dlc.exe.md5"):
        write(shared / name, name.encode())
    only = {"type": "server_path", "path": str(shared), "is_dir": True, "only": ["dlc.exe", "dlc.exe.md5"]}
    body = {"generated_at": "2026-10-25T18:00:00Z", "items": [{
        "key": "g", "category": "games", "title": "Game",
        "releases": [{**release("DLC (v1)", shared, True, role="dlc"), "location": only}]}]}
    conn = db.connect(str(site["tmp"] / "t.sqlite3"))
    try:
        apply_snapshot(conn, conn.execute("SELECT id FROM sources").fetchone()[0], SnapshotIn.model_validate(body))
        rid, item = conn.execute("SELECT id, item_id FROM releases WHERE label = 'DLC (v1)'").fetchone()
    finally:
        conn.close()
    client = site["client"]

    listing = client.get(f"/r/{rid}/list").text
    assert ">dlc.exe<" in listing and ">dlc.exe.md5<" in listing and ">game.exe<" not in listing
    assert client.get(f"/dl/{rid}/dlc.exe").content == b"dlc.exe"
    assert client.get(f"/dl/{rid}/game.exe").status_code == 404
    assert client.get(f"/r/{rid}/list", params={"path": "game-1.bin"}).status_code == 404
    for url in (f"/dl/{rid}/", f"/zip/{item}/dlc"):
        with zipfile.ZipFile(io.BytesIO(client.get(url).content)) as z:
            assert sorted(z.namelist()) == ["DLC (v1)/dlc.exe", "DLC (v1)/dlc.exe.md5"]
