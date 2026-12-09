# Catalogs: IGDB, TMDB, matching, grouping, titles, review

The server enriches in background threads and caches everything locally (covers in `data/covers/`, API answers in SQLite for 30 days), so pages never depend on an outside service. Matches above a confidence threshold are accepted, the rest go to Review. A person's decision always wins and survives rescans: nothing in `items` points to a work.

| Category | Source | Matches by | Built |
| --- | --- | --- | --- |
| Games | IGDB (Steam store as fallback: not built) | Title plus year; store ids when known | yes |
| Movies, TV | TMDB | `{tmdb/tvdb/imdb}` id in the folder name, else name search | yes |
| Apps | GitHub API via the folder's `.url` file | Repository in the link | no |
| Music | MusicBrainz + Cover Art Archive (1 request/s) | Artist and album folder names | no |
| ROMs | ScreenScraper or IGDB | File hash, or name plus platform | no |

## IGDB

Code: `hoard/igdb.py`, `hoard/matching.py`, `hoard/enrich.py`.

- On only when `IGDB_CLIENT_ID` and `IGDB_CLIENT_SECRET` are set. One request per 0.3 s; errors never include the secret.
- Queries `search "<term>"`, then `where name ~ "<term>"` when there is no exact hit (search missed Control (2019)). Platform ids: Linux 3, PC 6, DOS 13, Mac 14, Web browser 82.
- `search_term` undoes the folder naming rules (`Name- Sub` -> `Name: Sub`, `_` -> space, bracket notes dropped).
- Accepted alone: exactly one candidate whose name or alternative name equals the folder name (ignoring case, accents, punctuation), or one main game among several; or the same after dropping edition words, only if the folder name has them. Never alone: a bracket note, console-only games, an alternative-name match while another main game's name starts with the folder name. Among equals a real computer beats a browser version.
- A person's own search term always ends in review.
- Works have status `pending`, `matched`, `review`, `not_found`, plus `developers` / `publishers` (NULL = not asked yet, filled in later).
- On real data: of 1239 titles 1078 matched alone, 109 review, 52 not found; a full lookup takes about 40 minutes.

## TMDB

Code: `hoard/tmdb.py`, `hoard/media_lookup.py`.

- On when `TMDB_TOKEN` (the API Read Access Token, not the API Key) is set.
- With an id: `/3/movie/{id}`, `/3/tv/{id}`; imdb and tvdb ids through `/3/find`. One work per id (`group_key` `tmdb:65`).
- Without an id: work `title:<name (year)>`; search by name only and compare the year here. One exact result (own or original title, matching year) is accepted; otherwise review or not found. A copy matched by name joins other copies of that TMDB entry.
- Production companies and networks fill the same two columns as developers and publishers.
- Posters are w342, saved as `data/covers/tmdb-<file>.jpg`.

## Attribution

- TMDB (required by their terms): `_tmdb.html`, their "Alt short" logo kept smaller than HOARD's name, plus the notice word for word (`tmdb.ATTRIBUTION`).
- IGDB: `_igdb.html`, logo linked, "Game data and covers from IGDB."
- Shown in the footer by the page's category, at the end of list pages, in search results, on Review and in the Admin Catalogs section.

## Grouping (duplicates)

Code: `hoard/grouping.py`, `modules/titles.py` (`group_key`, shared with the agent). Nothing is stored; it is worked out when pages and zips are built.

- Games: folders with the same name (ignoring case and extra spaces) are one title; titles matched to the same IGDB game are one game.
- Movies and shows: joined by id (`grouping.copy_key`); the same title with another id stays apart.
- A grouped list entry merges origins, adds sizes and counts; Added = oldest main release, Updated = newest release. It is listed when any copy passes the filters. The item page shows every copy, with sub-headings per origin.
- Split: the admin can split a joined game ("Joined folders" on the game page, `works.alone`); it keeps its match but stands alone and shows its folder name. A new decision clears it.
- Not solved: two different games with the same folder name (`Prey`).
- Not built: store ids, title plus year, "possible duplicate" confirmation.

## Which title is shown

Code: `hoard/libraries.py` (`choose`), `web.shown_title`.

- Per library, an ordered list of `igdb`, `tmdb`, `folder` (default folder name only).
- In a library's own tab its list decides. Where copies meet (All tab, item page), any catalog a copy's library names beats folder names, asked oldest copy first. Only a matched work gives a catalog title.
- TMDB: `libraries.original` is `always`, `latin` (default: original title when all letters are Latin) or `never`; `show_other` adds the other in brackets.
- Sorting, A-Z, Previous/Next, item page and download log use the shown title; downloads, zip names, rules, grouping and events keep folder names.
- Search matches folder names and catalog titles; each word on its own, any order, also inside longer words (`web.matches`).
- Only original or international titles are asked of TMDB, never translations.

## Review

Code: `hoard/review.py`; pages `/review`, `/review/{work}` (admin only).

One folded section per category: unsure matches first (with a one-line reason and candidate covers to click), then not found (including folder ids the catalog does not know). "Search again" under another name; for TMDB a number is also tried as an id. "Not on IGDB" settles it. A pick swaps the card in place through htmx; without scripts the forms redirect.

`/covers/<id>.jpg` serves from disk and downloads a candidate's cover on first view (only ids a work names).
