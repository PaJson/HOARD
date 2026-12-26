# HOARD

**Home Owned-library Archive, Registry and Downloader.** Don't trust the stores to stay online.

A private web app that catalogs everything you own (games first; apps, music and ROMs later), whether it sits on your drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists releases, offers downloads (single files or one streamed zip), groups duplicates across sources and notifies you about updates.

Runs on a home server behind a reverse proxy. It is meant for LAN or Tailscale use only and must never be exposed to the public internet.

## Status

Version 0.1.0: a server and a folder agent that catalog games from folders, with a web UI, file downloads and streamed zips, covers and descriptions from IGDB, update events and phone notifications. Store accounts come later. See [docs/plans.md](docs/plans.md) for the build stages and [CLAUDE.md](CLAUDE.md) for an overview of the design.

## Check your folders

The folder agent only reports what it finds; the server decides what each folder is. Its rules are one ordered list on the admin's Rules page (`/admin/rules`): each rule looks at a group folder's name (`@Update`), a name in an extras folder (`@Extras/Patches`) or a release name (whole name or single words, globs and `|` alternatives) and says what it becomes (the game itself, DLC, an update or an extra with a tag); the first switched-on rule that matches decides. A new database starts from the template `hoard/rules_template.toml`, which holds no one's own folder names (a group folder no rule knows is read as the game itself, named after where it came from); every rule can be edited, moved, switched off or deleted, each change previewed before it applies to every release at once, and a newer HOARD offers its template's new or changed rules without changing yours. The rules can be exported and imported as a TOML file. The page also lists names no rule knows, decisions to confirm, conflicts and frequent words no rule knows. The Folder check page (`/admin/folders`) lists the folders that do not follow the rules (unknown group folder names, folders a rule asks you to rename or move, role folders inside a group folder of the game itself, loose files, empty folders, the same game spelled differently).

## Run with Docker

Needs Docker with compose. The shares are expected at `/srv/Storage1`, `/srv/Storage2` and `/srv/Storage3` (the whole `/srv` folder is mounted read-only, edit `compose.yaml` for another path).

```
cp .env.example .env                                   # optional settings, see the file
install -d -o 10001 -g 10001 data                      # database and the agent's token live here
docker compose up -d --build
```

The server listens on `127.0.0.1:7777`; put nginx in front (`deploy/nginx.example.conf`). On start the server makes the folder agent and keeps its token in `data/folder-agent.json`. Sign in as admin and add your libraries on the Admin page (`/admin`, see below); the agent asks the server for them before every scan, scans a new one within half a minute and then every 6 hours (`HOARD_SCAN_EVERY_MINUTES`), or at the interval set for that place on the Admin page. If the containers cannot read the shares, set `HOARD_UID` and `HOARD_GID` to their owner.

For an uptime monitor (Uptime Kuma or similar), ask `/health` (GET or HEAD): it needs no sign-in and answers `200 {"status": "ok", "version": "..."}` while the server runs and can read its database, `503` when it cannot. The container's own health check asks the same address.

Nothing is served without signing in at `/login`: someone who is not signed in sees the logo and a Sign in link, and every other address sends them to the form (the agent and client API under `/api/` use bearer tokens, `/health` stays open). Set `HOARD_ADMIN_PASSWORD` in `.env` for the admin (everything, the Review and Admin pages, every change to the catalog and the folder paths) and `HOARD_USER_PASSWORDS` (named, `'{"laptop": "abc", "desktop": "def"}'`, or a JSON list or comma-separated; one per computer) for users, who can browse, download and read the Updates page but not use the admin things. The admin's Downloads page (`/admin/downloads`) lists every download with its time, the name of the password used, the address (from nginx's `X-Forwarded-For`), what it was and how it ended, with progress and speed while it runs; days fold and rows older than a year are deleted (`HOARD_DOWNLOADS_KEEP_DAYS`). Remove a user password to sign that computer out. Without any password nobody can sign in.

### Libraries and sources

A library is a name, and a tab on the category pages (Games, Games (GOG), Movies...). A source is one place a library is read from: a folder, disk or share now, a store account later. Each place is scanned on its own, so a share that cannot be read keeps its last state without holding up the others. One library can have several places: give two places the same library name.

Places are added, changed and deleted on the Admin page (`/admin`, Libraries). A place has:

