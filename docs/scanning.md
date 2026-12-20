# Scanning: places, folder agent, layouts, rules, Folder check

Everything is decided on the server: HOARD is public and other people's folders will not look like the maintainer's. The folder agent only walks folders and reports what it finds. Store agents are different: their structure comes from the store, so they send items.

## Places and libraries

Code: `hoard/places.py`, `hoard/libraries.py`, `hoard/admin_web.py`, `hoard/folder_pick.py`.

- A library is what a tab shows (a name). A source is one place it is read from, set on the Admin page: path, layout, origin, read-whole `@` folders (`bundle`), scan interval. A library on two disks is two places with the same name (they may differ in origin). A path may appear once per agent.
- A library holds one category (from the layout). A place or rename that would mix categories is refused.
- An item's key is `folder:<folder name>`, so renaming a library only renames its tab. Renaming to another library's name joins the two. Settings follow a rename when the old name has no places left (`libraries.follow_rename`).
- A new place gets a rescan request. A changed path, layout, origin or bundle is a baseline (no events): applied at once to the kept tree, or, for a new folder or a layout needing a deeper tree, asked as a new scan. Preview on the place form (`trees.preview`) shows what would change first.
- Delete (or `delete-source --id N`) removes the source with its items, releases and events; works (catalog matches, review choices) stay.
- Folder picker: never leaves `HOARD_PICK_ROOTS` (default `/srv`). `folder_pick.look` reads in its own thread and waits 5 s; a read stuck on a sleeping share is left running. Missing or unreadable folders are refused; no answer in time is saved with a note.
- Order: `libraries.position` (arrows on the Admin page) orders libraries within their category; the category order is the `settings` row `category_order`. It decides the Admin table, source tabs, Folder check, start page cards, breadcrumb and Review sections.
- Missing count on the Admin page links to the place's missing items with "Forget them now".

## Scan schedule

- Per place `sources.scan_every` minutes (NULL = `HOARD_SCAN_EVERY_MINUTES`, else 360; 0 = only on Rescan). Changing it does not rescan.
- The server keeps the schedule (`places.due_at`, `places.take_scan`) and answers through the heartbeat. A taken scan stays in `rescans.taken_at` until its tree arrives; after 10 minutes (`SLOW_SCAN`) the page says it most likely failed. A failed scan is retried when the interval is up again. A place due over 2 minutes and not taken is "overdue: is the agent running?".
- The Libraries table refreshes itself with htmx (every minute, every 5 s during a scan).

## Folder agent

Code: `agents/folder_agent/scanner.py`, `__main__.py`.

- `python -m agents.folder_agent --server URL [--dry-run]` (token from `HOARD_AGENT_TOKEN`) or `--credentials data/folder-agent.json`. `--watch` (Docker) scans nothing at start, only what heartbeat answers name; it polls every 30 s. `--stall-seconds` (default 120). No config file: it asks the server for its places.
- `build_tree` lists folders and files down to the place's `depth`, with totals below it. Times come from one `statx` call on Linux (`os.lstat` has no birth time there). Symlinks are skipped.
- One place at a time, so an unreadable or hanging share only freezes its own place. If a place cannot be read, nothing is sent for it.
- Watchdog (`watched_tree`): the scan runs in a thread; no progress for `stall_seconds` fails the round. A read stuck in the kernel (CIFS `hard`) cannot be cancelled, so the thread is left behind. Tested with a fake `os.scandir`, never with a real hanging share.
- Size of trees (2026-12-05, the biggest, Scene): 5.6 MB JSON, 0.42 MB gzipped. No deltas.

## Layouts

Code: `hoard/layouts.py`, `hoard/layouts_web.py` (page `/admin/layouts`), `hoard/trees.py`.

A layout is a named record (table `layouts`), seeded from `layouts.TEMPLATE`; a place picks one by name. Template layouts: `group-folders` (`layouts.DEFAULT`), `release-folders`, `movies`, `shows`. An older database keeps its older names. Kinds: `games`, `movies`, `shows`.

Games: a list of path patterns below the place, tried in order for each entry of a game folder; the first match decides. Segments: `{game}` (its name is the title and key), `@{group}` (folder starting with the marker; the rest is the release's `folder`), `{release}` (folder or file), `{file}`, `{folder}`. Each pattern has a mode: `expected`, `misplaced` (read, Folder check reports it with the pattern's `advice`; `{name}` is the folder) or `ignore`. `layouts.rest` (`misplaced` default, or `ignore`) is "anything else"; a file nobody takes is a loose-file note. A link file (`.url`, `.htm`) is never a release. `bundle` (read a folder whole as one release) is a place setting, not a layout one. Depth is the longest pattern's.

Movies (`{title} ({year}) {catalog-ID}`, depth 3): the movie folder is one main release labelled by its video files (`BluRay 1080p H264 · Extended`, editions from `{edition-X}`). A folder without an id whose sub-folders have ids is a collection (`fields.collection`).

