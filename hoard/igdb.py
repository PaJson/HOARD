"""IGDB client: sign in with Twitch, search games by name, download covers; answers are cached in SQLite.

IGDB allows 4 requests per second; this client sends one at a time with a pause between, so it stays under.
The secret is sent in the token request's body (not its URL), and errors never include either, so they can be logged.
"""
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import requests

from .db import utcnow_iso

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
API_URL = "https://api.igdb.com/v4"
# Read from IGDB's docs as the image address pattern; t_cover_big is 264 x 374 pixels.
IMAGE_URL = "https://images.igdb.com/igdb/image/upload/t_cover_big/{}.jpg"
IMAGE_ID = re.compile(r"^[a-z0-9]{1,40}$")
MIN_INTERVAL = 0.3
CACHE_DAYS = 30
# Who made and who published a game: each involved company says in which roles it took part.
COMPANY_FIELDS = "involved_companies.company.name, involved_companies.developer, involved_companies.publisher"
FIELDS = ("name, slug, url, summary, first_release_date, genres.name, cover.image_id, alternative_names.name,"
          " game_type.type, version_parent, platforms, " + COMPANY_FIELDS)
# IGDB's platform ids of computers (read from its platforms endpoint): Linux, PC (Microsoft Windows), DOS, Mac,
# Web browser (fan and Flash games).
WEB_BROWSER = 82
COMPUTERS = {3, 6, 13, 14, WEB_BROWSER}


class IgdbError(Exception):
    """IGDB or Twitch could not be reached or refused; the message never holds a secret."""


def credentials() -> tuple[str, str] | None:
    """Return (client id, client secret) from IGDB_CLIENT_ID and IGDB_CLIENT_SECRET, or None if either is unset."""
    cid, secret = os.environ.get("IGDB_CLIENT_ID", "").strip(), os.environ.get("IGDB_CLIENT_SECRET", "").strip()
    return (cid, secret) if cid and secret else None