- a library name (its tab) and a folder, the path as the folder agent sees it (`/srv/Storage1/Games (GOG)`): Browse picks it from the folders under `/srv` (`HOARD_PICK_ROOTS` for others), or type it; a new folder is checked when it is saved, and one on a share that does not answer within 5 seconds (a sleeping PC) is saved unchecked;
- a layout, from the Layouts page (`/admin/layouts`), where layouts are named, written as path patterns and previewed; the template has `group-folders` (`{game}/@{group}/{release}`: group folders such as `@Update`, `@DLC`, `@Extras/<Name>`, and one named after where the game came from), `release-folders` (`{game}/{folder}`: Scene release folders), `movies` (`<Title (Year) {tmdb-123}>`) and `shows` (`<Show {tvdb-456}>/Season 01`);
- an origin (where its releases came from, shown as a badge; empty: the library's name);
- for games, the `@` folders whose whole content is one release (`GOG`: an installer and its `.bin` parts).

The agent asks for its places before every scan (`GET /api/v1/agents/me/places`), so a change needs no restart. It only lists the folders and files it finds (with sizes and dates) and sends that tree; the server's layouts decide what is a game, a release, a movie or a season, and keep the last tree, so a changed layout, origin or `@` folder list applies at once, without a rescan. Items are keyed by their folder names, so renaming a library only renames its tab: no news, nothing missing. A new place's first scan only sets what it has, and so does the next scan after its folder, layout, origin or `@` folders changed, so neither floods the Updates page. Deleting a place takes its items, releases and events with it; catalog matches and review choices belong to titles, not places, so they stay. On the command line:

```
docker compose exec hoard python -m hoard.admin list-sources              # id, kind, library, path, layout
docker compose exec hoard python -m hoard.admin delete-source --id 4      # its items, releases and events go
```

A new source gets the highest id plus one, so after deleting every source the numbering starts at 1 again.

### Layouts

A layout says how a library's folders are laid out, so HOARD knows which folder is a game (or a movie or a show) and which folders or files are its releases. The Layouts page (`/admin/layouts`) lists them with the places that use each. A game layout is a list of path patterns below the place, one level per `/`:

- `{game}`: a game folder; its name is the title.
- `{release}`: a folder or file that is one release, named by itself; `{folder}` takes only a folder, `{file}` only a file.
- `@{group}`: a group folder, one whose name starts with the marker written before `{group}` (here `@`). Each entry in it is a release, and the rules on the Rules page read the group's name without the marker (`@Update` is an update, `@GOG` the game itself from GOG).

The first pattern that takes an entry of a game folder decides; group patterns are tried first, so a marked folder is never read as a release. A file no pattern takes is listed by the Folder check as a loose file; a folder no pattern takes is left out. Each pattern is *expected* or not. An expected pattern is how the library should look. One that is not expected is still read, so nothing disappears, but the Folder check reports what it takes as misplaced; the Layouts page marks such a pattern "read, not expected". In `group-folders`, `{game}/{folder}` is not expected: a folder straight in a game folder, outside any `@` folder, is scanned as a release and reported as "not inside a group folder".

Every change to a layout can be previewed on the last scan of each place that uses it, and is applied to them at once when saved, without a rescan and without news. Movies and shows are read by built-in code (ids in braces, `Season NN` folders, episode counts): their pattern is shown as "built in", and only their name and note can be changed.

### Covers and descriptions (IGDB)

With `IGDB_CLIENT_ID` and `IGDB_CLIENT_SECRET` in `.env` the server looks every game up on [IGDB](https://www.igdb.com) in the background (at most about 3 requests a second) and shows its cover, description, genres and release year. Covers are saved in `data/covers`, answers in the database, so the pages never wait for IGDB. Only a sure match is accepted on its own: the same name once case and punctuation are ignored, or the same name without edition words like Remastered. Everything else, and every folder name with a note in brackets such as `(3D Remake)`, waits on the Review page, where one click picks the right game, a new search tries another name, or "Not on IGDB" stops asking. Your choices survive rescans. To get the two values, register an app at <https://dev.twitch.tv/console> (a Twitch account with two-factor sign-in; client type Confidential; redirect URL `http://localhost`), then copy its Client ID and a new secret. IGDB is free for non-commercial use.

### Updates

After each scan the server compares what a source sends with its previous scan: a new game, a new version of a game (an update, DLC, a patch, another release) and a game that disappeared become events. The bell in the top bar counts the unread news and leads to the Updates page; "Mark all as read" clears it. A source's first scan only sets what it has, so it does not flood the page.

Other programs (a desktop notifier, scripts) can follow the same events. Make a token for each with `docker compose exec hoard python -m hoard.admin create-client --label Desktop` (shown once), then:

- `GET /api/v1/events?since=<id>` with `Authorization: Bearer <token>` returns the events after that id, oldest first, at most 200 at a time: `{"events": [...], "last_id": 42, "more": false, "unread": 3}`. Each event has `id`, `type` (`new_item`, `new_release` or `missing`), `title`, `release` (its label), `role`, `tag`, `category`, `url`, `source`, `time` and `read`. Keep the last id you saw and ask for everything after it, so nothing is missed while the program was closed.
- `POST /api/v1/events/read` with `{"ids": [1, 2]}` or `{"up_to": 42}` marks events read for the page and every other client.

A client's token can only read events and mark them read; an agent's token cannot read them.

### Phone notifications (ntfy)

With `HOARD_NTFY_URL` and `HOARD_NTFY_TOPIC` in `.env`, each scan with news also sends one message to an [ntfy](https://ntfy.sh) topic, which the ntfy app on a phone shows: a private ntfy server bundled in `compose.yaml` (with logins), or the public ntfy.sh with a long random topic and, if you like, counts only (`HOARD_NTFY_MINIMAL=1`). Setup, the iPhone caveat and every setting: [deploy/ntfy/README.md](deploy/ntfy/README.md). Test with `docker compose exec hoard python -m hoard.admin test-notify`.

To start over, stop the containers and delete `data/hoard.sqlite3*` and `data/folder-agent.json`.

## Development

```
python -m venv .venv
.venv\Scripts\activate          # Windows; use `source .venv/bin/activate` elsewhere
pip install -r requirements-dev.txt
```

Checks (run all three before a change is done; CI runs the same):

```
python -m pytest -q
python -m ruff check .
python -m pyright
```

Secrets (API keys, tokens) go in an env file that is never committed.

## Licence

[MIT](LICENSE).
