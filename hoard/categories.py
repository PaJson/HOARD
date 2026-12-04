"""The categories that have pages (games, movies, TV shows): their names, addresses and sections.

A category is plain text on an item, so an agent can send any; only the ones listed here get a list and a detail page.
"""
from dataclasses import dataclass

# Role -> section heading on a games page, in page order.
GAME_SECTIONS = (("main", "Game"), ("patch", "Patches"), ("update", "Updates"), ("dlc", "DLC"), ("crack", "Cracks"),
                 ("requirement", "Requirements"), ("installer", "Online installers"), ("extra", "Extras"),
                 ("doc", "Documents"))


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
    # What the list calls the sub-category: where the files came from (games) or which library they are in.
    origin_label: str = "Origin"


CATEGORIES = {c.key: c for c in (
    Category("games", "Games", "/games", "game", GAME_SECTIONS, lookup="igdb"),
    Category("movies", "Movies", "/movies", "movie", (("main", "Movie"), ("extra", "Extras")), lookup="tmdb",
             origin_label="Library"),
    Category("tv", "TV Shows", "/tv", "show", (("main", "Seasons"), ("extra", "Extras")), lookup="tmdb",
             origin_label="Library"),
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
