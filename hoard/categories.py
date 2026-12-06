"""The categories that have pages (games, movies, TV shows): their names, addresses and sections.

A category is plain text on an item, so an agent can send any; only the ones listed here get a list and a detail page.
"""
from dataclasses import dataclass

# Role -> section heading on a games page, in page order. Everything that is not the game, its DLC or an update is
# an extra; its tag (patch, crack, doc...) says what kind.
GAME_SECTIONS = (("main", "Game"), ("dlc", "DLC"), ("update", "Updates"), ("extra", "Extras"))


@dataclass(frozen=True)
class Category:
    """One category with pages: how it is named, where it lives and how its items are split into sections."""
    key: str
    name: str
    url: str
    # One item and several, as the pages count them: "1 movie", "5 movies".
    noun: str
    sections: tuple[tuple[str, str], ...]
    # Which outside catalog the server looks items up in: "igdb" by title (with a review), "tmdb" by the folder's id.
    lookup: str = ""
    # What the pages call a release's origin: where the files came from (games) or which folder of the library.
    origin_label: str = "Origin"
    # What the lists count per entry, by its noun (asked 2026-12-07): a game's releases, a movie's versions (its
    # folders: the films of a movie), a show's episodes (as its scan counted the season folders' videos).
    count_noun: str = "release"
    # What the catalog row calls the company lists: IGDB's developers and publishers, TMDB's production companies
    # and, for a show, the networks that aired it.
    maker_label: str = "Developer"
    publisher_label: str = "Publisher"


CATEGORIES = {c.key: c for c in (
    Category("games", "Games", "/games", "game", GAME_SECTIONS, lookup="igdb"),
    Category("movies", "Movies", "/movies", "movie", (("main", "Movie"), ("extra", "Extras")), lookup="tmdb",
             origin_label="Folder", count_noun="version", maker_label="Studio"),
    Category("tv", "TV Shows", "/tv-shows", "show", (("main", "Seasons"), ("extra", "Extras")), lookup="tmdb",
             origin_label="Folder", count_noun="episode", maker_label="Studio",
             publisher_label="Network"),
)}

# Ids that name a movie or a show for sure, in the order they are trusted for joining copies.
MEDIA_IDS = ("tmdb", "tvdb", "imdb")

# Pages of the outside catalogs, per category and id system ({} is the id).
ID_PAGES = {
    ("movies", "tmdb"): "https://www.themoviedb.org/movie/{}",
    ("tv", "tmdb"): "https://www.themoviedb.org/tv/{}",
    ("movies", "imdb"): "https://www.imdb.com/title/{}/",
    ("tv", "imdb"): "https://www.imdb.com/title/{}/",
    ("tv", "tvdb"): "https://thetvdb.com/dereferrer/series/{}",
    ("movies", "tvdb"): "https://thetvdb.com/dereferrer/series/{}",
}
ID_NAMES = {"tmdb": "TMDB", "tvdb": "TheTVDB", "imdb": "IMDb", "igdb": "IGDB"}


def item_url(category: str, item_id: int | None) -> str | None:
    """Return the page of an item, or None when its category has no pages (or there is no item)."""
    cat = CATEGORIES.get(category)
    return f"{cat.url}/{item_id}" if cat and item_id is not None else None


def plural(category: str, count: int) -> str:
    """Return '1 movie' or '3 movies' in the category's own noun ('item' for a category without pages)."""
    noun = CATEGORIES[category].noun if category in CATEGORIES else "item"
    return f"{count} {noun}" + ("" if count == 1 else "s")
