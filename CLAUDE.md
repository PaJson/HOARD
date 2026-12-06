# HOARD

HOARD (Web, API, Agents) stands for Home Owned-library Archive, Registry and Downloader. Tagline: don't trust the stores to stay online.

A private web app that catalogs everything I own (games, apps, music, ROMs), whether it is stored on my drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists versions, offers downloads (files or one streamed zip), groups duplicates across sources, and notifies me about updates. Design draft: "HOARD: Design Draft" (a claude.ai doc). This file is the working summary of it.

## Environment

- Runs on my homelab server, called "the test server" in this repo (its name, paths and ports are in `CLAUDE.local.md`, which is not committed): headless Debian 13, Docker, nginx reverse proxy, Homer dashboard, Tailscale.
- Reachable only from the LAN and Tailscale. Never expose it to the public internet. No per-user accounts at first; one admin password (`HOARD_ADMIN_PASSWORD`, decided 2026-12-05) guards the Review and Admin pages and every change.
- Storage is three Windows PC shares, mounted by systemd automount (idle timeout 10 minutes) at `/srv/Storage1`, `/srv/Storage2`, `/srv/Storage3`. Mount them read-only into the container at the same paths as on the host.
- Do not add `RequiresMountsFor` for these mounts: if the Windows PC is off, it could stop Docker from starting.
- A scan must tolerate a slow or missing share. A failed scan leaves the existing catalog untouched.
- Secrets (IGDB client ID and secret, GitHub token, agent tokens) go in an env file with `chmod 600`, passed with `env_file`. Never put them in the compose file or the repo.

## Decisions made

- Web app first. A small desktop client (a Python GUI like the GHAADD one) may come later as a separate program that reads the events API.
- One Python server with SQLite, server-rendered pages with Jinja and a little htmx, no JavaScript build step. Framework: FastAPI (chosen 2026-10-25).
- Agents are separate programs in any language. They report facts; the server does all enrichment (unless an agent supplies its own metadata).
- Everything runs on the Debian server, including the folder scanner, which is an agent too: it ships in this repo, compose starts it by default, and its token is created automatically on first start. The Windows PC needs no agent, only its shares being mounted.
- The project is meant to be public. Games first, but keep the data model and API generic (see "Public contract"). Movies and TV shows were added on 2026-12-04 at the user's request (`/srv/Media` on the test server, see "Movies and TV shows" below).
- Non-goals: no launching or installing games, no music, ROM or video playback, no public access, no desktop app at first, no price or discount tracking.

## Architecture

Agents push snapshots to the server's API. The server stores them, enriches them from outside catalogs, and serves the web UI and downloads.

- Folder agent: scans the mounts (and the staging folder). Bundled and started by compose.
- Steam agent: C# console program using SteamKit2 (no GUI needed), runs on the server.
- Each store agent runs as its own small job on a timer, in its own container (C++, Python and .NET runtimes differ), and posts to the server on localhost.
- GOG agent: script around `lgogdownloader`.
- Epic agent: script around `legendary`.
- Outside catalogs: IGDB, Steam store, GitHub, MusicBrainz and Cover Art Archive, ROM sources.

## Names, roles and rules (decided 2026-12-05)

