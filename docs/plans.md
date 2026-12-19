# Plans: what is not built yet, and decisions parked for later

## Build stages

1. Folders: folder agent, server, web UI, file lists, streamed zip. **Done.**
2. Know what it is: IGDB and GitHub data, covers, duplicate groups, badges. **Partly done** (IGDB, TMDB, grouping).
3. Store libraries: Steam, GOG, Epic agents, store-only items, update events, ntfy. **Events and ntfy done**; the agents need the maintainer's logins.
4. Music and ROMs; manual overrides.
5. Fetch to staging, once the store agents work reliably.

Each stage must leave the earlier ones working.

## Store agents

Each runs as its own job on a timer in its own container and posts to the server on localhost. `lgogdownloader` and `legendary` run as separate programs with pinned versions; do not copy their code. Both use unofficial endpoints: keep each agent a thin script.

Reference for reading store libraries: Playnite (MIT), `source/Libraries/{GogLibrary,EpicLibrary,SteamLibrary}`; its `GameMetadata` class is a checklist of fields.

Licences: `lgogdownloader` WTFPL, Playnite MIT, SteamKit2 LGPL-2.1 (used as a library), `legendary` GPL-3.0, Gameyfin AGPL-3.0. Do not copy GPL/AGPL code in without checking.

### GOG

- `tools/gog_probe.py` (read-only; needs `GOG_CLIENT_ID` / `GOG_CLIENT_SECRET` from `gogdl/auth.py` in `heroic-gogdl`) was run: **the installer link works** (`GET api.gog.com/products/{id}/downlink/installer/{file_id}`, Range 206, MD5 per 10 MiB chunk). So the GOG downloader will be our own Python, with resume and checksum.
- Listing: `lgogdownloader --list json` (read from source, not run): `gamename`, `product_id`, `title`, `installers`, `extras`, `patches`, `dlcs`...; files have name, size, platform, language, version, updated. Key `gog:<gamename>`, external id `gog` = `product_id`.
- **Versions of local GOG folders:** built, name side only (`hoard/gog_names.py`, used by `layouts._group` for a `bundle` folder): the label becomes `GOG (v1.5.6)`, so a new version is a new release and news. Survey of the maintainer's 519 `@GOG` folders (all flat: `.exe`, `-N.bin`, `.md5`; two have a subfolder): 81% read cleanly, 9% have no version in the name (`setup_inside_10_(16955).exe`, `..._gog-3_...`, date or build numbers), 9% hold several games or look unsure (`Baldur's Gate- Enhanced Edition` beside `..._siege_of_dragonspear`) and keep the plain label. Versions cannot be ordered, so two are equal or different. The build id in `(95510)` is not shown. Non-English names unchecked.
- **DLC in a local `@GOG` folder:** not built. No folder of the maintainer's uses a `dlc` or `extra` subfolder, so DLC can only come from the file names or the account's `dlcs` list (the agent). From the names: of 144 folders with several installers the base game is the one whose slug starts every other (`aeterna_noctis` / `aeterna_noctis_dlc_...`) or follows a `_-_` in it (`against_the_storm_-_nightwatchers`); `gog_names.base_installer` finds it, the rest would be DLC. It fails honestly on bundles of several games, on twin installers with one slug, and on boosters such as `damage_x2_-_alphadia_i__ii`, which are DLC by the rule but not what a person calls DLC. Splitting a folder into several releases needs a release made of several files (exe, its `.bin` parts, its `.md5`) that downloads and zips whole: today a release is one file or one folder. A `dlc` / `extra` subfolder would need a layout pattern that reads `@GOG/<entry>` as a role, which the Folder check now reports as misplaced.
- Idea, unverified: `galaxy_downlink_json_url` might allow zipping a GOG game without staging.

### Epic

`legendary` (GPL-3.0): `legendary auth` (`--code`), `legendary list --json` (`app_name`, `app_title`, `asset_infos`, `metadata`, `dlcs`), `list-files --json`. Key `epic:<app_name>`. Fallback: Playnite's OAuth flow. Not run yet; whether `metadata` has images and descriptions is unchecked.

### Steam

C# console program on SteamKit2 (.NET 8/10, Linux), needed for build changes and DLC. Steam Web API with a key can list owned games. ValvePython/`steam` is not used (unmaintained).

## Store downloads and staging

A store-only game has no files, so "Download a local copy" queues a job for the matching agent, which downloads into a staging folder on the server's disk. Staging is scanned as its own source (badge and tab), grouped with the store entry by store id. The maintainer moves the folder to keep it or deletes it; the next scans do the bookkeeping.

- The catalog never moves or deletes files; the server's mounts are read-only; only the fetch agent writes, only inside staging.
- Items missing from staging are removed at once.
- Show size and age; check free space before a job.
- Open: size cap; whether old staged games only trigger a reminder.

## Web UI, not built

- Source tabs for store accounts (Local, GOG, Epic, Steam, All). "GOG" twice on purpose: the origin means local files from GOG, the tab means what the account owns; matching joins them by GOG id.
- Filters for owned but not downloaded.
- **Manual overrides** (title, cover, description; mostly for games IGDB lacks): comes with the store sources or soon after.
- Override per release for role.
- **Origins table** (logo, colour, priority per origin) with the Admin page. Four saved icons (GOG, Steam, Windows, Apple) and the licence and trademark notes are in [icons/README.md](icons/README.md).
- Maybe: colours and a theme (the maintainer will decide).

### Badge colours (parked until the origins table)

Must work for colour-blind admins and visitors (ask the maintainer which type to tune for). Today `web.badge_color` hashes the text to a hue only. Plan: origin colours in the origins table, a library's colour on `libraries`; drop the unused `sources.badge_color`. Pick from a named Okabe-Ito palette (orange `#E69F00`, sky blue `#56B4E9`, bluish green `#009E73`, yellow `#F0E442`, blue `#0072B2`, vermillion `#D55E00`, reddish purple `#CC79A7`, grey), plus a free hex field; label each with name, hex and rgb, e.g. `Vermillion (red-orange) · #D55E00 · rgb(213, 94, 0)`. Text black or white by contrast. Preview all badges side by side; optionally warn when two look alike for a chosen type. Badge text stays the real signal.

## Database versioning (decided; build just before v1.0, not earlier)

`PRAGMA user_version`; `db.init_db` runs each missing numbered step (one function and transaction each) and refuses a newer number than the code knows. `SCHEMA` becomes step 1. Test steps on a copy of the live database. Stopgap if wipes hurt: refuse to start on a mismatched number.

## Later

- Backup status: compare a store game's file list with the local folder (backed up, partial, outdated, missing DLC). GOG first.
- A desktop client (Python GUI, GHAADD style): polls the events API, desktop notifications, tray unread count.
- Price and discount alerts. Web push. Other categories and other people's agents.

## Open questions

- Fork Gameyfin or keep the own Python server? Leaning own (and it is built).
- Folder layouts for apps, music and ROMs: needed before stage 4.
- Can LaunchBox and RetroBat metadata on Storage2 be reused?
- Is the Epic `metadata` block and the GOG listing enough for enrichment?
- A `libraries` table holds settings only; a library is still just a name.
- Store clients named `Client (...)` in the games library: ignore them or give them a category?
- A `Crack` folder under `@P2P` counts as main; `@GitHub` source and `Release` builds both count as main. No version column until there is more data. Nested rows show no folder sizes (slow on a share).
