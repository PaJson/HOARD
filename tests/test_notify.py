import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests
from fastapi.testclient import TestClient

from hoard import admin, db, events, notify
from hoard.admin import create_source
from hoard.main import create_app
from hoard.notify import NotifyError, Ntfy, deliver, summary
from hoard.schemas import SnapshotIn
from hoard.snapshot import apply_snapshot


def release(label, kind):
    """A release of a role, or an extra with this tag (crack, patch)."""
    if kind in ("main", "dlc", "update", "extra"):
        return {"label": label, "delivery": "files", "role": kind}
    return {"label": label, "delivery": "files", "role": "extra", "tag": kind}


def item(key, releases=()):
    return {"key": key, "category": "games", "title": key.title(),
            "releases": [release(label, kind) for label, kind in releases]}


def snap(*items):
    return SnapshotIn.model_validate({"generated_at": "2026-12-03T18:00:00Z", "items": list(items),
                                      "allow_empty": True})


class FakeNotifier:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, title, message, click=None):
        if self.fail:
            raise NotifyError("ntfy at http://x answered HTTP 502")
        self.sent.append((title, message, click))


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "t.sqlite3")
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


def news(conn, *keys):
    """Make a baseline, then a snapshot that adds these games and an update to the first baseline game."""
    sid, _ = create_source(conn, "folder", "Local")
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main")]), item("gone")))
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main"), ("Hades.Update.v2-GOG", "update")]),
                                   *(item(k) for k in keys)))
    return sid


def test_one_message_for_the_news_and_nothing_twice(conn):
    news(conn, "balatro", "celeste")
    fake = FakeNotifier()
    assert deliver(conn, fake, page="https://hoard.lan") == 3
    title, text, click = fake.sent[0]
    assert title == "HOARD: 2 new games, 1 update"
    assert text.splitlines() == ["Update: Hades (Hades.Update.v2-GOG)", "New game: Balatro", "New game: Celeste"]
    assert click == "https://hoard.lan/updates"
    # Everything is marked sent, the missing game too, so the next round sends nothing.
    assert deliver(conn, fake) == 0 and len(fake.sent) == 1
    assert conn.execute("SELECT COUNT(*) FROM events WHERE sent = 0").fetchone()[0] == 0


def test_minimal_messages_name_no_game(conn):
    news(conn, "balatro")
    fake = FakeNotifier()
    deliver(conn, fake, minimal=True)
    assert fake.sent == [("HOARD", "1 new game, 1 update.", None)]


def show(seasons):
    return {"key": "alf", "category": "tv", "title": "ALF", "fields": {"season_episodes": seasons},
            "releases": [{"label": f"Season {n} · {c} episodes", "delivery": "files"} for n, c in seasons.items()]}


def test_a_show_counts_new_seasons_and_seasons_with_new_episodes(conn):
    sid, _ = create_source(conn, "folder", "Local")
    apply_snapshot(conn, sid, snap(show({"1": 2, "2": 1})))
    apply_snapshot(conn, sid, snap(show({"1": 3, "2": 2, "3": 1})))
    fake = FakeNotifier()
    deliver(conn, fake)
    title, text, _ = fake.sent[0]
    assert title == "HOARD: 1 new season, 2 seasons with new episodes"
    assert text.splitlines() == ["New episodes: ALF (Season 1 · 3 episodes, 1 new)",
                                 "New episodes: ALF (Season 2 · 2 episodes, 1 new)",
                                 "New season: ALF (Season 3 · 1 episode)"]


def test_skipped_kinds_are_not_sent_but_marked_sent(conn):
    sid, _ = create_source(conn, "folder", "Local")
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main")])))
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main"), ("Hades.Crack", "crack"),
                                                  ("Hades.Update", "update")]), item("balatro")))
    fake = FakeNotifier()
    assert deliver(conn, fake, skip=notify.DEFAULT_SKIP) == 2
    assert fake.sent[0][0] == "HOARD: 1 new game, 1 update"
    assert conn.execute("SELECT COUNT(*) FROM events WHERE sent = 0").fetchone()[0] == 0
    # Only skipped news: nothing is sent, and it is not sent later either.
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main"), ("Hades.Crack", "crack"),
                                                  ("Hades.Update", "update"), ("Hades.Trainer", "extra")]),
                                   item("balatro")))
    assert deliver(conn, fake, skip=notify.DEFAULT_SKIP) == 0 and len(fake.sent) == 1
    assert deliver(conn, fake) == 0 and len(fake.sent) == 1


