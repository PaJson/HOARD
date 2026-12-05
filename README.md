# HOARD

**Home Owned-library Archive, Registry and Downloader.** Don't trust the stores to stay online.

A private web app that catalogs everything you own (games first; apps, music and ROMs later), whether it sits on your drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists releases, offers downloads (single files or one streamed zip), groups duplicates across sources and notifies you about updates.

Runs on a home server behind a reverse proxy. It is meant for LAN or Tailscale use only and must never be exposed to the public internet.

## Status

Version 0.1.0: a server and a folder agent that catalog games from folders, with a web UI, file downloads and streamed zips, covers and descriptions from IGDB, update events and phone notifications. Store accounts come later. See [CLAUDE.md](CLAUDE.md) for the design summary and build stages.

## Check your folders

`python -m agents.folder_agent --config config/folder-agent.toml --check` only reads folder names and prints what does not follow the folder rules: `@` names HOARD does not know (with a suggestion), update, DLC, crack or document folders sitting inside `@P2P` and the like, loose files, game folders without an `@` folder, empty folders. It sends nothing and never changes a file; the exit code is 1 when it finds problems. In Docker, `./check-folders.sh [report-file]` runs it and saves the report as `folder_report.txt` (the headline numbers also show on screen). For the Scene layout the check also shows how many release names read as update, crack, extra and so on, and asks you to confirm the weak guesses. `--show-rules` (in Docker `./check-folders.sh --rules`) prints every `@` name and release word HOARD knows and what it means. The check and `--show-rules` know the built-in rules only: on the server, the admin's Rules page (`/admin/rules`) lists every rule with what it matched and takes your own rules (a pattern for an `@` name, a name in `@Xtra` or a release name, and what it becomes, tried before the built-in rules) and switches built-in ones off, each change previewed before it applies to every release at once; the Folder check page (`/admin/folders`) shows the check's findings from the last scans with your rules applied.

## Run with Docker

Needs Docker with compose. The shares are expected at `/srv/Storage1`, `/srv/Storage2` and `/srv/Storage3` (the whole `/srv` folder is mounted read-only, edit `compose.yaml` for another path).

```
cp .env.example .env                                   # optional settings, see the file
cp config/folder-agent.example.toml config/folder-agent.toml   # then edit the libraries (see config/README.md)
install -d -o 10001 -g 10001 data                      # database and the agent's token live here
docker compose up -d --build
```

The server listens on `127.0.0.1:7777`; put nginx in front (`deploy/nginx.example.conf`). On start the server makes a source for each `[[library]]` block of the folder agent's config and keeps their tokens in `data/folder-agent.json`; the agent then scans every 6 hours (`HOARD_SCAN_EVERY_MINUTES`). If the containers cannot read the shares, set `HOARD_UID` and `HOARD_GID` to their owner.

Set `HOARD_ADMIN_PASSWORD` in `.env` and sign in at `/login`: the Review and Admin pages, every change to the catalog and the folder paths need it. Browsing, downloads and the Updates page stay open to anyone who can reach HOARD. Without a password nobody is admin.

### Libraries and sources

A library is a name, and a tab on the category pages (Games, Games (GOG), Movies...). A source is one place a library is read from: a folder, disk or share now, a store account later. Each source has its own token and is scanned on its own, so a share that cannot be read keeps its last state without holding up the others. One library can have several sources: give two `[[library]]` blocks the same `name` and different paths. The Admin page lists each library with a row per source; the grey text there says what reads it (`folder`: the folder agent) and its source id.

A source is found by its path, and its items by their folder names, so renaming a library in the config only renames its tab: no news, nothing missing. A new path is a new source; its first scan only sets what it has, so it gives no news either. A block removed from the config keeps its items until you delete the source:

```
docker compose exec hoard python -m hoard.admin list-sources              # id, kind, library, path
docker compose exec hoard python -m hoard.admin delete-source --id 4      # its items, releases and events go
```

Catalog matches and review choices belong to titles, not sources, so they stay. A new source gets the highest id plus one, so after deleting every source the numbering starts at 1 again.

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
