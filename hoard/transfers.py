"""Follow the downloads that are running: how much was sent, how fast, and when each one ended.

The running numbers live in memory and only the end is written to the download log, so sending a big file does not
write to the database all the time. After a restart of the server a running download has no recorded end.
"""
import sqlite3
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from threading import Lock

import anyio
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from . import db

# The current speed is measured over the last seconds; a sample is kept at most this often.
WINDOW = 5.0
SAMPLE_EVERY = 0.5
# A stopped download can be resumed (and go on in its own row) this long.
RESUME_WITHIN = 24 * 3600.0

Key = tuple[str, str, str]


def merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Join overlapping and touching (start, end) byte ranges."""
    out: list[tuple[int, int]] = []
    for start, end in sorted(s for s in spans if s[1] > s[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


@dataclass(eq=False)
class Transfer:
    """One logged download: the byte ranges sent so far, over all its connections (parts, resumes)."""

    row_id: int
    key: Key
    size: int
    spans: list[tuple[int, int]] = field(default_factory=list)
    # The open connections, each a [start, end so far].
    parts: list[list[int]] = field(default_factory=list)
    raw: int = 0
    # Seconds with at least one open connection, so the pause before a resume does not lower the average.
    seconds: float = 0.0
    since: float = 0.0
    samples: deque[tuple[float, int]] = field(default_factory=deque)

    def sent(self) -> int:
        """Return how many different bytes were sent; a part sent twice counts once."""
        spans = merge(self.spans + [(p[0], p[1]) for p in self.parts])
        return min(self.size, sum(end - start for start, end in spans))


@dataclass(frozen=True)
class Progress:
    """What the Downloads page shows of one running download."""

    sent: int
    size: int
    # Bytes per second over the last seconds; None in the first moment, when it would only be a guess.
    speed: float | None

    @property
    def percent(self) -> int:
        """Return the whole percent sent, rounded down so 100 means all of it."""
        return self.sent * 100 // self.size if self.size else 100

    @property
    def seconds_left(self) -> float | None:
        """Return the seconds left at the current speed, or None while it is unknown or stalled."""
        return (self.size - self.sent) / self.speed if self.speed and self.speed >= 1 else None


class Transfers:
    """Every download the server is sending now, and the stopped ones that may be resumed.

    The event loop adds to it while the page reads it from a worker thread, hence the lock.
    """

    def __init__(self, db_path: str) -> None:
        """Start with nothing running; `db_path` is where the end of a download is written."""
        self.db_path = db_path
        self.lock = Lock()
        self.known: dict[Key, Transfer] = {}
        self.running: dict[int, Transfer] = {}
        # Goes up whenever a download enters or leaves the finished list; an open page reloads when it changed.
        self.version = 0

    def start(self, row_id: int, key: Key, size: int) -> Transfer:
        """Begin following a download that was just logged; it replaces an older one of the same file."""
        now = time.monotonic()
        with self.lock:
            for old, t in list(self.known.items()):
                if not t.parts and now - t.since > RESUME_WITHIN:
                    del self.known[old]
            self.known[key] = transfer = Transfer(row_id, key, size, since=now)
        return transfer

    def resumed(self, key: Key, size: int) -> Transfer | None:
        """Return the unfinished download a later range request belongs to, or None when it is not known."""
        with self.lock:
            transfer = self.known.get(key)
        return transfer if transfer is not None and transfer.size == size else None

    def open(self, transfer: Transfer, start: int) -> list[int]:
        """Add a connection that sends from byte `start` and return its part."""
        now = time.monotonic()
        with self.lock:
            if not transfer.parts:
                if transfer.spans:
                    self.version += 1  # a resumed one leaves the finished list
                transfer.since = now
                transfer.samples = deque([(now, transfer.raw)])
                self.running[transfer.row_id] = transfer
            part = [start, start]
            transfer.parts.append(part)
        return part

    def add(self, transfer: Transfer, part: list[int], count: int) -> None:
        """Count bytes sent on one connection."""
        now = time.monotonic()
        with self.lock:
            part[1] += count
            transfer.raw += count
            if now - transfer.samples[-1][0] >= SAMPLE_EVERY:
                transfer.samples.append((now, transfer.raw))
                self.trim(transfer, now)

    @staticmethod
    def trim(transfer: Transfer, now: float) -> None:
        """Drop the samples older than the window, keeping one from before it to measure from."""
        while len(transfer.samples) > 1 and transfer.samples[1][0] <= now - WINDOW:
            transfer.samples.popleft()

    def close(self, transfer: Transfer, part: list[int]) -> None:
        """End one connection; with the last one the download has ended (or stopped) and its row is written.

        A failure to write is ignored: the log must never break a download.
        """
        now = time.monotonic()
        with self.lock:
            transfer.parts = [p for p in transfer.parts if p is not part]
            transfer.spans = merge([*transfer.spans, (part[0], part[1])])
            if transfer.parts:
                return
            transfer.seconds += now - transfer.since
            transfer.since = now
            sent = transfer.sent()
            if sent >= transfer.size and self.known.get(transfer.key) is transfer:
                del self.known[transfer.key]
        try:
            with closing(db.connect(self.db_path)) as conn, conn:
                conn.execute("UPDATE downloads SET finished_at = ?, sent_bytes = ?, seconds = ? WHERE id = ?",
                             (db.utcnow_iso(), sent, transfer.seconds, transfer.row_id))
        except sqlite3.Error:
            pass
        # Only now, so the page never finds it neither running nor ended.
        with self.lock:
            if not transfer.parts:
                self.running.pop(transfer.row_id, None)
            self.version += 1

    def progress(self) -> dict[int, Progress]:
        """Return the running downloads by their row in the log."""
        now = time.monotonic()
        out = {}
        with self.lock:
            for row_id, t in self.running.items():
                self.trim(t, now)
                then, raw = t.samples[0]
                out[row_id] = Progress(t.sent(), t.size, (t.raw - raw) / (now - then) if now - then >= 1 else None)
        return out


def first_byte(message: Message) -> int | None:
    """Return where in the file a response starts (from its status and Content-Range), or None if it has no plain body."""
    if message["status"] == 200:
        return 0
    # A 206 without the header is a multipart answer to several ranges at once: not followed.
    unit, _, rest = Headers(raw=message["headers"]).get("content-range", "").partition(" ")
    start = rest.partition("-")[0]
    return int(start) if message["status"] == 206 and unit == "bytes" and start.isdigit() else None


class FollowedResponse(Response):
    """A download's response that counts its bytes as they are handed to the connection.

    What sits in the buffers of the network and the proxy counts as sent, so it can be a few MB ahead of the client.
    """

    def __init__(self, inner: Response, transfers: Transfers, transfer: Transfer) -> None:
        """Wrap `inner`, keeping its status and headers."""
        self.inner = inner
        self.transfers = transfers
        self.transfer = transfer
        self.status_code = inner.status_code
        self.raw_headers = inner.raw_headers
        self.background = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the inner response and record its end, also when the client goes away or a read fails."""
        part: list[int] | None = None

        async def counting(message: Message) -> None:
            """Pass one message on and count its body."""
            nonlocal part
            if message["type"] == "http.response.start":
                start = first_byte(message)
                if start is not None:
                    part = self.transfers.open(self.transfer, start)
            size = len(message.get("body", b""))
            # The last piece counts before it is sent: a client that has everything may hang up first, which cancels
            # the send and would leave a whole download just short of its end.
            last = not message.get("more_body", False)
            if part is not None and size and last:
                self.transfers.add(self.transfer, part, size)
            await send(message)
            if part is not None and size and not last:
                self.transfers.add(self.transfer, part, size)

        try:
            await self.inner(scope, receive, counting)
        finally:
            if part is not None:
                # Shielded: a client that hung up has cancelled this task, and the end must still be written.
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(self.transfers.close, self.transfer, part)