def test_a_skip_list_may_name_tags(conn):
    sid, _ = create_source(conn, "folder", "Local")
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main")])))
    apply_snapshot(conn, sid, snap(item("hades", [("Hades-GOG", "main"), ("Hades.Crack", "crack"),
                                                  ("Hades.Trainer", "extra")])))
    fake = FakeNotifier()
    # Only the crack is left out: the untagged extra goes.
    assert deliver(conn, fake, skip=frozenset({"crack"})) == 1
    assert fake.sent[0][0] == "HOARD: 1 extra"


def test_a_failed_send_is_tried_again(conn):
    news(conn, "balatro")
    with pytest.raises(NotifyError):
        deliver(conn, FakeNotifier(fail=True))
    fake = FakeNotifier()
    assert deliver(conn, fake) == 2 and len(fake.sent) == 1


def test_old_news_is_not_sent_when_notifications_are_turned_on(conn):
    news(conn, "balatro")
    fake = FakeNotifier()
    assert deliver(conn, fake, now=datetime.now(UTC) + timedelta(days=2)) == 0 and fake.sent == []


def test_the_message_names_a_game_as_a_person_would(conn):
    # The folder says "Cyclopean- The Great Abyss" (Windows has no ':'); the message and the page say "Cyclopean: ...".
    sid, _ = create_source(conn, "folder", "Local")
    apply_snapshot(conn, sid, snap(item("gone")))
    apply_snapshot(conn, sid, snap(item("gone"), item("cyclopean- the great abyss"), item("half-life")))
    fake = FakeNotifier()
    deliver(conn, fake)
    assert fake.sent[0][1].splitlines() == ["New game: Cyclopean: The Great Abyss", "New game: Half-Life"]
    # A purged item keeps its stored title, written the same way.
    row = conn.execute("SELECT * FROM events WHERE title = 'Cyclopean- The Great Abyss'").fetchone()
    conn.execute("DELETE FROM items WHERE id = ?", (row["item_id"],))
    assert events.display_title(conn, row) == "Cyclopean: The Great Abyss"


def test_a_long_list_is_cut(conn, monkeypatch):
    news(conn, *(f"game{i:02}" for i in range(20)))
    fake = FakeNotifier()
    deliver(conn, fake)
    lines = fake.sent[0][1].splitlines()
    assert len(lines) == notify.MAX_LINES + 1 and lines[-1] == "and 6 more"
    # Very long names are cut to stay under ntfy's 4096 bytes.
    rows = [{"type": "new_item", "category": "games", "role": None, "title": "é" * 3000, "release": None,
             "item_id": None}] * 3
    _, text = summary(conn, rows, False)  # type: ignore[arg-type]
    assert len(text.encode("utf-8")) <= notify.MAX_BYTES + 4 and text.endswith("...")


# --- The ntfy client ---------------------------------------------------------------------------------------------

class FakeSession:
    def __init__(self, status=200, error=None):
        self.calls, self.status, self.error = [], status, error

    def post(self, url, data, headers, timeout):
        self.calls.append((url, data, headers))
        if self.error:
            raise self.error
        return type("R", (), {"status_code": self.status})()


def test_ntfy_posts_the_message_to_the_topic():
    s = FakeSession()
    ntfy = Ntfy("https://ntfy.example/", "hoard topic", "tk_secret", session=s)  # type: ignore[arg-type]
    ntfy.send("HOARD: 1 new game", "Næst", "https://h/updates")
    url, data, headers = s.calls[0]
    assert url == "https://ntfy.example/hoard%20topic" and data == "Næst".encode()
    assert headers == {"Title": "HOARD: 1 new game", "Tags": "video_game", "Click": "https://h/updates",
                       "Authorization": "Bearer tk_secret"}


@pytest.mark.parametrize("session", [FakeSession(status=403), FakeSession(error=requests.ConnectionError("tk_x"))])
def test_ntfy_errors_never_show_the_token(session):
    with pytest.raises(NotifyError) as e:
        Ntfy("https://ntfy.example", "t", "tk_secret", session=session).send("a", "b")  # type: ignore[arg-type]
    assert "tk_" not in str(e.value) and "ntfy.example" in str(e.value)