Shows (`{show} {catalog-ID}/Season NN`, all levels): one main release per `Season NN` and `Specials`; other folders are extras. `fields.seasons`, `episodes`, `season_episodes` (`"0"` = Specials).

Settings of movie and show layouts (patterns themselves are fixed in code):

- `videos`: file types counted as video (`layouts.VIDEO_SUFFIXES` in the template).
- `ids` (default on): read `{tmdb-N}`, `{tvdb-N}`, `{imdb-N}` in folder names; off keeps braces in the title.
- `loose` (movies only, default off): a video straight in the library is a movie (key `file:<name>`, title and year from the file name, same-named files in `location.also`). Sidecars are not counted in the size or offered for download.

Saving a layout previews it on every place that uses it, then applies it to their kept trees at once (`trees.reread` = `apply_snapshot(reread=True)`: baseline, keeps last scan time). Any kind can be copied; a layout in use cannot be deleted.

`layouts.repair_time`: birth times more than a day in the future are moved back by whole steps of 2**32 s (wrong ext4 epoch bits, seen on a real disk).

A `bundle` folder holding GOG installers (`setup_<name>_<version>_(<build>).exe`, `hoard/gog_names.py`) is read by file names. One clear game: one release labelled with its version, `GOG (v1.5.6)`. Several installers and a clear base game (its name starts the others or follows a `_-_` in them; failing that, the installer with its parts is at least 2x the size of the next, `gog_names.DOMINANCE`): the game, plus one DLC release per other installer with its `-N.bin` parts and `.md5` (`location.only` lists the files; the path stays the folder; leftover files go with the game). Downloads, lists and zips of such a release only see its own files. Unclear folders stay one plain release and get a hint on the Folder check (`gog-unclear`: several installers and no clear game; `gog-version`: no version in the name).

On the Folder check page a finding about one game, movie or show links its path to that title's page (change the match or id there); the agent's notes link to their game folder when it is an item; findings across libraries have no single title and are not linked.

Not built: `{file}` at the top level with title and version parsed from the name; reading `dlc` / `extra` subfolders of a GOG folder (see [plans.md](plans.md)).

## Rules (role, tag, origin)

Code: `hoard/classify.py` (engine), `hoard/own_rules.py`, `hoard/rule_set.py`, `hoard/rules_web.py` (page `/admin/rules`), `hoard/rules_template.toml`.

- Who decides a release's role, strongest first: a manual override per release (not built; a rule with the exact name works), then a store's own data (not built), then folder rules. Each release stores `decided_by`, `rule_id` and `rule`.
- Table `rules` is one ordered list: position, scope (`at` = group folder name, `xtra` = name in an extras folder, `release` = release name), match (`name` / `word`), pattern, role, tag, confirm, advice, enabled, template_key, entries. The first enabled match decides. Nothing is fixed in code except the engine and its word splitting (group after the last hyphen, the game's title words and `Incl.DLC` left out).
- Patterns are globs, alternatives split by `|`. `@` names compare with case; extras names and release names without case.
- `entries` marks an extras folder: each of its entries is a release read by its own name.
- No match: group folder -> the game itself with the folder as origin; extras entry -> an extra without tag; release name -> the game itself.
- Roles are fixed in code; tags are the admin's (table `tags`, names editable).
- Template: neutral (no maintainer-specific folder names). **Raise `version` with every template change.** A template rule's first alternative is how the folder should be spelled (the Folder check suggests it); if it changes, keep the old key with `key = ...` so it is offered as changed. A newer template only offers its changes (table `template_seen`); nothing changes until the admin takes them. The maintainer's own old rule set is test data: `tests/data/rules_example.toml`.
- Page: add/edit (a new rule goes first by default), Up/Down, switch off, delete, preview before every change, Export, Import (replaces the whole list), Reset to template, Start empty, names and words no rule knows, To confirm, Conflicts. Applying reclassifies at once without a rescan or events.

## Folder check

Page `/admin/folders`, code `hoard/folder_check.py`, `rules_web.check_game`. Worked out on the server from stored releases and notes, grouped per place.

- Game places: unknown group folders, rule advice, `confirm` guesses, misplaced folders (`outside-at-folder`, `no-at-folder`, `unexpected-group`), role-named entries inside an origin folder, unknown extras names, empty folders and loose files.
- Movie and show places: folders without an id (`no-id`, only when the layout reads ids).
- Across libraries: spellings, `catalog-name` (a matched title whose folder names differ between libraries), `catalog-differs` (a folder name that is neither the catalog's title nor its original title; editions, years and bracket notes do not count).
- A name decided by the admin's own rule is not judged; a misplaced folder still is.

## Forms

New settings forms use the macro `row` in `hoard/templates/_settings.html` (control left, explanation right; stacked below 700 px). No folder name of the maintainer's belongs in page text; pages say "group folder" and use the layout's own marker.
