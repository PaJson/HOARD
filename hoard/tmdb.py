"""TMDB client: details of a movie or a show by its id, a search by name, posters; answers are cached in SQLite.

Read from TMDB's docs (developer.themoviedb.org, 2026-12-04; search 2026-12-06): v3 with the "API Read Access Token"
as a Bearer header, GET /3/movie/{id}, /3/tv/{id}, /3/find/{id}?external_source=tvdb_id, /3/search/movie and
/3/search/tv ?query=, posters at image.tmdb.org/t/p/<size><poster_path>. Free for non-commercial use, with attribution.
"""
import os
import re
import sqlite3
import time
from typing import Any

import requests

from .igdb import cached, store

API_URL = "https://api.themoviedb.org/3"
# w342 is the poster size closest to IGDB's cover_big (264 x 374), which the pages are made for.
POSTER_URL = "https://image.tmdb.org/t/p/w342/{}.jpg"
# A cover id as HOARD stores it: "tmdb-" and the poster file's name without its slash and .jpg.
COVER_ID = re.compile(r"^tmdb-([A-Za-z0-9]{1,64})$")
# TMDB's docs speak of about 40 requests per second; one at a time with a short pause stays well below.
MIN_INTERVAL = 0.1
# The notice TMDB's API terms (section 3, Attribution) ask for, word for word, next to their logo (static/tmdb.svg).
ATTRIBUTION = "This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB."
# The id systems /find accepts that a folder can carry, and what TMDB calls them there.
FIND_SOURCES = {"imdb": "imdb_id", "tvdb": "tvdb_id"}


class TmdbError(Exception):
    """TMDB could not be reached or refused; the message never holds the token."""


def token() -> str | None:
    """Return TMDB_TOKEN (the API Read Access Token), or None when it is not set."""
    return os.environ.get("TMDB_TOKEN", "").strip() or None


def cover_id(poster_path: str | None) -> str | None:
    """Turn a poster_path like '/1E5baAaEse26fej7uHcjOgEE2t2.jpg' into the cover id 'tmdb-1E5baAaEse26fej7uHcjOgEE2t2'."""
    m = re.fullmatch(r"/([A-Za-z0-9]{1,64})\.jpg", poster_path or "")
    return f"tmdb-{m.group(1)}" if m else None


def download_poster(image_id: str, session: requests.Session | None = None) -> bytes:
    """Download one poster by its cover id and return its bytes; images need no token."""
    m = COVER_ID.match(image_id)
    if not m:
        raise TmdbError("not a TMDB cover id")
    try:
        r = (session or requests).get(POSTER_URL.format(m.group(1)), timeout=30)
    except requests.RequestException as e:
        raise TmdbError(f"Poster download failed: {type(e).__name__}") from None
    if r.status_code != 200:
        raise TmdbError(f"Poster download answered HTTP {r.status_code}")
    return r.content


class Tmdb:
    """Ask TMDB for details by id, one request at a time, with the answers cached."""

    def __init__(self, access_token: str, session: requests.Session | None = None) -> None:
        """Keep the token and a session; nothing is sent yet."""
        self._token = access_token
        self._session = session or requests.Session()
        self._last = 0.0

    def _get(self, conn: sqlite3.Connection, path: str, params: dict[str, str] | None = None) -> Any:
        """GET one API path, from the cache when it is fresh; None when TMDB has no such entry (HTTP 404)."""
        request = path + ("?" + "&".join(f"{k}={v}" for k, v in sorted(params.items())) if params else "")
        hit = cached(conn, "tmdb", request)
        if hit is not None:
            return hit.get("answer")
        for _attempt in range(3):
            time.sleep(max(0.0, self._last + MIN_INTERVAL - time.monotonic()))
            self._last = time.monotonic()
            try:
                r = self._session.get(API_URL + path, params=params, timeout=30,
                                      headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})
            except requests.RequestException as e:
                raise TmdbError(f"TMDB could not be reached: {type(e).__name__}") from None
            if r.status_code == 429:
                time.sleep(min(float(r.headers.get("Retry-After") or 2), 30))
                continue
            if r.status_code == 404:
                store(conn, "tmdb", request, {"answer": None})
                return None
            if r.status_code != 200:
                raise TmdbError(f"TMDB answered HTTP {r.status_code} for {path.split('/')[1]}")
            answer = r.json()
            # Wrapped, so a stored "nothing found" (None) is told apart from "not asked yet".
            store(conn, "tmdb", request, {"answer": answer})
            return answer
        raise TmdbError("TMDB kept answering 429 (too many requests)")

    def details(self, conn: sqlite3.Connection, category: str, system: str, value: str) -> dict[str, Any] | None:
        """Return what TMDB says about a movie (category movies) or a show (tv) with this id, or None.

        A tmdb id is asked for directly; an imdb or tvdb id is first turned into TMDB's own through /find.
        """
        kind = "movie" if category == "movies" else "tv"
        if system != "tmdb":
            source = FIND_SOURCES.get(system)
            found = self._get(conn, f"/find/{value}", {"external_source": source}) if source else None
            results = (found or {}).get(f"{kind}_results") or []
            if not results:
                return None
            value = str(results[0]["id"])
        if not value.isdigit():
            return None
        return self._get(conn, f"/{kind}/{value}")


    def search(self, conn: sqlite3.Connection, category: str, query: str) -> list[dict[str, Any]]:
        """Return TMDB's first page of movies (category movies) or shows (tv) found under a name, as candidates.

        No year filter: the docs do not say what the movie search's `year` matches, so the year is compared here.
        """
        kind = "movie" if category == "movies" else "tv"
        found = self._get(conn, f"/search/{kind}", {"query": query}) or {}
        return [candidate(category, r) for r in found.get("results") or [] if isinstance(r.get("id"), int)]


def candidate(category: str, result: dict[str, Any]) -> dict[str, Any]:
    """Turn one TMDB search result into a review candidate: id, name, original name, year, cover, summary."""
    date = result.get("release_date") or result.get("first_air_date") or ""
    return {"tmdb_id": result["id"], "name": result.get("title") or result.get("name") or "",
            "original": result.get("original_title") or result.get("original_name"),
            "year": int(date[:4]) if date[:4].isdigit() else None,
            "cover": cover_id(result.get("poster_path")), "summary": result.get("overview") or ""}


def work_fields(category: str, answer: dict[str, Any]) -> dict[str, Any]:
    """Turn a TMDB movie or show into the work's columns: title, description, genres, companies, year, cover, url, id."""
    kind = "movie" if category == "movies" else "tv"
    date = answer.get("release_date") or answer.get("first_air_date") or ""
    return {"title": answer.get("title") or answer.get("name"),
            "original_title": answer.get("original_title") or answer.get("original_name"),
            "description": answer.get("overview") or None,
            "genres": [g["name"] for g in answer.get("genres") or [] if g.get("name")],
            # Who made it (production companies) and, for a show, the networks that aired it.
            "developers": [c["name"] for c in answer.get("production_companies") or [] if c.get("name")],
            "publishers": [n["name"] for n in answer.get("networks") or [] if n.get("name")],
            "release_year": int(date[:4]) if date[:4].isdigit() else None,
            "cover": cover_id(answer.get("poster_path")),
            "url": f"https://www.themoviedb.org/{kind}/{answer['id']}", "tmdb_id": str(answer["id"])}
