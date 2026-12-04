"""Phone notifications through ntfy: after a scan with news, one message with what is new.

A self-hosted ntfy (private) and the public ntfy.sh differ only in the server address; HOARD_NTFY_MINIMAL sends
counts only. Sending runs in its own thread and remembers what was sent, so a slow or missing ntfy never holds up
a snapshot, and what could not be sent goes out with the next message.
"""
import logging
import os
import sqlite3
import threading
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import quote

import requests

from . import db, events

log = logging.getLogger("hoard.notify")
# Lines in one message; ntfy turns a message over 4096 bytes into an attachment.
MAX_LINES = 15
MAX_BYTES = 3500
# Events older than this are never sent: turning notifications on does not send the whole history.
FRESH = timedelta(days=1)
RETRY_SECONDS = 600
IDLE_SECONDS = 3600
# How the page's labels are counted in a title: "2 new games, 1 update".
PLURALS = {"New game": ("new game", "new games"), "New movie": ("new movie", "new movies"),
           "New show": ("new show", "new shows"), "New season": ("new season", "new seasons"),
           "New episodes": ("season with new episodes", "seasons with new episodes"),
           "Update": ("update", "updates"), "DLC": ("DLC", "DLCs"),
           "Patch": ("patch", "patches"), "New version": ("new version", "new versions")}


class NotifyError(Exception):
    """Sending failed; the message never includes the token."""


class Notifier(Protocol):
    """Something that delivers a message: ntfy now, maybe e-mail or a webhook later."""

    def send(self, title: str, message: str, click: str | None = None) -> None:
        """Deliver one message, or raise NotifyError."""
        ...


class Ntfy:
    """Publish to one ntfy topic with a plain POST (the message is the body, the rest are headers)."""

    def __init__(self, url: str, topic: str, token: str | None = None,
                 session: requests.Session | None = None) -> None:
        """Keep the server, topic and optional access token (tk_...)."""
        self.url, self.topic, self._token = url.rstrip("/"), topic, token
        self.has_token = token is not None
        self._http = session or requests.Session()

    def send(self, title: str, message: str, click: str | None = None) -> None:
        """Publish the message; the title and link go in headers, so they must be plain ASCII."""
        headers = {"Title": title, "Tags": "video_game"}
        if click:
            headers["Click"] = click
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            r = self._http.post(f"{self.url}/{quote(self.topic, safe='')}", data=message.encode("utf-8"),
                                headers=headers, timeout=20)
        except requests.RequestException as e:
            raise NotifyError(f"ntfy at {self.url} could not be reached ({type(e).__name__})") from None
        if r.status_code >= 300:
            raise NotifyError(f"ntfy at {self.url} answered HTTP {r.status_code}")


def settings() -> tuple[Ntfy, bool, str | None] | None:
    """Return the notifier, the minimal flag and the page link from the environment, or None when not set up."""
    url, topic = os.environ.get("HOARD_NTFY_URL", "").strip(), os.environ.get("HOARD_NTFY_TOPIC", "").strip()
    if not url or not topic:
        return None
    minimal = os.environ.get("HOARD_NTFY_MINIMAL", "").strip().lower() in ("1", "true", "yes", "on")
    page = os.environ.get("HOARD_URL", "").strip().rstrip("/")
    return Ntfy(url, topic, os.environ.get("HOARD_NTFY_TOKEN", "").strip() or None), minimal, page or None


def counted(labels: Counter[str]) -> str:
    """Return the counts as text in a fixed order (new games first): '2 new games, 1 update'."""
    order = list(PLURALS)
    parts = []
    for name, n in sorted(labels.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)):
        one, many = PLURALS.get(name, (name.lower(), name.lower() + "s"))
        parts.append(f"{n} {one if n == 1 else many}")
    return ", ".join(parts)


def summary(rows: list[sqlite3.Row], minimal: bool) -> tuple[str, str]:
    """Return the title and text of one message about these events (titles left out when minimal)."""
    counts = counted(Counter(events.label(r) for r in rows))
    if minimal:
        return "HOARD", f"{counts}."
    lines = [f"{events.label(r)}: {r['title']}" + (f" ({r['version']})" if r["version"] else "")
             for r in rows[:MAX_LINES]]
    if len(rows) > MAX_LINES:
        lines.append(f"and {len(rows) - MAX_LINES} more")
    text = "\n".join(lines)
    if len(text.encode("utf-8")) > MAX_BYTES:
        text = text.encode("utf-8")[:MAX_BYTES].decode("utf-8", "ignore") + "\n..."
    # The title goes in a header: counts and plain words only, never a game's name.
    return f"HOARD: {counts}", text


def deliver(conn: sqlite3.Connection, notifier: Notifier, minimal: bool = False, page: str | None = None,
            now: datetime | None = None) -> int:
    """Send every news event not sent yet in one message and return how many it held (0: nothing to send)."""
    cutoff = db.utcnow_iso((now or datetime.now(UTC)) - FRESH)
    with conn:
        conn.execute("UPDATE events SET sent = 1 WHERE sent = 0 AND created_at < ?", (cutoff,))
    marks = ",".join("?" * len(events.NOTIFY_TYPES))
    rows = conn.execute(f"SELECT * FROM events WHERE sent = 0 AND type IN ({marks}) ORDER BY id",
                        events.NOTIFY_TYPES).fetchall()
    last = conn.execute("SELECT MAX(id) FROM events WHERE sent = 0").fetchone()[0]
    if rows:
        title, text = summary(rows, minimal)
        notifier.send(title, text, f"{page}/updates" if page else None)
    if last is not None:
        # Missing items are never sent, but they are done with too.
        with conn:
            conn.execute("UPDATE events SET sent = 1 WHERE sent = 0 AND id <= ?", (last,))
    return len(rows)


class Sender:
    """The thread that sends news after each snapshot; poke() wakes it, a failure waits and tries again."""

    def __init__(self, db_path: str, notifier: Notifier, minimal: bool, page: str | None) -> None:
        """Prepare the thread; start() runs it."""
        self.db_path, self.notifier, self.minimal, self.page = db_path, notifier, minimal, page
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name="hoard-notify", daemon=True)

    def start(self) -> None:
        """Start sending."""
        self._thread.start()

    def poke(self) -> None:
        """Send now instead of at the next round."""
        self._wake.set()

    def stop(self) -> None:
        """Ask the thread to end and wait briefly for it."""
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        """Send what is new, then wait for the next poke; after a failure wait RETRY_SECONDS (or a poke)."""
        while not self._stop.is_set():
            wait = IDLE_SECONDS
            try:
                with closing(db.connect(self.db_path)) as conn:
                    sent = deliver(conn, self.notifier, self.minimal, self.page)
                if sent:
                    log.info("Sent a notification about %d events", sent)
            except NotifyError as e:
                log.warning("Notification not sent: %s", e)
                wait = RETRY_SECONDS
            except Exception:
                log.exception("Notification failed")
                wait = RETRY_SECONDS
            self._wake.wait(wait)
            self._wake.clear()


def start_sender(db_path: str) -> Sender | None:
    """Start the sending thread if ntfy is set up (HOARD_NTFY_URL and HOARD_NTFY_TOPIC); otherwise return None."""
    found = settings()
    if found is None:
        return None
    # uvicorn sets up only its own loggers; without a handler nothing from here would be shown.
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    sender = Sender(db_path, *found)
    sender.start()
    return sender
