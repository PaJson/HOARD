# HOARD

**Home Owned-library Archive, Registry and Downloader.** Don't trust the stores to stay online.

A private web app that catalogs everything you own (games first; apps, music and ROMs later), whether it sits on your drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists versions, offers downloads (single files or one streamed zip), groups duplicates across sources and notifies you about updates.

Runs on a home server behind a reverse proxy. It is meant for LAN or Tailscale use only and must never be exposed to the public internet.

## Status

Version 0.1.0: a server and a folder agent that catalog games from folders, with a web UI, file downloads and streamed zips. Store accounts, covers and metadata come later. See [CLAUDE.md](CLAUDE.md) for the design summary and build stages.

## Check your folders

`python -m agents.folder_agent --config config/folder-agent.toml --check` only reads folder names and prints what does not follow the folder rules: `@` names HOARD does not know (with a suggestion), update, DLC, crack or document folders sitting inside `@P2P` and the like, loose files, game folders without an `@` folder, empty folders. It sends nothing and never changes a file; the exit code is 1 when it finds problems. In Docker, `./check-folders.sh [report-file]` runs it and saves the report as `folder_report.txt` (the headline numbers also show on screen). Names the check does not know can be classified under `[folders]` in the config (see `config/folder-agent.example.toml`). For the Scene layout the check also shows how many release names read as update, crack, extra and so on, and asks you to confirm the weak guesses; the scan itself uses the same words (`[words]` adds or switches off single words).

## Run with Docker

Needs Docker with compose. The shares are expected at `/srv/Storage1`, `/srv/Storage2` and `/srv/Storage3` (the whole `/srv` folder is mounted read-only, edit `compose.yaml` for another path).

```
cp .env.example .env                                   # optional settings, see the file
cp config/folder-agent.example.toml config/folder-agent.toml   # then edit the libraries (see config/README.md)
install -d -o 10001 -g 10001 data                      # database and the agent's token live here
docker compose up -d --build
```

The server listens on `127.0.0.1:7777`; put nginx in front (`deploy/nginx.example.conf`). On first start the server creates the folder agent's source and token in `data/folder-agent.json`; the agent then scans every 6 hours (`HOARD_SCAN_EVERY_MINUTES`). If the containers cannot read the shares, set `HOARD_UID` and `HOARD_GID` to their owner.

### Covers and descriptions (IGDB)

With `IGDB_CLIENT_ID` and `IGDB_CLIENT_SECRET` in `.env` the server looks every game up on [IGDB](https://www.igdb.com) in the background (at most about 3 requests a second) and shows its cover, description, genres and release year. Covers are saved in `data/covers`, answers in the database, so the pages never wait for IGDB. Only a sure match is accepted on its own: the same name once case and punctuation are ignored, or the same name without edition words like Remastered. Everything else, and every folder name with a note in brackets such as `(3D Remake)`, waits on the Review page, where one click picks the right game, a new search tries another name, or "Not on IGDB" stops asking. Your choices survive rescans. To get the two values, register an app at <https://dev.twitch.tv/console> (a Twitch account with two-factor sign-in; client type Confidential; redirect URL `http://localhost`), then copy its Client ID and a new secret. IGDB is free for non-commercial use.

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