def companies_of(game: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return the names of a game's developers and of its publishers (a company may be both), in IGDB's order."""
    developers: list[str] = []
    publishers: list[str] = []
    for link in game.get("involved_companies") or []:
        name = (link.get("company") or {}).get("name")
        if not name:
            continue
        if link.get("developer") and name not in developers:
            developers.append(name)
        if link.get("publisher") and name not in publishers:
            publishers.append(name)
    return developers, publishers


def candidate(game: dict[str, Any]) -> dict[str, Any]:
    """Turn one IGDB game record into the plain candidate the matching and the pages use."""
    stamp = game.get("first_release_date")
    kind = (game.get("game_type") or {}).get("type") or ""
    platforms = set(game.get("platforms") or [])
    developers, publishers = companies_of(game)
    return {
        "igdb_id": game["id"], "name": game.get("name") or "",
        "alt_names": [a["name"] for a in game.get("alternative_names") or [] if a.get("name")],
        "year": datetime.fromtimestamp(stamp, UTC).year if isinstance(stamp, int | float) else None,
        "summary": game.get("summary"), "genres": [g["name"] for g in game.get("genres") or [] if g.get("name")],
        "cover": (game.get("cover") or {}).get("image_id"), "url": game.get("url"), "type": kind or None,
        # An edition ("Deluxe Edition") has a version parent; a main game has neither that nor another type.
        "main_game": kind.casefold().startswith("main") and not game.get("version_parent"),
        # Whether it runs on a computer; None when IGDB lists no platforms (common for small games).
        "computer": bool(COMPUTERS & platforms) if platforms else None,
        "browser_only": WEB_BROWSER in platforms and not (COMPUTERS - {WEB_BROWSER}) & platforms,
        "developers": developers, "publishers": publishers,
    }


class Igdb:
    """A signed-in IGDB connection; one per worker thread (it is not shared between threads)."""

    def __init__(self, client_id: str, client_secret: str, session: requests.Session | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        """Keep the credentials; the token is fetched on the first request."""
        self._id, self._secret = client_id, client_secret
        self._http = session or requests.Session()
        self._clock, self._sleep = clock, sleep
        self._token: str | None = None
        self._expires = 0.0
        self._last = -MIN_INTERVAL

    def _sign_in(self) -> None:
        """Get an app access token from Twitch (client credentials flow)."""
        try:
            r = self._http.post(TOKEN_URL, data={"client_id": self._id, "client_secret": self._secret,
                                                 "grant_type": "client_credentials"}, timeout=20)
        except requests.RequestException as e:
            raise IgdbError(f"Twitch sign-in failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise IgdbError(f"Twitch sign-in refused (HTTP {r.status_code}); check IGDB_CLIENT_ID and SECRET")
        answer = r.json()
        self._token = answer["access_token"]
        # Renew a minute early, so a token never runs out between the check and the request.
        self._expires = self._clock() + float(answer.get("expires_in", 3600)) - 60

    def _wait_turn(self) -> None:
        """Pause so requests are at least MIN_INTERVAL apart (IGDB allows 4 a second)."""
        pause = self._last + MIN_INTERVAL - self._clock()
        if pause > 0:
            self._sleep(pause)
        self._last = self._clock()

    def query(self, endpoint: str, body: str) -> list[dict[str, Any]]:
        """Send one query in IGDB's query language and return its records.

        Signs in again once if the token was refused, and waits and retries up to three times when rate-limited.
        """
        renewed = False
        for attempt in range(4):
            if self._token is None or self._clock() >= self._expires:
                self._sign_in()
            self._wait_turn()
            try:
                r = self._http.post(f"{API_URL}/{endpoint}", data=body.encode(), timeout=30, headers={
                    "Client-ID": self._id, "Authorization": f"Bearer {self._token}", "Accept": "application/json"})
            except requests.RequestException as e:
                raise IgdbError(f"IGDB request failed: {type(e).__name__}") from None
            if r.status_code == 401 and not renewed:
                self._token, renewed = None, True
                continue
            if r.status_code == 429:
                self._sleep(1.0 + attempt)
                continue
            if r.status_code != 200:
                raise IgdbError(f"IGDB answered HTTP {r.status_code} for {endpoint}")
            return r.json()
        raise IgdbError(f"IGDB kept refusing {endpoint} (rate limit or sign-in)")

    def search(self, conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
        """Return up to 10 candidates for a title from IGDB's search."""
        return self._cached_query(conn, f'search "{term}"; fields {FIELDS}; limit 10;')

    def named(self, conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
        """Return the games named exactly this (case ignored); search can miss them ("CONTROL" found no Control)."""
        return self._cached_query(conn, f'fields {FIELDS}; where name ~ "{term}"; limit 10;')

    def companies(self, ids: list[int]) -> dict[int, tuple[list[str], list[str]]]:
        """Return (developers, publishers) for each of these IGDB game ids, in one request (for works matched earlier)."""
        marks = ",".join(str(int(i)) for i in ids)
        games = self.query("games", f"fields {COMPANY_FIELDS}; where id = ({marks}); limit {len(ids)};")
        found = {int(g["id"]): companies_of(g) for g in games}
        # A game IGDB did not return has no company data to wait for: an empty answer settles it.
        return {i: found.get(i, ([], [])) for i in ids}

    def _cached_query(self, conn: sqlite3.Connection, body: str) -> list[dict[str, Any]]:
        """Run a games query, from the cache when it was asked within CACHE_DAYS, and return candidates."""
        games = cached(conn, "igdb", body)
        if games is None:
            games = self.query("games", body)
            store(conn, "igdb", body, games)
        return [candidate(g) for g in games]


def download_image(image_id: str, session: requests.Session | None = None) -> bytes:
    """Download one cover image (t_cover_big) and return its bytes; images need no sign-in."""
    if not IMAGE_ID.match(image_id):
        raise IgdbError("not an IGDB image id")
    try:
        r = (session or requests).get(IMAGE_URL.format(image_id), timeout=30)
    except requests.RequestException as e:
        raise IgdbError(f"Cover download failed: {type(e).__name__}") from None
    if r.status_code != 200:
        raise IgdbError(f"Cover download answered HTTP {r.status_code}")
    return r.content


def cached(conn: sqlite3.Connection, system: str, request: str) -> Any:
    """Return a stored answer younger than CACHE_DAYS, else None."""
    row = conn.execute("SELECT answer, fetched_at FROM api_cache WHERE system = ? AND request = ?",
                       (system, request)).fetchone()
    if row is None or row["fetched_at"] < utcnow_iso(datetime.now(UTC) - timedelta(days=CACHE_DAYS)):
        return None
    return json.loads(row["answer"])


def store(conn: sqlite3.Connection, system: str, request: str, answer: Any) -> None:
    """Keep an answer in the cache, replacing an older one."""
    with conn:
        conn.execute("INSERT OR REPLACE INTO api_cache (system, request, answer, fetched_at) VALUES (?,?,?,?)",
                     (system, request, json.dumps(answer), utcnow_iso()))
