import asyncio

import pytest
from fastapi.responses import StreamingResponse
from test_download_log import rows
from test_files import site  # noqa: F401  (the fixture: a release folder, a single file, a store entry)

from hoard import db, download_log, transfers
from hoard.transfers import FollowedResponse, Transfers


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves by hand: clock[0] is the time in seconds."""
    now = [1000.0]
    monkeypatch.setattr(transfers.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def running(site):  # noqa: F811
    """Start a logged download of 1000 bytes on the site's app: (transfers, transfer, row id)."""
    state = site["client"].app.state
    conn = db.connect(state.db_path)
    with conn:
        row_id = conn.execute("INSERT INTO downloads (created_at, ip, who, kind, title, size_bytes) VALUES"
                              " (?, '10.0.0.5', 'laptop', 'file', 'Big Game', 1000)", (db.utcnow_iso(),)).lastrowid
    conn.close()
    return state.transfers, state.transfers.start(row_id, ("laptop", "10.0.0.5", "/dl/1/x"), 1000), row_id


def test_a_finished_download_gets_its_end(site):  # noqa: F811
    client, ids = site["client"], site["ids"]
    client.get(f"/dl/{ids['Release']}/a.txt")
    client.get(f"/dl/{ids['Release']}/sub")
    client.get(f"/zip/{site['item']}/main")
    for r in rows(site):
        assert r["finished_at"] >= r["created_at"] and r["sent_bytes"] == r["size_bytes"] and r["seconds"] >= 0
    assert client.app.state.transfers.progress() == {} and client.app.state.transfers.known == {}
    page = client.get("/admin/downloads").text
    assert page.count("Done in 0 s") == 3 and "In progress" not in page


def test_a_resume_goes_on_in_the_same_row(site):  # noqa: F811
    client, url = site["client"], f"/dl/{site['ids']['Release']}/a.txt"
    client.get(url, headers={"Range": "bytes=0-3"})
    assert rows(site)[0]["sent_bytes"] == 4
    assert "Stopped at 40%" in client.get("/admin/downloads").text
    # Another computer's range is not this download.
    client.get(url, headers={"Range": "bytes=4-", "X-Forwarded-For": "10.0.0.9"})
    assert rows(site)[0]["sent_bytes"] == 4
    # Two bytes come twice; they count once.
    client.get(url, headers={"Range": "bytes=2-"})
    assert [r["sent_bytes"] for r in rows(site)] == [10]
    assert "Done in" in client.get("/admin/downloads").text


def test_a_refused_range_does_not_open_a_download(site):  # noqa: F811
    client, url = site["client"], f"/dl/{site['ids']['Release']}/a.txt"
    client.get(url, headers={"Range": "bytes=0-3"})
    before = rows(site)
    assert client.get(url, headers={"Range": "bytes=99-"}).status_code == 416
    assert rows(site) == before


def test_speed_percent_and_time_left(running, clock):
    all_of_them, transfer, row_id = running
    part = all_of_them.open(transfer, 0)
    assert all_of_them.progress()[row_id].speed is None
    for _ in range(4):
        clock[0] += 1
        all_of_them.add(transfer, part, 100)
    p = all_of_them.progress()[row_id]
    assert (p.sent, p.percent, p.speed, p.seconds_left) == (400, 40, 100, 6)
    # A stalled download falls to nothing instead of keeping its last speed.
    clock[0] += 60
    p = all_of_them.progress()[row_id]
    assert p.speed == 0 and p.seconds_left is None


def test_the_pause_before_a_resume_does_not_count_as_time(site, running, clock):  # noqa: F811
    all_of_them, transfer, _ = running
    for start in (0, 500):
        part = all_of_them.open(transfer, start)
        clock[0] += 5
        all_of_them.add(transfer, part, 500)
        all_of_them.close(transfer, part)
        clock[0] += 3600
    assert rows(site)[0]["seconds"] == 10 and rows(site)[0]["sent_bytes"] == 1000
    assert "Done in 10 s, 100 B/s" in site["client"].get("/admin/downloads").text


def test_parallel_parts_are_one_download(site, running, clock):  # noqa: F811
    all_of_them, transfer, row_id = running
    a, b = all_of_them.open(transfer, 0), all_of_them.open(transfer, 500)
    all_of_them.add(transfer, a, 500)
    all_of_them.close(transfer, a)
    assert rows(site)[0]["finished_at"] is None and all_of_them.progress()[row_id].percent == 50
    all_of_them.add(transfer, b, 500)
    all_of_them.close(transfer, b)
    assert rows(site)[0]["sent_bytes"] == 1000 and all_of_them.progress() == {}


def test_the_page_shows_a_running_download_and_reloads_when_it_ends(site, running, clock):  # noqa: F811
    client = site["client"]
    all_of_them, transfer, row_id = running
    part = all_of_them.open(transfer, 0)
    clock[0] += 2
    all_of_them.add(transfer, part, 250)
    page = client.get("/admin/downloads").text
    assert "In progress" in page and '<progress value="250" max="1000"' in page and "<strong>25%</strong>" in page
    assert "125 B/s" in page and "about 6 s left" in page and page.count("Big Game</span>") == 1
    url = f"/admin/downloads/running?version={all_of_them.version}"
    assert "HX-Refresh" not in client.get(url).headers
    # Delete all leaves the running one, so its end still has a row.
    client.post("/admin/downloads/clear")
    assert [r["id"] for r in rows(site)] == [row_id]
    all_of_them.close(transfer, part)
    assert client.get(url).headers["HX-Refresh"] == "true"
    page = client.get("/admin/downloads").text
    assert "In progress" not in page and "Stopped at 25%" in page


def test_the_running_section_is_for_the_admin(site, monkeypatch):  # noqa: F811
    from hoard import admin_auth

    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.USER_ROLE)
    r = site["client"].get("/admin/downloads/running?version=0", follow_redirects=False)
    assert r.status_code in (303, 403)


def test_a_client_that_hangs_up_is_recorded_as_stopped(site, running):  # noqa: F811
    all_of_them, transfer, _ = running

    async def scenario():
        """Send 300 of 1000 bytes, then disconnect while the server waits for more."""
        gone = asyncio.Event()

        async def body():
            yield b"x" * 300
            gone.set()
            await asyncio.sleep(60)

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        response = FollowedResponse(StreamingResponse(body()), all_of_them, transfer)
        await asyncio.wait_for(response({"type": "http", "method": "GET"}, receive, send), 5)

    asyncio.run(scenario())
    assert rows(site)[0]["sent_bytes"] == 300 and rows(site)[0]["finished_at"]


def test_old_stopped_downloads_are_forgotten(clock, tmp_path):
    t = Transfers(str(tmp_path / "x.sqlite3"))
    t.start(1, ("a", "b", "c"), 10)
    clock[0] += transfers.RESUME_WITHIN + 1
    t.start(2, ("d", "e", "f"), 10)
    assert list(t.known) == [("d", "e", "f")]


@pytest.mark.parametrize("seconds, text", [(0.2, "0 s"), (59.6, "1 min 0 s"), (725, "12 min 5 s"), (7400, "2 h 3 min")])
def test_span(seconds, text):
    assert download_log.span(seconds) == text
