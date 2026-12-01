# HOARD

**Home Owned-library Archive, Registry and Downloader.** Don't trust the stores to stay online.

A private web app that catalogs everything you own (games first; apps, music and ROMs later), whether it sits on your drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists versions, offers downloads (single files or one streamed zip), groups duplicates across sources and notifies you about updates.

Runs on a home server behind a reverse proxy. It is meant for LAN or Tailscale use only and must never be exposed to the public internet.

## Status

Version 0.1.0: a server and a folder agent that catalog games from folders, with a web UI, file downloads and streamed zips. Store accounts, covers and metadata come later. See [CLAUDE.md](CLAUDE.md) for the design summary and build stages.

## Check your folders

`python -m agents.folder_agent --config agents/folder_agent/config.toml --check` only reads folder names and prints what does not follow the folder rules: `@` names HOARD does not know (with a suggestion), update, DLC, crack or document folders sitting inside `@P2P` and the like, loose files, game folders without an `@` folder, empty folders. It sends nothing and never changes a file; the exit code is 1 when it finds problems. In Docker, `./check-folders.sh [report-file]` runs it and saves the report as `folder_report.txt` (the headline numbers also show on screen). Names the check does not know can be classified under `[folders]` in the config (see `agents/folder_agent/config.example.toml`). For the Scene layout the check also shows how many release names read as update, crack, extra and so on, and asks you to confirm the weak guesses; the scan itself uses the same words (`[words]` adds or switches off single words).

## Run with Docker

Needs Docker with compose. The shares are expected at `/srv/Storage1`, `/srv/Storage2` and `/srv/Storage3` (the whole `/srv` folder is mounted read-only, edit `compose.yaml` for another path).

```
cp .env.example .env                                   # optional settings, see the file
cp agents/folder_agent/config.example.toml agents/folder_agent/config.toml   # then edit the libraries
install -d -o 10001 -g 10001 data                      # database and the agent's token live here
docker compose up -d --build
```

The server listens on `127.0.0.1:7777`; put nginx in front (`deploy/nginx.example.conf`). On first start the server creates the folder agent's source and token in `data/folder-agent.json`; the agent then scans every 6 hours (`HOARD_SCAN_EVERY_MINUTES`). If the containers cannot read the shares, set `HOARD_UID` and `HOARD_GID` to their owner.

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