def test_ntfy_against_a_real_http_server():
    got = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            got["path"], got["headers"] = self.path, dict(self.headers)
            got["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id":"x"}')

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        Ntfy(f"http://127.0.0.1:{server.server_port}", "hoard", "tk_abc").send("HOARD: 1 update", "Update: Ñandú")
    finally:
        server.server_close()
    assert got["path"] == "/hoard" and got["body"].decode("utf-8") == "Update: Ñandú"
    assert got["headers"]["Title"] == "HOARD: 1 update" and got["headers"]["Authorization"] == "Bearer tk_abc"


def test_settings_come_from_the_environment(monkeypatch):
    for name in ("HOARD_NTFY_URL", "HOARD_NTFY_TOPIC", "HOARD_NTFY_TOKEN", "HOARD_NTFY_MINIMAL", "HOARD_URL",
                 "HOARD_NTFY_SKIP"):
        monkeypatch.delenv(name, raising=False)
    assert notify.settings() is None
    monkeypatch.setenv("HOARD_NTFY_URL", "https://ntfy.sh")
    assert notify.settings() is None  # a topic is needed too
    monkeypatch.setenv("HOARD_NTFY_TOPIC", "hoard-x")
    monkeypatch.setenv("HOARD_NTFY_MINIMAL", "yes")
    monkeypatch.setenv("HOARD_URL", "https://hoard.lan/")
    found = notify.settings()
    assert found is not None
    assert (found.ntfy.url, found.ntfy.topic, found.minimal, found.page) == ("https://ntfy.sh", "hoard-x", True,
                                                                             "https://hoard.lan")
    assert found.skip == notify.DEFAULT_SKIP
    monkeypatch.setenv("HOARD_NTFY_SKIP", " Crack, episode ,")
    assert notify.settings().skip == {"crack", "episode"}  # type: ignore[union-attr]


def test_the_skip_list():
    assert notify.skip_list(None) == notify.skip_list("") == notify.skip_list(" , ") == notify.DEFAULT_SKIP
    assert notify.skip_list("none") == notify.skip_list("NONE") == frozenset()
    assert notify.skip_list("patch,dlc") == {"patch", "dlc"}


def test_test_notify_command(monkeypatch, capsys):
    monkeypatch.setattr(notify, "settings", lambda: None)
    assert admin.test_notify() == 1
    s = FakeSession()
    monkeypatch.setattr(notify, "settings", lambda: notify.Settings(Ntfy("https://ntfy.sh", "secret-topic", session=s), True, None))  # type: ignore[arg-type]
    assert admin.test_notify() == 0
    out = capsys.readouterr().out
    assert "secret-topic" not in out and s.calls[0][0] == "https://ntfy.sh/secret-topic"


# --- The thread and the server ---------------------------------------------------------------------------------

def test_the_sender_thread_sends_after_a_poke(conn, tmp_path):
    fake = FakeNotifier()
    sender = notify.Sender(str(tmp_path / "t.sqlite3"), fake, False, None)
    sender.start()
    try:
        news(conn, "balatro")
        sender.poke()
        deadline = time.monotonic() + 5
        while not fake.sent and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        sender.stop()
    assert fake.sent and fake.sent[0][0] == "HOARD: 1 new game, 1 update"


def test_no_sender_without_settings_and_a_snapshot_pokes_it(tmp_path, monkeypatch):
    monkeypatch.delenv("HOARD_NTFY_URL", raising=False)
    assert notify.start_sender(str(tmp_path / "x.sqlite3")) is None
    path = str(tmp_path / "t.sqlite3")
    app = create_app(path)
    with TestClient(app) as client:
        poked = []
        app.state.sender = type("S", (), {"poke": lambda self: poked.append(1), "stop": lambda self: None})()
        c = db.connect(path)
        sid, token = create_source(c, "folder", "Local")
        c.close()
        r = client.put(f"/api/v1/sources/{sid}/snapshot", headers={"Authorization": f"Bearer {token}"},
                       json={"generated_at": "2026-12-03T18:00:00Z", "items": [item("a")]})
        assert r.status_code == 200 and poked == [1]