Use these words in code, pages and docs. Steps 1 to 5 are built (#49-#52 in 0.5.0, step 5 in 0.6.0; see "Step 1 of the rules" to "Step 5" under Current status): the code says `release`, `origin`, `delivery`.

| Word | Meaning |
| --- | --- |
| Category | Games, Movies, TV Shows |
| Library | What a tab shows, a name (`Games (GOG)`); read from one or more sources |
| Source | One place a library is read from: one place set on the Admin page (a folder), later one store account. Source kind `folder`, later `gog`, `steam`, `epic`. Local or remote is not a source kind but a release's delivery |
| Layout | How a library's folders are arranged (`at-folders`, `children`, `movies`, `shows`) |
| Item | One game folder (or store entry) in one source; internal |
| Game (title) | The real game (`works`), what a game page shows; built from items |
| Release | Today's `versions` row: one downloadable thing (a Scene release folder, the `@GOG` installer set, a `@P2P` folder, an update, a trainer) |
| Role | Game, DLC, Update or Extra; decides the section of the game page, so at most four: Game · DLC · Updates · Extras |
| Tag | Extras only: what kind of extra (patch, crack, trainer, manual, covers, ost, maps, requirement, installer...); a label on the row, Extras sorted by tag |
| Origin | Where a release's files came from (GOG, Scene, P2P, Release, GitHub, GitLab, SCS); drawn as badges |
| Delivery | Today's version `kind`: files, store, remote |
| Catalog | IGDB, TMDB: outside catalogs, not sources. The Admin page shows them in one Catalogs section with the categories each serves |

Roles:

- DLC is its own role: Scene game folders mix DLC and updates, and GOG lists DLC separately.
- Patch is an Extra (tag `patch`): usually a quick bug fix, sometimes a crack, now and then an update. A real update named Patch is fixed by a rule or an override.
- Notifications default to skipping Extras (`HOARD_NTFY_SKIP` takes roles or tags).

Folder convention for games, inside a game folder:

- `@GOG`, `@P2P`, `@Release`, `@GitHub`, `@GitLab`, `@SCS`, `@SourceForge`: the game itself; the name is the origin.
- `@Update` and `@DLC`: role Update and DLC.
- `@Xtra/<Name>`: role Extra, the tag comes from `<Name>` (`@Xtra/Patches`, `@Xtra/Dox`).
- A folder without `@`: a release named by its folder; role and tag from the words in its name, origin from the library (Scene only in `Games (Scene)`).
- Top-level `@Patch`, `@Crack`, `@Dox`, `@MOD`, `@Requirement`, `@Installer` become `@Xtra/<Name>`; they are still read and the check suggests the move.
- Both game layouts are read by one scanner (step 2): `@` folders and folders without `@` alike. The layout is set per place on the Admin page (step 6a) and says what the folder check expects (`at-folders`: only `@` folders; `children`: Scene release folders, with `@Xtra` allowed next to them). A folder without `@` takes the library's `origin`: only `Games (Scene)` holds Scene releases (told 2026-12-05); elsewhere such a folder is misplaced, still scanned (nothing disappears) and reported by the check.

Rules live on the server:

- The folder agent reports what it sees (`@` names, sub-folder and release names); the server classifies, as part of enrichment.
- The rules are one list in the database, started from a template in the repo; a newer template only offers its changes (step 5, "Everything decided on the server" below: a public app cannot assume one person's conventions).
- Who decides a release's role, strongest first: a manual override per release, then a store's own data (GOG's file list, a store's DLC list), then folder rules. Each release stores who decided and by which rule or source, so store data can replace a folder guess but never the user's choice.
- An Admin Rules page lists each rule (default or yours) with its matches and examples, releases nothing matched, weak words to confirm, and conflicts; editing a rule reclassifies at once, without a rescan. The folder check (`check-folders.sh`) becomes a page too (`/admin/folders`, step 3).
- Folder rules are built now; store data is added on top when the store agents come.
- Needs a wipe (schema and snapshot format change).

## Everything decided on the server (plan, written 2026-12-05; step 5 built 2026-12-05, step 6a built 2026-12-05, 6b part 1 built 2026-12-05, part 2 built 2026-12-06)

Asked for by the user on 2026-12-05: HOARD is a public repo, and other people's folders will not look like mine. So the folder agent only walks the folders and reports what it finds, with no opinion of its own; layouts, libraries and rules live in the database and are managed on the Admin pages. Built in two steps, each deployed and approved on its own. Both need a wipe (fine before v1.0).

Why it is a good idea: one place holds all the logic, so a changed layout or rule applies at once to the stored scan (no rescan, as rule edits already do); the agent becomes small and rarely changes, so others can write one in any language; the folder check is worked out entirely on the server; per-file lists also serve the later backup status. What it costs, and the answers: a scan sends far more data (the test server 2026-12-05: about 68,000 files, 44,000 of them in `Games (Scene)`; about 10-15 MB of JSON per full scan) -> the tree only goes as deep as the deepest layout needs, folders below that are sent as totals (size, file count, newest date), the body is gzipped, deltas maybe later; installed games with 100,000 files per folder would otherwise be a problem. The server stores the tree (tens of MB in SQLite) and does more work per snapshot. `--check` and `--show-rules` in the agent go away: the Folder check and Rules pages replace them. Store agents are not affected: their structure comes from the store, so they keep sending items.

### Step 5: rules in the database (built, see "Step 5 of the rules" under Current status)

- One table of rules, one list, in order: the first match decides. Every rule can be edited, moved, switched off or deleted; nothing is fixed in code except the rule engine. The built-in `@` names, `@Xtra` names, release words and their priority (`modules/folder_names.py`, `modules/release_words.py`) become a starter template (a data file in the repo with a version number), not live rules.
- A new database starts from the template (or empty, or from an imported file). Export and import a rule set as a file (TOML or JSON) to share it.
- When a release brings a newer template, the Rules page lists the rules that are new or changed in it ("3 suggested rules: add / ignore"); nothing changes until the admin says so. "Reset to template" starts over.
- Kinds become data too: what a rule gives is a role and, for an extra, a tag; the tag names shown on pages ("Trainer", "Artwork") come from a table the admin can extend.
- Admin help: the preview before every change (already built), names nothing matched, frequent words in release names that no rule knows, conflicts (a name matched by several rules, and which won). Weak words become an ordinary rule property ("ask me to confirm").
- The NoCD case (`NoCD_Patch` is a crack, `Patch_9_CRACKED` a patch) is then solved by the order of the list.

### Step 6: libraries and layouts in the database

Split in two by Claude on 2026-12-05, each deployed and approved on its own: 6a moves the libraries to the database (built, see "Step 6a" under Current status), 6b moves the layouts and the tree, again in two parts (part 1: the tree and today's layouts on the server, built, see "Step 6b part 1" under Current status; part 2: layouts as patterns the admin edits).

- 6a: Libraries (name, places, category, origin) move from `config/folder-agent.toml` to the Admin page. The agent's config keeps only the server address and its token; it asks the server which folders to walk (`GET /api/v1/agents/me/places`). Built; the agent still reads the layouts itself.
- 6b part 1 (built): the server says how deep to walk (`depth` per place), the agent sends the tree, and today's four layouts read it on the server (`hoard/layouts.py`). 6b part 2, from here on: layouts as patterns.
- The agent sends a tree per place: folders and files with size, dates and file counts, down to the depth the place's layout needs, totals below that. Nothing is classified by the agent, not even movies and shows (`{tmdb-N}` parsing moves to the server).
- A layout is a pattern of levels, chosen from templates or written by the admin, and tried on the stored tree before it is saved (a preview of the games and releases it would make). Examples:
  - `{game}/@{group}/{release}`: my game libraries (`@` marks a group folder; the marker itself is a setting).
  - `{game}/{release}`: Scene, or `Game/1.0/`.
  - `{game}/{file}`: files straight in a game folder (each file a release, or the whole folder one release).
  - `{file}`: one installer per game, title and version read from the name by a pattern (GOG's `setup_<title>_<version>_(<build>).exe`), parts like `-1.bin` grouped with their installer.
  - `{title} ({year}) {tmdb-N}` and `{show}/Season NN`: movies and shows.
- What `bundle` does today (the whole `@GOG` folder is one release) becomes a layout or rule option.
- Today (checked 2026-12-05): `Game/Version/` already scans (a folder without `@` is a release); files straight in a game folder and installers at the top of a library are only noted as loose files and not scanned.

#### Step 6b part 2: layouts as patterns (design by Claude, 2026-12-06 night, confirmed by the maintainer 2026-12-06; built and deployed the same day)

- A layout becomes a named record (table `layouts`: name, kind, patterns, check), started from a template like the rules (`at-folders`, `children`, `movies`, `shows` as today) and edited on the Admin page; a place picks one by name (`sources.layout` keeps the name). Editing a layout previews it on every place that uses it (the place preview, built), then applies it to their kept trees at once (no rescan, no news).
- Kind `games`: the layout is a list of path patterns below the place, tried in order for each entry of a game folder; the first that matches decides. Segments: `{game}` (a folder; its name is the title and the item key), `@{group}` (a folder whose name starts with the marker written before `{group}`, `@` today; the rest is the release's `folder`), `{release}` (a folder or a file: one release named by itself), `{file}` (a file only), `{folder}` (a folder only). Today's game layouts, written so:
  - `at-folders`: `{game}/@{group}/{release}` (expected), `{game}/{folder}` (read, the Folder check calls it misplaced).
  - `children`: `{game}/{folder}` (expected), `{game}/@{group}/{release}` (expected too: `@Xtra` next to Scene releases).
  - New, from the plan: `{game}/{file}` (files straight in a game folder, each a release); today such a file is a loose-file note.
  - Not yet: `{file}` at the top with the title read from the name (`setup_{title}_{version}_({build}).exe`, parts like `-1.bin` grouped): it belongs with the GOG agent's version parsing.
- The depth the agent lists is the longest pattern's (3 for both game layouts, as now).
- `bundle` (read whole) stays a place setting: it is about one place's folders (`@GOG` in `Games (GOG)`), not about a way of laying out folders.
- Kinds `movies` and `shows` stay built-in (ids in braces, quality labels, seasons and episode counts are rules of their own); their layouts show their pattern read-only (`{title} ({year}) {tmdb-N}`, `{show}/Season NN`).
- The Folder check takes what to expect from each pattern's check mark (expected / misplaced) instead of from the layout's name.
- Built (2026-12-06, branch `step6b`, deployed to the test server): table `layouts` (name, kind `games` / `movies` / `shows`, patterns as a JSON list of `[pattern, expected]`, note), seeded from `layouts.TEMPLATE` by `db.init_db` when empty; `sources.layout` names one. `hoard/layouts.py`: `Layout` (category from the kind, depth = the longest pattern's for games, 3 for movies, all for shows), `Pattern` (marker, takes, text, expected), `parse_pattern`, `pattern_of`, `load`, `get`, `save` (a rename renames every place's layout), `delete` (refused while a place uses it), `from_form`; `read_tree(place, layout, tree, depth)`. A link file (`.url`, `.htm`) is never a release, whatever the patterns. Page `/admin/layouts` (`hoard/layouts_web.py`, linked from Admin): each layout with its patterns and the places that use it; Edit, Copy (games), Delete (unused); add a game layout; Preview runs `trees.preview` with the unsaved layout on the kept tree of every place that uses it; Save applies it to those trees at once (`trees.reread`, a baseline, no news), and a place whose tree is too shallow is asked to scan again (`places.ask_baseline`). Movies and shows: only name and note change. Folder check (`rules_web.check_game`): a release straight in a game folder taken by an expected pattern is judged as a release name (Scene), otherwise it is misplaced (`outside-at-folder`, or `no-at-folder` when the game has no group folder); a group folder taken by a pattern that is not expected is `unexpected-group`; the group folder's full name is read from the release's path. The Rules page says "group folder" instead of a fixed `@`.
- Checked before the deploy on a copy of the test server's database (streamed read-only): the old and new Folder check gave the same 221 findings line for line; rereading all 8 kept trees under the seeded layouts gave the same 4580 releases and 16 notes, no events. Deployed 2026-12-06 (backup `data/hoard.sqlite3.bak-2026-12-06-layouts`, no database step: the server makes and seeds `layouts`): items 3122, releases 4580, events 7 unchanged.
- Neutral template (asked by the maintainer 2026-12-06: a public app should not start from one person's folder names): rule template version 4 drops the origin group folders (`GOG|P2P|SCS|Release|GitHub|GitLab|SourceForge`, `Releases`) and the advice rules that moved the maintainer's old spellings; the extras folder is `Extras|Extra|Xtra|Xtras` (key `at:name:Xtra`, so it is offered as changed), `Update|Updates`, `DLC|DLCs`, and the top-level extras (`Patch|Patches`...) have no advice. A group folder no rule knows is still read as the game itself, named after it. The template layouts are `group-folders` and `release-folders` (were `at-folders`, `children`; `layouts.DEFAULT`); a database made earlier keeps its names until the admin renames them on the Layouts page. The maintainer's old set lives on as test data, `tests/data/rules_example.toml`: the Folder check and Rules page tests use it (`helpers.example_rules`; Rules page tests marked `template` use the template), and it is not shipped. The Folder check's advice puts the place layout's marker (`Layout.marker`) before folder names instead of a fixed `@`. Checked on a fresh copy of the test server's database: the same 221 findings; the Rules page offers 9 changed and 5 gone rules.
- TV shows live at `/tv-shows` (was `/tv`, no redirect; asked 2026-12-07); the category key stays `tv` and pages say "TV Shows". Birth times with wrong ext4 epoch bits (found 2026-12-07 on the test server's `/srv/Media`, an ext4 disk: `stat` shows Birth 2160, 2297, 2434, whole steps of 2**32 s late; 668 times in the kept trees, 10 releases' dates) are moved back by those steps on the server (`layouts.repair_time`, only for a time more than a day in the future); the agent still reports what the disk says. Checked on a copy of the test server's database: those 10 releases get 2023 and 2026 dates, nothing else changes, no events.
- Rules page (same day, asked by the maintainer): the folded sections start closed and remember their state per page in `localStorage` (`app.js`); the template's suggestions are always open; links still open their section; "open all / close all". Nested sections are indented with a line down their side. The rule form's tag is a drop-down of the named tags, switched off unless the rule becomes an extra (the form drops a tag for a non-extra); `scroll-padding-top` keeps a jump (#rule-35) below the sticky top bar. The pages say "group folder" where they said "@ folder", and the Rules page names the markers the game layouts use (`rules_web.group_markers`), so no folder name of the maintainer's is written in the page text (asked 2026-12-06; the template rules and the template layouts' notes are data and keep them as examples). Roles (Game, DLC, Update, Extra) and the movies and shows categories stay fixed in code (confirmed by the maintainer 2026-12-06); tags are the admin's.

Open questions for the two steps, answered in part 1 (Claude, 2026-12-05, to confirm): the depth is the layout's (games and movies 3 levels, shows all of it); no deltas (the test server's biggest tree, `Games (Scene)`, is 5.6 MB of JSON, 0.42 MB gzipped); the server keeps the last tree per place (table `trees`) and events still compare items; the tree has its own endpoint (`PUT /api/v1/sources/{id}/tree`) next to the items snapshot, which store agents keep using.

## Data model

| Entity | Key fields | Purpose |
| --- | --- | --- |
| Source | id, kind (folder, Steam, GOG, Epic, agent), label, badge text or logo, badge color, root path or token hash, last snapshot time | One scanned root or one agent; owns a badge |
| Item | id, source, key, category, sub-category, title, last seen, missing since | One thing a source reports; unique per source and key |
| Release | id, item, label, delivery (files, store, remote), role (main, dlc, update, extra), tag, origin, folder, decided by and rule, location, size in bytes, file count | Something downloadable, or a store entitlement |
| Work | id, category, title, description, genres, release year, cover, confirmed flag | The real game, app or album; groups items from different sources |
| External id | work or item, system (IGDB, Steam, GOG, Epic, GitHub, MusicBrainz), value | Links to outside catalogs; drives matching |
| Override | work or item, field, value | Manual corrections that survive rescans |
| Image | id, local path, kind, original URL | Cached covers and screenshots |

Categories and sub-categories are plain text paths on the item (for example games / GOG), so a new category needs no schema change.

## Agent API

Each agent has its own bearer token, stored hashed on the server (table `agents`); a source belongs to one agent, and the token may replace only its own sources' items.

- `GET /api/v1/agents/me/places`: the folders a folder agent scans, set on the Admin page: `{"agent_id", "places": [{"source_id", "library", "path", "layout", "category", "origin", "bundle"}]}` (step 6a). The agent asks before every round and every heartbeat round.
- `PUT /api/v1/sources/{id}/snapshot`: replace everything this source currently knows.
- `PUT /api/v1/sources/{id}/tree` (folder places, step 6b): the place's folder tree, JSON, gzipped with `Content-Encoding: gzip` or plain: `{"generated_at", "depth", "tree"}`. A listed folder is `{"name", "created", "folders", "files"}`, a folder at the depth `{"name", "created", "size", "count", "newest"}`, a file `{"name", "created", "size", "modified"}` (times UTC to the second). The server reads it with the place's layout, stores the items as for a snapshot and keeps the tree; 422 when it is not listed as deep as the layout needs. `GET .../agents/me/places` gives each place's `depth` (null: everything).
- `POST /api/v1/sources/{id}/heartbeat`: agent is alive, no data change. Answers `{"rescan": true|false}`: true once after the admin pressed Rescan for this source (the answer takes the request); the agent should then scan and send a snapshot. An agent that ignores the body still works.

Snapshot shape:

```json
{
  "generated_at": "2026-10-24T18:00:00Z",
  "items": [
    {
      "key": "gog:asdivine-dios",
      "category": "games",
      "title": "Asdivine Dios",
      "external_ids": {"gog": "1234567890"},
      "links": ["https://github.com/example/repo"],
      "releases": [
        {
          "label": "GOG installer 1.0.0",
          "delivery": "files",
          "role": "main",
          "origin": "GOG",
          "location": {"type": "server_path", "path": "/srv/Storage1/Games (GOG)/Asdivine Dios/@GOG"},
          "size_bytes": 1234567890
        }
      ]
    }
  ]
}
```

Deliveries: `files` (server can read the path; it streams them as files or a zip), `store` (owned on a store, no download, shows a store link), `remote` (only the agent's PC can reach them; the server proxies the agent's URL).

Roles: `main` (the game, movie or season itself), `dlc`, `update`, `extra`; an extra may carry a `tag` (patch, crack, doc...). An agent that knows sends them; otherwise it leaves them out and sends `folder` (the `@` folder, without the @) and the label, and the server's rules decide (`hoard/classify.py`). `origin` is where the files came from; for a release in an `@` folder of the game itself the server takes the folder's name.

Rules:

- A snapshot replaces only that source's items, matched by `key`, so metadata and manual corrections survive.
- An item missing from a snapshot is marked missing and removed after 30 days.
- Empty snapshots are rejected unless `"allow_empty": true`.
- An optional `notes` list (`path` relative to the source's root, `kind` `empty` or `loose-file`, optional `message`) reports what a person may want to tidy; the server keeps the last snapshot's notes per source (table `notes`) for the Folder check page. The folder agent sends them for game libraries (step 3).
- A sleeping PC changes nothing: no snapshot means old data stays.

Events for clients (so a desktop client or other tools can follow updates):

- `GET /api/v1/events?since=<id>` returns events newer than that id. Each has an increasing id, type, game, source, time and read flag.
- `POST /api/v1/events/read` marks events as read, so the page's bell and any client stay in sync.
- Clients use their own token: it can read events and mark them read, but cannot send snapshots.
- A client asks for everything after the last id it saw, so nothing is missed while it was closed.

## Public contract

The agent API is a stable, versioned (`/api/v1/...`), documented contract that other people may build agents against. Keep the server generic even though only games are built first:

- Category registry: an agent can declare a category with name, icon, poster shape and extra fields to show; no server code change needed.
- A free-form fields block on each item for category-only values (author, platform).
- Agents may supply their own description and cover; the server fetches metadata only when they did not.
- Enrichment and duplicate matching are plug-ins keyed by category; a category without them still works with plainer pages.
- Each agent has its own token and can only replace its own source's items.
- Licences: `lgogdownloader` is WTFPL, Playnite is MIT, SteamKit2 is LGPL-2.1 (used as a library), `legendary` is GPL-3.0 and Gameyfin is AGPL-3.0. Run GPL/AGPL tools as separate programs and do not copy their code into this repo without checking the licence.

## Metadata enrichment

Done by the server in a background queue, cached locally (images on disk, API answers in SQLite), so the page never depends on an outside service.

| Category | Source | Matches by |
| --- | --- | --- |
| Games | IGDB first, Steam store as fallback | Title plus year; store IDs from the agent when known |
| Apps | GitHub API via the `.url` file in the folder; web search by name if none | Repository named in the link |
| Music | MusicBrainz plus Cover Art Archive | Artist and album folder names |
| ROMs | ScreenScraper or IGDB; maybe existing LaunchBox and RetroBat data on Storage2 | File hash, or name plus platform |

- Matches above a confidence threshold are accepted; the rest go to a "needs review" list.
- Manual overrides always win and survive rescans.
- Rate limits: roughly 4 requests per second for IGDB, 1 per second for MusicBrainz, a token for GitHub.

## Downloads

Everything is generated while it is sent, never staged on disk.

- Individual files: a page lists each file with its own link. Support HTTP range requests, so a download tool such as `aria2c -c` or `wget -c` can resume. (Buttons that copied an `aria2c` or `wget` command were built in step 4b and removed on 2026-12-02 to keep the page plain; `git log -S aria2c` finds them if they should come back.)
- One zip: an uncompressed ("stored") streaming zip. Walk and sort the files; compute the exact zip length up front and send it as Content-Length; per file write the header, copy in 512 KB chunks while computing CRC32, then write a data descriptor; finish with the central directory. ZIP64 only for files of 4 GiB or more or offsets past 4 GiB. A dropped download starts over.
- The zip builder reads from a local path or an HTTP address with range support, so an agent only has to serve its files.
- Reference implementation worth reading: `StoredZip.kt` in Gameyfin (PaJson/gameyfin fork).
- nginx: separate server block on its own port with the LAN, Tailscale and localhost allow-list and `deny all`; `proxy_buffering off` and long timeouts for downloads.

## Store downloads and staging

A store-only game has no files, so it cannot be zipped. A "fetch to staging" job downloads a local copy first; then the normal download code applies.

1. On a store-only game I click "Download a local copy". The server queues a job for the matching agent (`lgogdownloader` for GOG, `legendary` for Epic, SteamKit2 for Steam).
2. The agent downloads into a staging folder on the server's own disk.
3. Staging is scanned like any other folder, as a source called Staging with its own badge and a Staging tab. Its games are grouped with their store entry by GOG, Epic or Steam id.
4. I decide by hand: move the folder to one of my own folders to keep it, or delete it from staging to drop it.
5. The next scans do the bookkeeping: a game that left staging and appeared in a folder is a local copy now; one that appeared nowhere is gone.

Rules:

- The catalog never moves or deletes my files. The server keeps its read-only mounts; only the fetch agent writes, and only inside staging.
- Items missing from staging are removed at once (no 30-day grace), because deleting is the intended way to discard.
- Show size and age of each staged game.
- Check free space before a job starts and refuse if the game will not fit.
- Idea, unverified: GOG file entries carry a `galaxy_downlink_json_url`; direct links might allow zipping a GOG game without staging it. Check how they work and whether they expire.

## Duplicates

Same game from different sources is grouped into one entry with several copies, one badge per source.

- Match by shared external IDs first (IGDB, Steam app id, GOG id, Epic id).
- Otherwise normalized title plus release year (ignore case, punctuation, words like Remastered or Enhanced Edition).
- Title-only matches are "possible duplicate" and need one click to confirm; the confirmation is stored as an override.
- Enables: a "do I own X?" search across all sources, a view of games owned more than once, and filters for owned but not downloaded.
- First slice, built 2026-12-02: folders (and store entries) whose names are the same once case and extra spaces are ignored (`modules/titles.py` `group_key`, shared by the server and the folder agent) are one game. Nothing is stored: the games list, the home counts, the game page and the section zip work it out when they are built (`hoard/grouping.py`). The list shows one entry per game (origins merged, sizes and downloads added up, Added = oldest main version, Updated = newest version of any kind) and a game is listed when any of its folders passes the filters. The game page shows every copy; where a section has more than one origin its versions sit under a sub-heading per origin (the version's `heading`, set by the agent: the `@` folder name, or the library's sub-category for Scene). Still to do: matching by external IDs, title plus year, the "possible duplicate" confirmation and overrides.

## Web UI

Views: Home, Category (poster grid with filters), Item (cover, description, one entry per source, every version with size, download actions), Search, Review, Admin (sources, agent tokens, rescan, badges).

Two levels: categories at the top (Games first), source tabs inside a category. For Games: Local, GOG, Epic, Steam, plus All. A tab is a filter on the source, not separate data.

| Idea | Answers | Example |
| --- | --- | --- |
| Category | What kind of thing | Games |
| Source (tab) | Where the entry comes from | Local, GOG account, Epic account, Steam account |
| Sub-category | Where the files originally came from, inside a source | Under Local: GOG, Itch, Scene, P2P |

The folder scanner sets the sub-category from config (`Games (GOG)` to GOG, `Games (Scene)` to Scene; `Games` was once `Games (P2P)` and is P2P only when its block says `origin = "P2P"`, else its origin is its name). "GOG" appears twice on purpose: the sub-category under Local means files on my drives from GOG, the tab means games my GOG account owns. Duplicate matching joins them by GOG id, so a game's page shows whether I have a local copy. A local poster's badge is its sub-category, a store entry's badge is its store, a joined game shows both.

Badges: each source has short text or a logo plus a color, drawn in the corner of every poster; a grouped game shows one badge per source.

## Update notifications

The server keeps each source's previous snapshot and diffs it with the new one.

| Event | Detected when | Notified |
| --- | --- | --- |
| New game | An owned item appears in a store source | Yes |
| Game update | Version or build of an owned game changes | Yes |
| New DLC | A game's DLC list gains an entry | Yes |
| Missing item | Absent from a snapshot | Admin view only |
| DLC discount | Needs price data | Not planned |

- The first snapshot of a source only sets the baseline (no event flood).
- Events are stored with a read flag; the page has a bell with an unread count and an Updates list.
- Per-source choice of which events notify. Built so far (2026-12-04): one choice for all sources by kind, `HOARD_NTFY_SKIP` (see Update events below).
- Delivery: the in-page bell always works. Main phone channel is ntfy (HTTP POST to a topic; phones subscribed to that topic get it). Both modes must work and differ only in the server URL:
  - Private (default): self-hosted ntfy container from an optional compose profile, with a login. Phone must reach the server (LAN, or Tailscale when away).
    - iPhone: a self-hosted ntfy server cannot push instantly alone. ntfy's docs describe `upstream-base-url: https://ntfy.sh` in the ntfy `server.yml`: the server sends ntfy.sh only a poll request (message id, hash of the topic, placeholder text, never the real message), which wakes the phone via Apple; the phone then fetches the real message from my server, so it must reach it. Ship the bundled config with this documented and OFF by default (it tells ntfy.sh something happened on that topic). Without it, messages still arrive but can be delayed, up to hours per the docs. Android does not need it.
    - ntfy Web Push needs HTTPS with a trusted certificate; its behavior on iPhone is unverified.
  - Public: hosted ntfy.sh. Topic names are public, so generate a long random topic. Offer a minimal-text option (counts only, no titles).
- Admin page has a Notifications panel: pick mode, show topic to subscribe to, test button.
- Delivery goes through a small notifier interface so email or webhooks can be added later.
- Web push from the page is optional later (needs the page installed on the phone, unchecked).
- ntfy URL, topic and token live in the env file with the other secrets.

## Store agents

**GOG** (`lgogdownloader`, WTFPL, C++): `lgogdownloader --login` once (paste a code; tokens in `galaxy_tokens.json`, keep private). `lgogdownloader --list json` prints a JSON array of owned games: `gamename`, `product_id`, `title`, `icon`, `serials`, `changelog`, `installers`, `extras`, `patches`, `languagepacks`, `dlcs`; each file has name, size, platform, language, version, updated. `--galaxy-show-builds` lists published builds. Key items as `gog:<gamename>`, external id `gog` = `product_id`. Read from source, not yet run against my account.

**First task: test GOG's installer link.** Before writing the GOG downloader, run `tools/gog_probe.py` (read-only; never downloads a whole file, never prints tokens or signed links). It tests the unofficial docs' claim (2016, untested here) that `GET api.gog.com/products/{id}/downlink/installer/{file_id}` returns a secure download link and a checksum link for an offline installer.

1. `pip install requests`. Set `GOG_CLIENT_ID` and `GOG_CLIENT_SECRET` from `gogdl/auth.py` in the `heroic-gogdl` fork. Never commit them.
2. `python3 gog_probe.py login`: open the printed link, sign in, paste the landing address. Tokens go to a private file under `~/.config/hoard-probe/`.
3. `python3 gog_probe.py probe --slug <slug>` (for example `knytt_classic`) or `--id <product id>`.
4. Steps in the output: owned list, slug to id, product info with installers, installer link, 1 KiB Range request, checksum link, old-style `gameDetails` links.

Decision: all of steps 1 to 6 pass with Range 206 -> own Python downloader with resume and checksum. Range returns 200 -> same, restarts on interruption. Step 4 fails but step 7 redirects to a signed link -> build on the old links. Both fail -> wrap `lgogdownloader` for downloads; listing stays own Python. Also record whether file names and sizes match my GOG folders and whether the checksum is an MD5 (helps the Later backup-status feature). `lgogdownloader` is built for Linux (README lists Debian, Ubuntu, Fedora; no Windows instructions seen), which is fine since agents run on the Debian server.

**Versions of local GOG folders** (noted, not built yet; do it with the GOG agent): installers are named `setup_<slug>_<version>[_(64bit)]_(<build>).exe`, extra parts `...(<build>)-N.bin`. A regex parses version and build from the name (tested on my `Games (GOG)` files and the probe's file names; all matched). All files of one release share the build, so build identifies the release. GOG's own download file names use the same pattern, so local and official can be parsed alike and compared. The main installer is the exe with the shortest slug (DLC slugs contain it, either before or after `_-_`) and the one with `.bin` parts; exact answer comes from matching GOG's base-game installer names. Versions like `1.11.2r` or `20180120` cannot be ordered, so compare for equal or different; whether a higher build means newer is unverified. Non-English installer names unchecked.

**Epic** (`legendary`, GPL-3.0, Python): `legendary auth` then paste the code with `--code`. `legendary list --json` prints a dump of each game: `app_name`, `app_title`, `asset_infos` (per platform build version, catalog item id, namespace), `metadata`, `dlcs`. `legendary list-files --json` lists a game's files with hashes. Key items as `epic:<app_name>`. Fallback: Playnite's Epic plugin shows the same flow as plain OAuth code exchange (Epic launcher's public client ID, token renewal, library and catalog services). Not yet run against my account; the `metadata` block may carry images and descriptions (unchecked).

**Pinned tools**: `lgogdownloader` and `legendary` run as separate programs, with versions pinned in the container images; update deliberately after reading their change logs. The agents wrap these tools (also for fetch-to-staging); do not copy their code.

**Steam**: a C# console program built on SteamKit2 (LGPL-2.1, used as a library; main branch active, targets .NET 8 and 10, runs on Linux). The Python library ValvePython/`steam` is NOT used: last commit May 2023, treated as unmaintained. Needs SteamKit2 for build changes and DLC; Steam Web API with a key can list owned games.

Reference code for how store libraries are read: Playnite (MIT) and its extensions repo, `source/Libraries/{GogLibrary,EpicLibrary,SteamLibrary}`. The SDK's `GameMetadata` class is a good checklist of fields.

Both store tools use unofficial endpoints and can break; keep each agent a thin script so it is easy to fix.

## Build stages

1. Folders first: folder agent, server, web UI, file lists, streamed zip.
2. Know what it is: IGDB and GitHub data, covers, duplicate groups, badges.
3. Store libraries: Steam agent in C#, GOG and Epic agents, store-only items, update events, ntfy notifications (private and public mode).
4. Music and ROMs: MusicBrainz and ROM sources, manual overrides.

5. Fetch to staging: the job above, once the three store agents work reliably.

Each stage must leave the earlier ones working.

## Current status (keep this section current with each change)

As of 2026-12-05, version 0.6.0. Stage 1 is done; from stage 2 the grouping of copies and the IGDB lookup are built; from stage 3 the update events, ntfy notifications and a read-only Admin page (merged as #33 and #34); then the scan watchdog and the quicker review page (#36) and Movies and TV Shows with the TMDB lookup (#37); 0.3.1 adds TMDB's logo (#39), "New season" / "New episodes" events and `HOARD_NTFY_SKIP` (#40); 0.4.0 adds the catalog row (#42), libraries spread over several places with a source per place (#43) and the admin password with items keyed by folder name (#44); 0.5.0 adds the steadier games toolbar with "Several copies" (#46), releases with role, tag and origin decided by the server's rules (#49, #50), the admin's Rules and Folder check pages (#51) and editable rules (#52); 0.5.1 adds the Rescan buttons on the Admin page, Scene trainers, cheats, covers, soundtracks and tools tagged like `@Xtra`, and no sub-heading that repeats its section (#55); 0.6.0 adds rules step 5: one rule list in the database, started from a template, with export, import and the template's suggestions. Docker/compose runs on the test server behind nginx (Storage1 game libraries and the `/srv/Media` movie and show libraries scanned, `TMDB_TOKEN` set). Steps 6a and 6b are merged (#60, #61), then the neutral template, `/tv-shows` and the repaired birth times (#62). The test server runs `main` since 2026-12-07 (its database keeps rule template version 3's rules and suggests version 4's; no full wipe since 2026-12-03; sources 1-8).

### Built and working

- Server (FastAPI, SQLite): `PUT /api/v1/sources/{id}/snapshot`, `POST .../heartbeat`, `GET /api/v1/info`. Releases have a `role` (main, dlc, update, extra), a `tag` for extras, an `origin`, and `created_at` / `modified_at`; items have `first_seen`.
- Folder agent: `python -m agents.folder_agent --server URL [--dry-run]` (token from `HOARD_AGENT_TOKEN`) or `--credentials data/folder-agent.json` (Docker). It asks the server for its places and how deep to list each (step 6a, 6b), walks each into a tree (folders and files with size and dates, totals below the depth; symbolic links skipped) and sends it; the server's layouts (`hoard/layouts.py`) make items of it: `at-folders` (`<game>/@P2P|@GitHub|@GitLab|@Release|@SCS|@GOG|@Patches|@Update|@DLC|@Xtra/<entry>`), `children` (Scene), `movies`, `shows`. Loose `.url`/`.htm(l)` files are skipped. If a place cannot be read, nothing is sent for it.
- Wipe recipe for a schema change (done on the test server 2026-12-02): copy the code, `docker compose stop`, delete `data/hoard.sqlite3*`, `docker compose up -d --build`; the server makes the folder agent and its token again; then the places must be added again on the Admin page (since step 6a they live in the database), and the agent scans each within half a minute.
- Web UI: `/` is a start page with one tile per category that has a page (only Games) and its counts; `/games` (a fixed header on a white band with a shadow holds the source tabs and the toolbar; the games scroll inside their own bordered panel, the list's scrollbar and the A-Z column sit side by side at the panel's right edge, and below 700 px it falls back to an ordinary page: source tabs, title search, Origin (the releases' origins) / Has (Updates, DLC, Extras, Several copies, Several places) / Genre / Sort drop-downs of one width that apply at once (Has and Genre are always there, greyed out when there is nothing to pick, so every tab's toolbar has the same shape) (Sort: title, origin, downloads, size, added, updated, with a button that reverses the order; in the list every column header sorts too, and a second click reverses; numbers and dates start biggest first, text from A to Z; the A-Z bar only shows for title A to Z; the URL carries `sort` and `dir`), a Grid / List switch, and the counts "N games · M with more than one copy" on the tab row (a copy is a folder holding the game itself, in any library or on any disk; the second number links to Has: Several copies; Has also offers Several places, titles with folders in more than one place whatever they hold, such as an `@Xtra` next to the GOG copy; on the test server 2026-12-05: 97 games with several copies, 205 in several places); static files are linked with a content hash so a deploy never leaves a stale style.css in the browser; a Grid / List switch that works in the browser without a server request (one markup for both, the class on `#games` decides; the choice is kept in the `hoard_layout` cookie, which the server also reads, and the first game on screen stays in place; the list has a sticky header row), the added date on every poster and list row, an A-Z column in title order (the letter under the pointer grows in place like a deck (neighbours a little less, accent colour, only the glyph is scaled so nothing drifts), the letter of the first game in view is tinted (a grid row can mix letters; at the bottom of the list the last letter; a clicked letter stays tinted while its row is on top or, at the bottom, while its game is in view), a click scrolls the list without adding history entries, `#` and A-Z always show (dimmed when empty) and Å, Ä, Ö follow Z only when a title starts with one (Æ and Ø go with Ä and Ö, other accents with their base letter: Ü is U), the title sort follows the bar's groups (`web.title_order`), the bar comes before the list in the page so a list arriving in parts never narrows, and the list's scroll position is remembered per address in `sessionStorage` so the back button returns to the same spot), at most two badges plus `+N` on posters) and `/games/{id}` (Previous / Next links and the left and right arrow keys to the neighbours in the list the page came from: the list's game links carry its filters and order in the address, and `web.neighbours` builds the same list again with `web.listing`; the Back button goes to that list; sections with count and total size, all starting collapsed (asked 2026-12-07), nested rows that load one folder level at a time with htmx). Files download from `/dl/{version_id}/{path}` with HTTP range support; path safety is in `hoard/files.py` (`resolve_inside`).
- Folder rules: the server decides every release's role and tag with the rule list in its database (see "Step 5 of the rules" below; the template `hoard/rules_template.toml` holds the starting rules). Pages `/admin/rules` and `/admin/folders`. The folder agent's `--check`, `--show-rules` and `check-folders.sh` are gone since step 5. Tried on 1187 real Scene names (2026-12-02): no false positive among the clear words.
- Configuration: since step 6a there is no agent config file: the libraries live in the database (Admin page), the folder agent gets its server from `HOARD_SERVER_URL` and its token from `data/folder-agent.json`. `config/` and `HOARD_RULES_CONFIG` are gone (`.gitignore` and `.dockerignore` still keep an old local `config/` out). `.env` stays in the project folder (Compose reads it there) and `data/` is runtime data.
- Tooling: CI (tests on 3 OS x Python 3.11 and 3.14, ruff, Pyright), the `ANN` annotation rule, the docstring test, a release workflow (worked for v0.1.0), and a GitHub ruleset on `main` ("Protect main branch": a pull request, the 8 checks must pass, merge, squash or rebase allowed, no force-push or deletion, nobody may bypass it, not even an admin; since 2026-12-05 the same as GHAADD's apart from its own checks). Run locally: `python -m uvicorn hoard.main:app --factory`; the agent token is `HOARD_AGENT_TOKEN` in `.env`.
- `tools/gog_probe.py` was run: GOG's installer link works (Range 206, MD5 per 10 MiB chunk), so the GOG downloader will be our own Python. Not built yet.

### Step 1 of the rules: releases (branch `release-model`, 2026-12-05, deployed to the test server the same day)

Steps 1 to 4 below record what was built then; step 5 replaced the built-in tables (`modules/folder_names.py`, `modules/release_words.py`), `rules_off` and the agent's `--check`.

- `versions` became `releases` everywhere (table, snapshot field `releases`, events `new_release` with `release`, `role` and `tag`, URLs `/r/{id}/list`). A release has `delivery` (was `kind`), `role` (main, dlc, update, extra), `tag` (extras only), `origin`, `folder` (the `@` name as the agent saw it), `decided_by` (`agent` or `rule`) and `rule` (`@Update`, `@Zzz (unknown)`, `word nocd`, `word fix (weak)`, `no word`). `items.subcategory`, `fields.origins` and `heading` are gone: an item's origins are those of its main releases, else of any release.
- The server decides role and tag (`hoard/classify.py`) with the old tables, moved unchanged to `modules/folder_names.py` and `modules/release_words.py` (shared with the agent's `--check` and `--show-rules`). Old kinds map to a role and tag (`KIND_ROLE`): origin -> main, update, dlc, extra, and patch / crack / doc / requirement / installer -> extra with that tag. The `[folders]` and `[words]` tables of the folder agent's config still apply: the server reads them at start from `HOARD_RULES_CONFIG` (compose: `/config/folder-agent.toml`; default `config/folder-agent.toml`). Crack before patch (`NoCD_Patch`) is not changed yet.
- The folder agent sends no roles for games: `folder` and `label` (`at-folders`; labels lost their "GOG: " prefix) or `origin` = the library's `origin` or name (`children`, movies, shows). The config key `subcategory` became `origin` (the test server's `config/folder-agent.toml` must be edited at deploy, or ensure-sources fails).
- Pages: game sections Game · DLC · Updates · Extras (`GAME_SECTIONS`); Extras rows carry their tag as a label and are sorted by it; the admin sees the deciding rule under each row. Poster labels DLC / UPD / EXTRA; Has offers Updates, DLC, Extras; the filter parameter is `origin` (was `sub`). Sub-headings in a section: the origin, else the `@` folder, unless that folder only repeats the section (`@DLC` in DLC, `@Update` in Updates, `@Xtra` in Extras: then "Other"; since 2026-12-05). A release in `@DLC`, `@Update` or `@Xtra` takes the library's `origin` when the block sets one, so `origin = "P2P"` on `Games` files them under P2P.
- Deployed 2026-12-05 without a full wipe: with the containers stopped, `DROP TABLE events; DROP TABLE versions; DROP TABLE items; UPDATE sources SET last_snapshot_at = NULL` (works, external ids, the lookup cache, sources and clients kept, so no IGDB re-lookup; NULL makes the rescan a baseline, no event flood). Backup `data/hoard.sqlite3.bak-2026-12-05-release` (main file only; a `-wal` existed, so it may lack the last writes) and `config/folder-agent.toml.bak-2026-12-05-release`. Rescan: 3105 items, 0 events; games 1932 main, 341 update, 7 dlc, 330 extra (33 patch, 24 crack, 11 doc, 11 installer, 10 requirement, 241 untagged); weak words decided 15 (fix 7, addon 4, cracked 3, guide 1); no unknown `@` names. Item ids changed (Anima is now /games/867, RollerCoaster Tycoon 2 /games/1226).

### Step 2 of the rules: one scanner, `@Xtra/<Name>` (branch `rules-step2` on `release-model`, 2026-12-05)

- `agents/folder_agent/scanner.py` `_scan_game` reads every game folder alike (`GAME_LAYOUTS`): each entry of an `@` folder is a release (a `bundle` name the whole folder), each folder without `@` too (origin = the library's `origin`, else its name). Before, `at-folders` skipped folders without `@` and `children` skipped `@` folders. On the test server this adds the 20 folders without `@` in `Games` (store clients `Client (...)`, `Releases`, `Repos`, `Requirements`, `Other`).
- `@Xtra/<Name>`: the server gives the entry's name a tag (`modules/folder_names.py` `XTRA_TAGS`, any case, singular and plural alike; `xtra_tag`): Dox/Docs/HowTo/Manual/Guide -> doc, Patch(es)/Hotfix/Fix -> patch, Crack/NoCD/Keygen -> crack, MOD(s) -> mod, Map(s)/Community Maps/Levels -> maps, Trainer -> trainer, Cheat(s)/Hack(s) -> cheat, OST/Soundtrack/Music -> ost, Cover(s)/Artwork/Art/Wallpaper(s)/Scans -> art, Tool(s)/Editor(s)/Utility -> tool, Save(s) -> save, Source -> source, Requirement(s)/Redist -> requirement, Installer(s) -> installer. Another name is an extra without a tag (rule `@Xtra/<name> (unknown)`). Each entry of `@Xtra` stays one release (a `Patches` folder with three patches is one row). An extra's own `@` name at the top gives its tag the same way (`@MOD` -> mod).
- Folder check: an extra at the top (`@Patch`, `@Patches`, `@Crack`, `@Dox`, `@MOD`, `@Requirement`, `@Installer`...) is `move-to-xtra` ("move it to @Xtra/Patches") instead of a rename; `@Updates` is still `non-standard-name`; role-named folders inside an origin are pointed at `@Xtra/Crack`, `@Xtra/Dox`...; names in `@Xtra` are listed with their tag and an unknown one is an `unknown-xtra` hint. A Scene library may hold `@` folders (checked like elsewhere, not counted as release names). `--show-rules` lists the `@Xtra` names.
- No schema change, no wipe: the next snapshot classifies again. The newly scanned folders would be `new_release` events, so the deploy makes that scan a baseline (`last_snapshot_at = NULL` for the game sources).

### Step 3 of the rules: Rules and Folder check pages (branch `rules-step3` on `rules-step2`, 2026-12-05)

- The folder check's judging moved to `modules/folder_check.py` (`judge_at_name`, `judge_xtra_entry`, `judge_entry`, `judge_release`, `judge_outside`, `spelling_findings`), shared by `--check` and the server, so the page and `folder_report.txt` say the same. The rule tables of `--show-rules` moved to `modules/rule_tables.py`. `modules/release_words.py` `word_hits` lists every kind a name has words of (`guess_kind` takes the first by `PRIORITY`).
- Snapshot `notes` (see Agent API): the folder agent reports empty game and `@` folders, folders with no files and stray files; the server keeps the last snapshot's notes per source (table `notes`, new, so no wipe).
- `hoard/rules_web.py`, admin only, linked from `/admin` (section "Folder rules"):
  - `/admin/rules`: each `@` name, `@Xtra` name and release word with what it becomes (Game, Update, DLC, Extra: tag), where it comes from (default, old spelling, weak, your config), how many current game releases it decided and up to three example games (from `releases.rule` and `folder`); unknown `@` names with advice, `@Xtra` names that give no tag, the count read as the game itself (no word), the weak guesses to confirm, and conflicts (names with words of several kinds, and which won). Rules with no match are greyed out.
  - `/admin/folders`: per place (source) of a game library, the folder check's findings worked out from the stored releases (an `@` folder's name, `@Xtra` entries, role-named entries in an origin folder, Scene words, folders outside `@` folders, a game folder without `@` folder) plus the stored notes, grouped by rule (a group over 10 starts closed); then the spellings across libraries. A place's layout comes from the `[[library]]` blocks of `HOARD_RULES_CONFIG` matched by `root_path` (`Rules.layouts`; without one, `at-folders`). A `bundle` release (the whole `@GOG`) is recognised by its path. A folder holding no files is no release, so the scanner notes it as `empty` (the page lists it; `--check` does not). A game folder holding only files is "no @ folder" in `--check` and its files are loose files (not scanned) on the page. Checked on the test server 2026-12-05 against `--check`: otherwise the same findings (Games 19 move-to-xtra, 57 role-in-origin, 76 name hints; Scene 17 hints; 2 spellings). `--check` stays for a report before a scan.
- `Rules` also kept the config's own `[folders]` table (until step 4 dropped the table).

### Step 4 of the rules: editable rules (branch `rules-step4` on `rules-step3`, 2026-12-05)

- The admin's own rules live in table `rules` (position, scope, glob pattern, role, tag); built-in rules switched off in `rules_off` (`at:Patches`, `xtra:hacks`, `word:fix`). Both new. `hoard/classify.py` `Rules` holds the own rules in order, the switched-off keys and the layouts; `kinds`, `xtra` and `words` are the built-in tables less what is switched off.
- Order (decided 2026-12-05, the suggested defaults): the admin's rules first, in their order, the first match decides; then the built-in ones. A rule's scope is what it looks at: an `@` folder's name (`at`), a name in `@Xtra` (`xtra`) or a release name without `@` (`release`); patterns are globs (`*`, `?`, `[abc]`) matched against the whole name, any case (`fnmatch` on casefolded text). It gives a role and, for an extra only, a tag (a short word). An `@` name that becomes the game itself is the release's origin, as for built-in names. A release decided by an own rule stores `yours #<id>: <pattern>` as its rule.
- `@Xtra` itself cannot be switched off. A switched-off `@` name reads as the game itself (like an unknown one), a switched-off `@Xtra` name gives no tag, a switched-off word counts for nothing.
- Rules page (`/admin/rules`): "Your rules" with their matches, Up / Down / Delete, an add form (looks at, pattern, becomes, tag); every built-in row has Switch off / Switch on. Every change goes to `POST /admin/rules/preview` (what it does in words and every release whose role, tag or origin would move, the first 300 listed) and only `POST /admin/rules/apply` stores it (`hoard/own_rules.py`), replaces the app's rules and decides every rule-decided release again at once (`reclassify`), no rescan and no events; the page then says how many moved. A snapshot that arrives during an apply may still use the old rules; the next one uses the new.
- Reclassifying needs what the agent sent: `releases.sent_origin` (new column) keeps the agent's origin, since `origin` is replaced by the `@` folder's name for the game itself. Schema change, deployed to the test server 2026-12-05 without a full wipe: backup `data/hoard.sqlite3.bak-2026-12-05-step4` (made with SQLite's backup API, so the WAL is in it), containers stopped, `DROP TABLE releases` and `UPDATE sources SET last_snapshot_at = NULL` in a one-off container, then `up -d`: the rescan rebuilt all 4586 releases with no events; items (ids unchanged), works and review choices kept.
- Folder check page: a name an own rule decided is the admin's choice and is not judged (a misplaced folder still is).
- The `[folders]` and `[words]` config tables are gone (`merge_kinds`, `merge_words` removed): the test server's config had none. Messages that said "add X under [folders]" now point to the Rules page.
- Not built (later): an override per release (a rule for one release is possible with its exact name as the pattern), editing a rule in place (delete and add), rules for entries inside origin folders (`@P2P/<entry>`).

### Step 5 of the rules: one rule list in the database (branch `rules-step5`, 2026-12-05, 0.6.0)

- Table `rules` is one ordered list (position, scope `at` / `xtra` / `release`, match `name` / `word`, pattern, role, tag, confirm, advice, enabled, template_key, entries); the first enabled rule that matches decides. Engine: `hoard/classify.py` (`Rule`, `Rules.first`, `Rules.hits`, `classify`); the only fixed things are the word splitting (group after the last hyphen, the game's title words and `Incl.DLC` left out). The extras folder is no fixed name either (asked 2026-12-05): an `@` folder rule with `entries` ("extras folder" on the Rules page) makes each entry of that folder a release read by its own name (scope `xtra`, "names in an extras folder"); the template has `Xtra` and `Xtras|Extra|Extras` (with advice "rename it to @Xtra"). `classify.scope_of` asks the rules. A release with no matching rule: `@` folder -> the game itself with the folder as origin, entry of an extras folder -> what the folder's rule gives (an extra without tag), release name -> the game itself.
- Patterns: globs, alternatives split by `|`. `@` names compare with case; `@Xtra` names and release names without case, runs of spaces as one. `match = "word"` compares each word of a release name.
- Template `hoard/rules_template.toml` (version 3, 45 rules and 14 tag names; version 2 spelled the `@Xtra` rules' names as folders, `Patches|Patch|...`; version 3 added the two extras folder rules) replaces `modules/folder_names.py`, `modules/release_words.py` and `modules/rule_tables.py` (deleted). A new database is seeded on start (`own_rules.seed`, marked by `settings.rules_template`) and every release is decided again once. Each template rule has a key (`scope:match:first alternative`, or `key = ...`); table `template_seen` holds what the admin last saw of each, so a newer template offers its new, changed and dropped rules on the Rules page (Take after a preview, or Ignore / Keep as mine). Raise `version` with every template change.
- Rules page (`hoard/rules_web.py`, `hoard/own_rules.py`, `hoard/rule_set.py`): the rules per scope (place, pattern, becomes, notes, count, examples; Up / Down / Edit / Switch off / Delete), the add/edit form, names no rule knows, To confirm (rules with `confirm`), Conflicts (names several rules with different outcomes match, with the rule numbers), Words no rule knows (in release names of 3+ games, no digits, no title words of any game; "Add a rule" prefills the form), Tags (table `tags`, names editable, new tags; `events.TAG_NAMES` is loaded from it), Export (`/admin/rules/export`, TOML in the template's shape), Import (paste or pick a file), Reset to the template, Start with no rules. Every change except naming a tag and ignoring a suggestion goes through the preview.
- Releases store `rule_id` and `rule` (`#12 word update`, `#3 @Update`, `no rule @Zzz`). Item page: the sub-heading is hidden when a rule put a release in its section because of its `@` folder (was: the folder's kind).
- Folder check (`hoard/folder_check.py`, moved from `modules/`): an `@` name no rule knows is `unknown-folder` (suggestions from the rules' plain names); a rule's `advice` (`{name}` = the folder's name) is an `advice` finding, which replaces `move-to-xtra` and `non-standard-name`; a release decided by a `confirm` rule is a hint. Where a misplaced folder belongs comes from the rules too (asked by the maintainer 2026-12-05; the `WORD_KIND` and `XTRA_FOLDER` tables are gone): `kind_of` reads a folder's name with the `@Xtra` rules, then the `@` folder rules (any case, also without spaces and punctuation), and `folder_for` spells the folder as the first alternative of the first rule giving that tag or role (`@Xtra/Patches`, `@Update`; an `@` rule with advice is skipped). So the template writes each rule's first alternative as the folder should be spelled, and a rule of the admin's own (`@Xtra/Walkthroughs`) is suggested too. `Rule.plain` keeps the written case. Checked on a copy of the test server's database: the same 215 findings except three folders in `@P2P` the old table did not know (`Cheats`, a hint before, `Maps`, `Guides`). No folder name is fixed in the server's code any more; the `@` marker is still the folder agent's (step 6).
- Take all: the template's suggestions can be taken at once (one preview; the keys joined by `|`, which no key holds). A template rule whose first alternative changes keeps its old key with `key = ...`, so it is offered as changed, not as new plus gone; the test server gets 14 changed `@Xtra` rules that move no release.
- Checked on a copy of the test server's database (2026-12-05): the template decides all 2623 rule-decided releases as the old code did except 3 NoCD patches, now cracks (intended). Seeding and deciding again took 0.1 s. Pages looked at in headless Edge on that copy: 15 to confirm, 29 conflicts, 14 unknown words (crackfix 12 games, client, swedish, internal, repack, proper...).
- Deploy (schema change, no wipe needed): stop the containers, `ALTER TABLE releases ADD COLUMN rule_id INTEGER; DROP TABLE rules; DROP TABLE rules_off;` in a one-off container, start: the server makes the new tables, seeds the template and decides every release again (no events).
- `rules.entries` (the extras folder setting) is a schema change too. Deploy without a wipe: stop the containers, `DROP TABLE rules; DELETE FROM template_seen; DELETE FROM settings WHERE key = 'rules_template';` in a one-off container, start: the template (version 3) is seeded again and every release decided again. Only right while the admin has no rules of their own (the test server had none on 2026-12-05); otherwise export the rules first and import them after. Rehearsed on a copy of the test server's database: no release moved, the Folder check gave the same findings.
- Decided by Claude on 2026-12-05; the maintainer's answers the same day:
  - A new rule goes first in its scope's list by default (it is usually an exception); the form can put it last. Accepted for now; the maintainer will judge it after using the page.
  - Alternatives with `|` in one pattern, so the template is 43 rules instead of about 135; one rule per tag in `@Xtra`. Accepted; to be judged in use too.
  - NoCD is its own word rule before Patch (`NoCD_Patch` is a crack); RIP is a rule (the game itself) right after Update. Confirmed.
  - `move-to-xtra` and `non-standard-name` merged into one finding, `advice`, written by the rule. Confirmed.
  - Import replaces the whole list; there is no merge. Confirmed.
  - The Folder check's advice tables `WORD_KIND` and `XTRA_FOLDER`: the maintainer asked whether they were needed; they are now derived from the rules (see the Folder check bullet above).
  - Not asked, Claude's choices: `--check`, `--show-rules` and `check-folders.sh` removed now, as the plan said (the pages replace them; `folder_report.txt` is no longer made); `@Xtra` stays fixed until step 6 (undone the same day: the extras folder is a rule setting now, see above); rules apply to everything the agent did not decide (only games have rule-decided releases today); the template's tag names are added on every start when missing, names the admin changed are kept, Import and Reset replace names they bring.
- Not built: an override per release (a rule with the exact name works), a rule for entries inside origin folders (`@P2P/<entry>`).

### Step 6a: libraries in the database (branch `step6a`, 2026-12-05)

- Table `agents` (kind, label, token hash): every token belongs to an agent, and `sources.agent_id` says whose a source is (`source_from_token` checks that). Kind `folder` is the folder agent compose starts (`python -m hoard.admin ensure-agent --credentials /data/folder-agent.json` finds it by kind and writes `{"agent_id", "token"}` when the file is missing or stale); kind `single` is an agent with one source, made by `create-source` (a store agent later), so it is never taken for the folder agent. `ensure-sources`, `modules/sources.py`, `config/` and `HOARD_RULES_CONFIG` are gone.
- A place is a source of kind `folder` with `root_path`, `layout`, `origin` and `bundle` (JSON list), edited on the Admin page (`hoard/places.py`, `POST /admin/places` with action add / edit / delete; `/admin?edit=N` fills the form, `/admin?delete=N` asks first). The category comes from the layout (`places.LAYOUTS`). A new place gets a rescan request, so the agent scans it within half a minute; a changed path, layout, origin or bundle sets `last_snapshot_at = NULL` and asks for a scan, so that scan is a baseline (no events); a new library name only renames the tab. The Folder check reads the layout from the source (`Rules.layouts` and `classify.load_layouts` are gone).
- Folder agent: no TOML config. `--server` or `HOARD_SERVER_URL`, the token from `--credentials` or `HOARD_AGENT_TOKEN`, `--stall-seconds` (was `stall_seconds` in the config). Each round and each heartbeat round (30 s) it asks `GET /api/v1/agents/me/places`; `build_snapshot` and `watched_snapshot` take one place (the old multi-library snapshot with library-prefixed keys is gone).
- Folder picker (asked 2026-12-05: pick the folder instead of typing it): Browse on the place form loads `GET /admin/pick?path=` (htmx) into a box under the form: the way down from the root, then the sub-folders (hidden, `$RECYCLE.BIN`, `System Volume Information` and `lost+found` left out), each with Use, places already taken marked. It never leaves `HOARD_PICK_ROOTS` (default `/srv`, what compose mounts in both containers, so the server's view is the agent's). `hoard/folder_pick.py` `look` reads a folder in a thread of its own and waits at most 5 s (`LOOK_SECONDS`); a read stuck on a sleeping share is left running and the next look at that path waits on it. Saving a place looks at a new or changed folder: missing, a file or unreadable is refused; no answer in time is saved with a note. A typed folder outside the roots is allowed if it is there.
- Rules page (same branch): every section folds away (`<details class="fold" open>`), a link into a folded section opens it (`app.js` `openTarget`), `h4 .sum` is no longer bold, `h3` and `h4` are smaller than `h2`.
- Deploy (schema change, no wipe): with the containers stopped, a one-off script rebuilds `sources` in place with the same ids (agent 1 = the folder agent, each place's layout, origin and bundle copied from the test server's `config/folder-agent.toml`), keeping items, releases, works and events; then `up -d --build`, and `ensure-agent` writes the new token file. Rehearsed on a copy of the test server's database: items, releases and events counts unchanged, the Folder check gave the same 215 findings per place as before, the places endpoint lists the eight places with their settings, the Admin page shows them (headless Edge).
- Deployed to the test server 2026-12-05 (backup `data/hoard.sqlite3.bak-2026-12-05-step6a`, made with the backup API): the rebuild kept items 3121, releases 4579, events 6; `ensure-agent` wrote the new token; the agent fetched its eight places and scanned each with nothing missing (one real new movie, one event); the Folder check gives the same 215 findings (Games 192, GOG 6, Scene 17, 2 spellings). The test server's old `config/folder-agent.toml` is no longer read and was left in place.
- Decided by Claude, to confirm: the split into 6a and 6b; tokens per agent (one for the folder agent instead of one per place); a library is still the name its places share (no `libraries` table); deleting a place on the page deletes its items (as `delete-source`), after a confirmation. The maintainer's answers (2026-12-05): the split, tokens per agent and the delete confirmed; the path check replaced by the folder picker (built, see above); the libraries table asked about (the Admin page's table stays either way) and not decided yet.

### Step 6b part 1: the agent sends a tree (branch `step6b`, 2026-12-05)

- The folder agent (`agents/folder_agent/scanner.py`) only walks: `build_tree` lists folders and files (size, modified and created time from one `statx` call on Linux) down to the place's `depth` and sends totals (size, count, newest) for the folders at that depth; `watched_tree` keeps the hang watchdog. It sends the tree gzipped to `PUT /api/v1/sources/{id}/tree`. `media.py` and every rule about link files, empty folders, ids in braces and seasons moved to the server. Symbolic links are skipped (there were none on the test server's shares).
- `hoard/layouts.py`: today's four layouts, a straight port of the agent's code onto the tree (`read_tree` returns the items and the Folder check notes); `DEPTH` per layout (`at-folders`, `children`, `movies`: 3 levels; `shows`: all, as a season counts its videos however deep). `hoard/trees.py`: parses the body (gzip limit 512 MiB unpacked), applies it as a snapshot, keeps the last tree per place in table `trees` (new table, no wipe).
- Admin page: a changed layout, origin or read-whole list is applied at once to the kept tree as a baseline (no news, no rescan; "Saved and applied at once"); a changed folder deletes the kept tree and asks for a scan as before.
- Tests scan through `tests/helpers.py` (`Library`, `scan_library`, `build_snapshot`: the agent's walk read by the server's layout), so the old scanner tests check the new pair.
- Checked read-only on the test server before the deploy (a script in the hoard container ran the old agent and the new walk plus layouts side by side): for all 8 places the same items, releases and notes. Walking took 0 to 4 s per place (Scene 4.3 s against 2.7 s before, as it now reads every listed file's created time); trees are 0.1 to 5.6 MB of JSON, 0.02 to 0.42 MB gzipped.
- Deployed 2026-12-05 (backup `data/hoard.sqlite3.bak-2026-12-05-step6b`; no database step, the server makes `trees` on start): all 8 trees accepted, added 0, items 3122, releases 4580 and events 7 unchanged, 8 trees kept (Scene 0.48 MB). The Folder check went from 215 to 219 because four files were moved into `Games (GOG)/Aeterna Noctis` that evening (a real change). The server still holds the unused `agents/folder_agent/media.py` (the tar copy never deletes).
- Preview (step 6b part 2, first piece; same branch): Preview on the place form (`POST /admin/places/preview`, `trees.preview`) reads the kept tree with the form's layout, origin and read-whole list and shows, against what the place holds now, games and releases before and after, the sections, the Folder check notes, new and gone games and every release whose section, tag or origin would move (first 100); nothing is saved. A new folder, or a layout needing a deeper scan, says why it cannot. Tried read-only on the test server: unchanged settings give no change for any place; `@GOG` not read whole would turn 502 releases into 1668 files. Not deployed.
- Rename a library (same branch; the maintainer's question 2026-12-05 about a libraries table): Rename next to a library's badge on the Admin page (`/admin?rename=NAME`, `POST /admin/libraries/rename`) gives every source of that name the new one at once; only the tab changes, nothing is scanned; the name of another library joins the two. A `libraries` table stays out until a library needs settings of its own.
- Posters (same branch): the meta line's pieces ("2 downloads", "added 2026-03-20") never break inside and stack on a narrow card (asked 2026-12-05).

### IGDB lookup (stage 2)

- Tables `works` (one per title group: `category` + `group_key`; status `pending`, `matched`, `review`, `not_found`; `confirmed` when a person decided; title, description, genres, release year, cover image id, IGDB URL, the ranked `candidates` as JSON), `external_ids` (work, system, value) and `api_cache` (IGDB answers, 30 days). Nothing in `items` points to a work, so a rescan never touches it. No `overrides` or `images` table yet: a confirmed work is the stored correction, and covers are files named by IGDB's image id.
- `hoard/igdb.py`: Twitch client-credentials sign-in (the secret goes in the request body, errors never include it), one request per 0.3 s, waits and retries on 429, signs in again on 401. Queries: `search "<term>"` and, when that has no exact hit, `where name ~ "<term>"` (IGDB's search missed Control (2019) for `CONTROL`). Covers come from `images.igdb.com/igdb/image/upload/t_cover_big/<id>.jpg` (264 x 374, checked: a real JPEG). Platform ids checked on the API: Linux 3, PC 6, DOS 13, Mac 14, Web browser 82 (counted as a computer: fan and Flash games).
- `hoard/matching.py`: `search_term` undoes the folder naming rules for searching (`Name- Sub` -> `Name: Sub`, `_` -> space, notes in brackets left out). Accepted alone: exactly one candidate whose name or alternative name is the folder name once case, accents and punctuation are ignored (`EXACT`), or one main game among several such; or the same after dropping edition words (`EDITION`), but only when the folder name has edition words itself. Never accepted alone: a folder name with a note in brackets (`(3D Remake)`), a game IGDB lists only for consoles, a match through another name only while another main game's name starts with the folder name (`Indiana Jones and the Last Crusade`: The Action Game or The Graphic Adventure). A browser game counts as a computer game, but among equal matches the one on a real computer wins (`Toodee and Topdee` 2021 over the 2018 jam version). When nothing reaches `EDITION`, it searches again without edition words. Candidates whose type the note names (Remake) are listed first.
- `hoard/enrich.py`: a background thread, started only when `IGDB_CLIENT_ID` and `IGDB_CLIENT_SECRET` are set (compose passes both from `.env`), woken after each snapshot; works in batches of 25, rests an hour when done, 10 minutes after an error. Covers go to `data/covers/<image id>.jpg`. A person's own search term always ends in review.
- Pages: `/review` (unsure ones first, then not found; each unsure card says why in one line, worked out again from the stored candidates by `decide`: a note in brackets, no exact name, N games with this name, only console versions, a shared front of names, only an edition; per game the candidates as small covers to click, "Search again" under another name, "Not on IGDB"; a "Folder:" line with the first three version names, since a release name often tells the year; candidates IGDB lists only for consoles say "consoles only"; on the list a pick or "Not on IGDB" swaps the card for a one-line "→ chosen game · Change" through htmx, so the page keeps its place, and without scripts the forms still redirect); `/review/{work}` for one game (from the game page's "Change" link; it reloads itself while a new search waits). Covers on posters and on the game page, one catalog row right under the heading, above the source line (`web.catalog_line`, decided 2026-12-04): year, genres, the catalog's title whenever it is not the folder name in other words (also for a Swedish film whose folder has its original title: the maintainer wants the international title shown, 2026-12-05) (`IGDB: “Control”`; compared with `matching.normalize(search_term(...))`, so case, punctuation, the folder naming rules and notes in brackets such as the year do not count), then the links named by catalog alone (IGDB or TMDB first, then IMDb, TheTVDB), then for games "matched by name" until a person confirms and Change / Choose, the agent's own description wins over IGDB's. Games list: Sort "Release year" and a Genre filter. Top bar: "Review" with the number waiting. `/covers/<id>.jpg` serves a cover from disk and downloads a candidate's cover on first view (only ids a work names).
- Grouping (`hoard/grouping.py`): title groups matched to the same IGDB game are one game (`game_keys`, `game_of`); picking another game splits them again. Two different games with the same folder name are still one title group (the `Prey` case): not solved.
- Tried on the real titles from the test server (read-only copy of the database, run from this PC): of 1239 title groups 1078 matched alone, 109 to review, 52 not found (mostly tools, emulators, fan projects). Every match without an exact name was read by hand; the platform rule came from a wrong one (`Heroes of Might and Magic` -> the Game Boy Color game). A full lookup takes about 40 minutes at IGDB's pace (about 1.7 s per title).
- Checked on the test server 2026-12-03: the background thread looks titles up with the real IGDB and saves covers (no errors in the log). Checked 2026-12-04 on a copy of the test server's database (109 unsure, 52 not found) in headless Edge at desktop width and at 390 px (inside an iframe: Edge's headless window has a minimum width of about 500 px, so `--window-size=390,...` shows a cut-off desktop layout, not a phone): fits, candidates three to a row on a phone. Not checked: the in-place swap with a real click (tested through the server's answer only), a real phone.

### Movies and TV shows (merged as #37 in 0.3.0, on the test server since 2026-12-04)

- Folders on the test server (a local ext4 disk, `/srv/Media`, not a share): `Movies` (319, all `Title (Year) {tmdb-N}`, one or more `.mkv` per folder, editions as `{edition-X}` in the file name), `Movies (Unsorted)` (1203 folders: subtitles, `.nfo`, extras folders such as `Trailers`, `Featurettes`, `Subs`; 2 folders without an id, 2 with `{imdb-tt...}`, one with `{tvdb-...}`; collection folders like `Modstrilogin (2001)` holding movie folders with ids), `TV Shows` (22), `TV Shows (Drag Race)` (32), `TV Shows (Unsorted)` (83), all `Show {tvdb-N}/Season NN (years)` plus `Specials`, `Subs`, `Extras`. `Music Videos` (3 loose files) and `Xtras` are not scanned.
- Layouts `movies` and `shows` (since step 6b in `hoard/layouts.py` on the server; first in the agent's `media.py`): layout `movies` (the movie folder is one main version labelled by its video files, e.g. `BluRay 1080p H264 · Extended`; a folder without an id whose sub-folders have ids is a collection, each sub-folder its own movie with `fields.collection`) and `shows` (one main version per `Season NN` folder and `Specials`, labelled `Season 01 (2020) · 10 episodes`, other folders are extras; loose posters and `.nfo` files are skipped). Ids go to `external_ids`, the year to `fields.year`, shows also get `seasons`, `episodes` and `season_episodes` (episodes per season number, `"0"` = Specials). The category comes from the layout (`movies`, `tv`). `--check` skips these libraries. A dry run on the test server (read-only, through stdin) found 1525 movie folders (1516 movies: 9 are in both Sorted and Unsorted) and 137 shows; 22 movie labels fall back to `Movie` (no quality in the file name).
- Server: `hoard/categories.py` lists the categories with pages (name, address, noun, sections, lookup); `/movies`, `/tv` and their detail pages use the games templates (Library instead of Origin, Seasons and Extras sections, links to TMDB / TheTVDB / IMDb on the same catalog row as games, seasons and episodes). Copies of a movie or show are joined by their id (`grouping.copy_key`; the same title with another id stays apart). The top bar and the start page show a category once it holds something. Source tabs only list sources with something in the category. Events say "New movie" / "New show", and ntfy counts them.
- TMDB lookup (`hoard/tmdb.py`, `hoard/media_lookup.py`): with `TMDB_TOKEN` (the API Read Access Token; free for non-commercial use) a background thread looks every movie and show id up (`/3/movie/{id}`, `/3/tv/{id}`; imdb and tvdb ids through `/3/find/{id}?external_source=...`), caches the answers, saves w342 posters as `data/covers/tmdb-<file>.jpg`, and fills a work per id (`group_key` `tmdb:65`): title, description, genres, year. Nothing is guessed, so nothing goes to review; items without an id keep plain pages. The footer of movie and TV pages and the Admin page carry TMDB's attribution (`hoard/templates/_tmdb.html`): their "Alt short" logo (`hoard/static/tmdb.svg`, from themoviedb.org/about/logos-attribution, 12 px high, linked to TMDB) and the notice from section 3 of TMDB's API terms word for word (`tmdb.ATTRIBUTION`). The terms ask that the logo be less prominent than the app's own name, so it stays smaller than "HOARD" in the top bar; the user picked it on 2026-12-04 over "Primary full", which is unreadable at that size. Read from TMDB's docs on 2026-12-04, tested with fakes, then run on the test server the same day against the real API (tmdb ids, and tvdb ids through `/find`, both work).
- On the test server since 2026-12-04: the five media `[[library]]` blocks are in `config/folder-agent.toml` (with comments), the first scan added 1662 items (1525 movie folders, 137 shows) and recorded no events for them. `TMDB_TOKEN` (the API Read Access Token, not the API Key) is in `.env`: 1512 movies and 133 shows matched, 4 of each not found (the shows are Swedish titles; why is not checked). New tables: none, so no wipe.

### Update events (stage 3)

- Tables `events` (type `new_item`, `new_release` or `missing`; source, item, category, title, release label, role, tag, time, read flag; the item link becomes NULL when the item is purged, the title stays) and `clients` (label, token hash). New tables only, so no wipe is needed.
- `hoard/snapshot.py` compares each snapshot with the source's earlier one: a new key is `new_item`, a release whose (folder, origin, label) is new on a known item is `new_release` (what the agent saw, so a changed rule is no news), an item that just went missing is `missing`. A source's first snapshot (no `last_snapshot_at`) is only the baseline. So is the first snapshot that brings a category the source never had (the media libraries joined the folder agent's source: their 1650 movies and shows are not news); new items of that category count from the next one. So a new folder under `@Update` or a new Scene release of a game is a `new_release` with its role and tag. An item with `fields.season_episodes` (a show) is compared by those counts instead of its main releases' labels: a season that had no episodes is "New season" (`Season 3 · 2 episodes`, event role `season`), one with more is "New episodes" (`Season 7 · 6 episodes, 1 new`, role `episode`); a renamed season folder or a deleted episode is no news, and the first scan that brings the counts is their baseline (asked 2026-12-04: a new episode said "New version"). Loose video files next to the seasons give no event.
- `hoard/events.py`: the events API (`GET /api/v1/events?since=<id>&limit=` oldest first with `last_id`, `more` and `unread`; `POST /api/v1/events/read` with `ids` or `up_to`), only for client tokens (`python -m hoard.admin create-client --label X`, `list-clients`); agents' tokens cannot read events and clients' tokens cannot send snapshots. The page has a bell in the top bar with the unread count of new games and new releases (missing items are not counted) and `/updates`: newest first, grouped by day, a tag per event (New game, Update, DLC, Patch, New release...: the extra's tag, else the role), a link to the game, "Mark all as read" (up to the newest event shown, so one that arrives meanwhile stays unread), 200 per page with an "Older updates" link.
- ntfy (`hoard/notify.py`, `deploy/ntfy/README.md`): with `HOARD_NTFY_URL` and `HOARD_NTFY_TOPIC` a thread (started like the lookup, poked after each snapshot) sends the unsent news as one message by plain POST to `<url>/<topic>`: title `HOARD: 2 new games, 1 update` in a header (ASCII only), up to 15 lines in the body, `Click` = `HOARD_URL/updates`, `Authorization: Bearer <HOARD_NTFY_TOKEN>`; `HOARD_NTFY_MINIMAL` sends counts only. `HOARD_NTFY_SKIP` (comma-separated roles or tags) leaves kinds of new releases out of the phone message; they are marked sent and never sent later; new games, movies and shows always go; unset or empty means `extra` (since the release model; before it the same kinds were listed one by one), `none` means nothing is skipped (decided 2026-12-04: the bell keeps counting everything, the setting lives in `.env` until the Admin page can edit settings). The Admin page shows what is not sent. Events have a `sent` flag: a failure tries again after 10 minutes or the next snapshot; events older than a day are marked sent without sending (turning ntfy on does not send the history); missing items are never sent. `python -m hoard.admin test-notify` sends a test (prints no topic or token). compose has an optional `ntfy` service (profile `ntfy`, `binwiederhier/ntfy:v2.38.3`, configured with `NTFY_*` variables: `deny-all`, behind a proxy, listens on 8080, published on `127.0.0.1:7780`, data in `ntfy-data/`, `NTFY_UPSTREAM_BASE_URL` empty so the iPhone relay through ntfy.sh is off; its default is not stated in the docs, so it is set empty on purpose). Checked: the request against a local HTTP server and fakes; on 2026-12-04 on the test server with ntfy.sh (a topic of HOARD's own, the phone app subscribed to it), both the test message and a real message about game updates arrived. Not checked, as the bundled server is not in use: the bundled ntfy server, its nginx block, whether ntfy runs as uid 1000 and accepts an empty `NTFY_UPSTREAM_BASE_URL`.
- Admin password (`hoard/admin_auth.py`, built 2026-12-05): `HOARD_ADMIN_PASSWORD` in `.env`; `/login` sets the `hoard_admin` cookie (`<expiry>.<HMAC of the expiry keyed by a hash of the password>`, 30 days, HttpOnly, SameSite=Lax; a new password signs everyone out; a wrong one waits 1 s; no Secure flag, as nginx's HTTPS is not passed on to the app); `POST /logout`. Routes with `dependencies=ADMIN`: a page redirects to `/login?next=...`, an action answers 403. Admin only: `/review` and its actions, `/admin` and the test button, the folder paths on version rows, "matched by name" and Change / Choose, the lookup's state lines (IGDB not sure / not found, TMDB not found), the Review and Admin links in the top bar (a visitor sees "Sign in"). Open to everyone: browsing, downloads, covers, the bell and `/updates` (marking read too). Without a password nobody is admin. Tests sign in as admin by default (`tests/conftest.py`); the `visitor` fixture uses the real check. Admin page (`hoard/admin_web.py`, `/admin`, link in the top bar): read-only overview of the sources (badge, kind, current and missing items, last scan and heartbeat), the clients (labels only), one Catalogs section (built 2026-12-05, as the names table decided: one row per catalog and category it serves, IGDB for Games, TMDB for Movies and TV Shows, with matched, unsure (linked to the review, IGDB only), not found and waiting, an "off" note with the `.env` settings it needs, then cached answers, covers on disk and TMDB's attribution; `admin_web.CATALOGS`, the categories from `categories.py` by their `lookup`), the event counts, and the ntfy settings (server, topic to subscribe to, whether a token is set, never the token) with a "Send a test message" button whose outcome shows on the page. Tokens are still made on the command line. Rescan (built 2026-12-05, checked on the test server with the buttons): a Rescan button per place and "Rescan all" (`POST /admin/rescan`, admin only) store a request in table `rescans` (new, so no wipe); the folder agent in `--every` mode sends each place's heartbeat every 30 s (`POLL_SECONDS`) between its scans and scans a place at once when the answer says so; the next scheduled round keeps its time. The page shows "rescan asked ..., waiting for the agent" and warns when the agent has not checked in for 2 minutes. A run without `--every` does not poll. Not built: the origins table (logo, colour, priority), badge editing.
- Not built yet: the choice per source (wait for the store agents; then the same list per source, for example GOG: new games and updates), the desktop client. Events for store sources (new game on an account, new build) come with the store agents; the comparison is the same.

### Downloads (step 4b, done)

- `hoard/zipstream.py` streams a stored zip with an exact Content-Length (header, 512 KB chunks with CRC32, data descriptor, central directory; ZIP64 only when needed). Symlinks are skipped; a file that shrinks mid-stream aborts the download. Tested with `zipfile`, ZIP64 only structurally (no 4 GiB file was streamed).
- `/dl/{version}/{folder}` downloads a folder as `<folder>.zip`; `/zip/{item}/{role}` ("Download all as zip" per section) has one top folder per version. No range support for zips: a dropped download starts over.
- File rows have one plain Download button (the aria2c / wget buttons were removed, see Downloads above).
- Checked 2026-12-01: "Download all as zip" for one game through nginx gave a 10.4 GiB zip (11187195818 bytes). `Content-Length` matched the saved file exactly, `python -m zipfile -t` passed, a cancelled download left the server responsive and the log clean. Not checked: a single file over 4 GiB inside a zip, other unzip tools.
- Not done: zipping from an agent's HTTP address (the `remote` kind), empty folders are not stored in a zip.

### Docker and compose (running on the test server)

- `Dockerfile` (one image, `python:3.14-slim`, user 10001) and `compose.yaml`: service `hoard` (runs `python -m hoard.admin ensure-agent --credentials /data/folder-agent.json`, then uvicorn) and `folder-agent` (`--every` minutes, default 360). `/srv` as a whole is bind-mounted read-only with `rslave` propagation (not each share: Docker cannot bind-mount an idle autofs share at boot, the 2026-12-01 reboot test failed with `no such device` and both containers stayed down; the parent folder avoids it, but the containers can then read everything in `/srv`). Settings are in `.env.example`; `deploy/nginx.example.conf` has the download settings.
- Libraries and sources (decided 2026-12-05, moved to the database in step 6a): a library is what a tab shows (a name); a source is one place it is read from (a folder set on the Admin page, later one store account), with its own snapshot. A library spread over two disks is two places with the same name (they may differ in origin); a path may appear once per agent. An item's key is `folder:<folder name>`, so renaming a library only renames its tab. The agent scans and sends each place on its own (`run_place`), so an unreadable or hanging share only freezes its own place; the hang watchdog keeps a stuck thread per path. Tabs group sources by label (`?library=Name`); the Admin page lists each library with one row per place (`folder · source id N`, layout, origin, read-whole `@` folders, Edit, Delete; `list-sources` prints path and layout too) and flags a place whose last scan is over an hour behind the newest of its kind. The item page says "Library: ..."; for movies and TV the sub-category is called Folder. `delete-source --id N` (or Delete on the Admin page) removes a source with its items, releases and events; works (IGDB/TMDB matches, review choices) stay because they belong to titles. `update.sh` runs `docker compose up -d --build --force-recreate` (costs one rescan per update).
- Server deployment: the code is copied to the server with `git archive <branch>` over SSH (not a git clone) and started with `docker compose up -d --build`. Server-only files, not in the repo: `.env`, `data/` (and an old, no longer read `config/folder-agent.toml`). The server's paths, user, ports and nginx block are in `CLAUDE.local.md` (gitignored, kept out of the public repo since 2026-12-05).
- Checked on the test server: build, start, health, automatic token, first scan, a second scan (`updated` 1437, `added` 0), `created_at` on all 2598 versions (via `statx`), read access to Storage1 as uid 1000, the page through nginx. Reboot 2026-12-01 with per-share mounts: failed (both containers exited, `no such device`). After switching to the `/srv` mount a second reboot passed: both containers came up by themselves, the container is healthy, the page answers and a scan updated 1438 items. Locally (dry run and real send, synthetic tree) a missing library folder (a made-up `Storage4`) made the agent exit with "Scan failed, nothing sent". On the test server a throwaway container (`docker run --rm`, uid 1000, `--network none`, test folders in `/tmp`, removed afterwards) did the same for a library folder and for a game folder with `chmod 000` ("Permission denied", exit 1, nothing sent). A share that hangs instead of failing: the scan runs in a thread with a watchdog (`watched_snapshot`); when nothing new was read for `stall_seconds` (config, default 120) the round fails with `No answer for N s while reading <path>` and nothing is sent. A read stuck in the kernel (CIFS `hard`) cannot be cancelled, so the thread is left behind and later rounds fail at once ("still stuck") until it returns; a failed round is retried after 5 minutes (`run_forever`). Tested with a fake `os.scandir` that blocks; not tried with a real hanging share. Not checked: the SMB share revoking access, a scan when the share is idle and mounted later, Storage2/3. A boot with the PC off needs no test: Docker no longer touches the shares at start-up.
- nginx on the test server: a server block of its own (local certificate, LAN + Tailscale allow-list, no buffering, 1 h timeouts, which are idle timeouts between two chunks and not a limit on the whole download) proxies to the app on `127.0.0.1`; details in `CLAUDE.local.md`. HOARD stays private: no public subdomain.
- The folder agent's container has no health check (the image's one asks a web server it does not run).
- My old test libraries `D:\Games_P2P`, `D:\Games_GOG` and `D:\Games_Scene` are gone from this PC; tests use synthetic trees.

**Next (in the order the user wants):**

0. Step 6b is done (#61, #62). The maintainer may take or keep the template's suggestions on the Rules page and give the layouts notes of their own.
1. The user's own folder cleanup, driven by the Folder check page (`/admin/folders`): rename the 16 old or plural `@` names (`@Installers` to `@Installer`, `@Requirements`, `@Patches`, `@MODs`, `@Manuals`, `@Tutorials`), move the 57 role-named folders out of `@P2P` (`Crack`, `Dox`, `DLC`, `Updates`...), fix the 17 game folders in `Games` that have no `@` folder (about 11 are store clients named `Client (...)`; decide whether to ignore them or give them their own category later; a few are `Releases`/`Repos`/`Release` missing the `@`), and fix games spelled differently across libraries (the check reports them).
2. The maintainer goes through the review list on the test server (109 unsure matches).
3. Stage 3 needs the store accounts now: ntfy is decided and works, the kinds sent are chosen with `HOARD_NTFY_SKIP`; the choice per source waits for the store agents. The store agents need the maintainer's logins.
4. Stage 2 continued: matching copies by store ids (with the store agents), title plus year for title groups that hold two different games, the "possible duplicate" confirmation, then the Admin page with the origins table.
5. Maybe: filters, search and sort refreshing only the panel (htmx) instead of reloading the page; colours and a theme (the user will decide later).

Not verified with a real pointer or real navigation: the letter column's hover effect and the Back button / scroll restore (checked only in a headless browser and by reading the code).

### Open decisions and ideas

- ntfy: decided 2026-12-04, HOARD uses ntfy.sh, not its own server. HOARD has a separate long random topic (different urgency, muted separately, a leaked name exposes one stream only). The bundled `ntfy` compose profile stays in the repo for others but is not run on the test server. The comparison is in `deploy/ntfy/README.md`.
- Folder naming rules (":" becomes "-", forbidden characters become "_") are decoded only for the IGDB search (`hoard/matching.py` `search_term`); pages still show the folder name.
- Editions live inside one plain game folder (`<game>` holds `<game>`, its Special and Ultimate Editions; told 2026-12-03), so a folder's IGDB match is the base game.
- Versions: no version column for now; wait for a bigger data sample. The GOG file name pattern is noted above.
- Origins table (logo, colour, priority per origin) comes with the Admin page in stage 2. "Newly released" comes from IGDB. A version's date is its `created_at` (a Windows creation date, then `modified_at`, then the item's `first_seen`). "Added" is the oldest date among the game's main versions (else among all its versions): a later update does not change it. "Updated" is the newest date of any version. Both show in the list, on the poster (Added, or Updated when sorted by it) and on the game page (Updated only when it differs); each version row shows its own date. The game page has a "← Games" button that goes back in the browser history when you came from the list (filters and scroll position return) and otherwise links to `/games`. On the test server the CIFS mount does store a birth time, but Python's `os.lstat` has no `st_birthtime` on Linux, so the agent reads it with `statx` through `ctypes` (`_statx_birthtime`, checked on the server). A game folder that was copied keeps its new creation date, which is what "Newly added" should show.
- `@GitHub|@GitLab/Repo` is source code and `Release` the built game, but both count as main for now. A `Crack` folder left under `@P2P` is listed as main.
- Folder sizes are not shown in nested rows (listing is lazy; sizes on a share are slow).

## Open questions

- Fork Gameyfin (Kotlin, Spring Boot, AGPL-3.0) or build the Python server? Current leaning: own Python server.
- Folder layouts for apps, music and ROMs: need tree views like those for games before stage 4.
- Staging: size cap, and whether old staged games only trigger a reminder.
- Can existing LaunchBox and RetroBat metadata on Storage2 be reused?
- Whether the Epic `metadata` block and the GOG listing are enough, or enrichment must fetch more.

## Later (not in the first stages)

- Backup status: compare a store game's file list with the matching local folder (backed up, partial, outdated, missing DLC). GOG first (real installer files); Epic and Steam need investigation. The scanner should be able to report per-file names and sizes.
- Price and discount alerts (needs price data).
- Other categories (books, music, ROMs, apps) and other people's agents.
- Web push to the phone.
- A desktop client, notifications first: a small Python GUI (GHAADD style) that polls the events endpoint, shows desktop notifications, keeps an unread count on its tray icon, lists the latest events and opens the game's page on a click. It complements ntfy and does not replace it. Catalog browsing in the client can follow later.
- Direct GOG zips without staging, if GOG's download links allow it.
- Titles in the original language: TMDB answers in English, so 237 of 1512 matched movies on the test server show TMDB's title on the catalog row (mostly Swedish, Danish and Norwegian films, whose folders carry the original title; the cached `/3/movie` answers have `original_title` and `original_language`). Decided 2026-12-05: keep showing the international title; asking TMDB in another language (its `language` parameter) is turned down for now.

## Code rules

- **No legacy baggage, no migrations before v1.0:** do not add migration code, dead columns or tables, or compatibility shims. When the schema or a stored format changes, change it in place (`hoard/db.py` `SCHEMA`) and wipe the database: delete `data/hoard.sqlite3*`, create the source again with `python -m hoard.admin create-source` (the token hash lives in the database, so put the new token in `.env`) and rescan. Say so when a change needs a wipe. Migrations are considered only after v1.0 is live, and only when asked.
- **Comment style** (same as GHAADD): every module, class and function (nested helpers too) gets a `"""docstring"""`: one summary line (imperative, "Return ...", "Build ..."), then at most 3-4 lines of why/how/gotchas, 5 lines in total, lines of at most 120 characters, no Args/Returns sections (the type hints carry that; mention a parameter only when its meaning is not obvious). Everything inside a function body is a `# comment`, never a bare string. Rationale that does not fit the docstring goes into a `#` comment at the code it explains. Command line tools put their usage text in a `USAGE` constant (used as the argparse epilog), not in the module docstring. Tests are not covered; `tests/test_docstrings.py` enforces the rule on `hoard/`, `agents/`, `modules/` and `tools/`.
- **Type annotations:** every parameter and return value in `hoard/`, `agents/`, `modules/` and `tools/` is annotated (Python 3.11 syntax: `str | None`, `list[str]`). `ruff` enforces it (`ANN` rules, so CI fails on a missing one); tests are exempt, and an explicit `Any` is allowed for JSON-shaped data. This is why docstrings have no Args/Returns sections.
- **Line endings:** LF everywhere (`.gitattributes`, `.editorconfig`), also on Windows.
- **Close every SQLite connection:** use `try/finally` with `conn.close()` or `contextlib.closing()` (sqlite3's own `with` only ends the transaction). An unclosed one is a `ResourceWarning` on Python 3.13+ and keeps Windows from deleting the `.db`; `pytest.ini` turns that warning into a test failure.
- **Verification (end of every change):** run `python -m pytest -q`, `python -m ruff check .` and `python -m pyright` (0 errors; activate `.venv` first so Pyright sees the packages), and only then report the work as done; say plainly if any is red or was not run. Add or update tests for new behaviour. There are no Pyright exclusions: do not loosen `pyrightconfig.json`; fix the type, or use a one-line `# pyright: ignore[rule]` with a stated reason. A change that only touches docs or comments needs none of these.
- **Pinned around a bug:** `requirements.txt` holds `opentelemetry-api<1.46` because FastAPI 0.165.1 calls its `get_logger` the old way and every request fails with 1.46 (found 2026-12-04); remove the line once a FastAPI release fixes it.
- **Version:** `modules/app_info.py` is the single source of the version number (semantic, `MAJOR.MINOR.PATCH`); do not copy it elsewhere.
- **Commit messages and release notes:** Markdown where possible: a short imperative subject line, then a body with bullet lists and `code` names.
- **Continuous integration:** `.github/workflows/ci.yml` runs on every pull request and every push to `main`: the tests on Ubuntu, Windows and macOS with Python 3.11 and 3.14, `ruff check .`, and Pyright (0 errors). Python 3.11 is the minimum (`tomllib`, `datetime.UTC`). A red CI means the Verification rule is not met.
- **Deploy before the pull request (decided 2026-12-02):** the maintainer wants to see a change on the test server before it is merged. Claude works on a branch, never on `main`, commits there and runs the Verification checks. After the maintainer's yes (see the server access rule), Claude deploys the branch (`git archive <branch>` over SSH, then `docker compose up -d --build`; `update.sh` needs a `sudo` password Claude does not have). The maintainer can deploy by hand instead: `python tools/make_dist.py` writes `dist/HOARD-<version>-<commit>.zip` (the release's file list, no top folder, never `.env` or `data/`), then in the HOARD folder on the test server `unzip -o <zip> && ./update.sh` (unzip does not delete files removed from the code) and the maintainer looks at it on the real data. Only when it is approved does Claude push and open the pull request; if it is not, Claude keeps iterating on the branch. After the merge the server already runs the same code, so nothing is redeployed unless the branch changed in review. Rules: a change that needs a schema change is deployed to the live instance like any other, with the wipe recipe (decided 2026-12-03: the database is of no concern during development, everything in it is rescanned; no throwaway second instance needed); the deploy still needs the maintainer's yes; a branch that is dropped means redeploying `main`; Claude always says which branch the server is running.
- **Release workflow (who does what):** Claude works on a branch, never on `main`, and commits there. Claude pushes the branch and opens the pull request (`gh` is installed; call it by full path `C:\Program Files\GitHub CLI\gh.exe` when a terminal has a stale PATH) and hands over the link. The maintainer waits for a green CI, squash-merges and deletes the branch. For a release Claude also bumps `modules/app_info.py` and writes `HOARD_RELEASE_NOTES.md` (gitignored) as Markdown. After the merge Claude pulls `main`, creates the annotated tag with `git tag -a vX.Y.Z -F HOARD_RELEASE_NOTES.md --cleanup=verbatim` and pushes it without asking again; `.github/workflows/release.yml` then makes the GitHub release (title "HOARD X.Y.Z", the tag message as notes, a zip of the files listed in its "Build the zip" step: a new file the app needs at run time must be added there). The workflow fails without making a release on a lightweight tag, an empty tag message, or a tag that does not match `__version__`. Claude deletes the local branch afterwards.

## How to work with me

- I am comfortable with Python; my C# is rusty and I have not used Kotlin. Prefer Python and shell for new code; use C# only for the SteamKit2 part.
- Say plainly when something is read from code or docs but not run or verified.
- Check external tools' real options before claiming them.
- Keep each stage small and runnable; do not build later stages early.
- Never write secrets into files that are committed.
