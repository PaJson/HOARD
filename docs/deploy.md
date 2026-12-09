# Running and deploying

The maintainer's server details (SSH, paths, ports, nginx block) are in `CLAUDE.local.md`, not committed. In the repo, commits and PRs call it "the test server".

## Local

`python -m uvicorn hoard.main:app --factory`; the agent token is `HOARD_AGENT_TOKEN` in `.env`. All settings are explained in `.env.example`.

## Docker and compose

- One image (`python:3.14-slim`, user 10001). Services `hoard` (runs `ensure-agent`, then uvicorn) and `folder-agent` (`--watch`; no health check, as the image's one asks a web server it does not run).
- `/srv` is bind-mounted whole, read-only, `rslave`. Do not mount each share: Docker cannot bind-mount an idle autofs share at boot (a reboot left both containers down, `no such device`). A boot with the Windows PC off is fine.
- Server-only files: `.env`, `data/` (database, covers, `folder-agent.json`).
- `deploy/nginx.example.conf`: no buffering, long timeouts for downloads; LAN, Tailscale and localhost only.
- `update.sh` runs `docker compose up -d --build`; `-f` adds `--force-recreate` (so a changed `.env` applies).

## Deploying a branch

- Copy with `git archive <branch>` over SSH into the HOARD folder, then `docker compose up -d --build`. `update.sh` needs a `sudo` password Claude does not have. The tar copy never deletes files removed from the code.
- By hand: `python tools/make_dist.py` writes `dist/HOARD-<version>-<commit>.zip` (never `.env` or `data/`); on the server `unzip -o <zip> && ./update.sh`.

## Schema changes (before v1.0)

Change `SCHEMA` in `hoard/db.py`; no migration code. On the test server, either:

- **In place** (preferred when simple): back up with SQLite's backup API (copying only the main file can miss the WAL) to `data/hoard.sqlite3.bak-<date>-<name>`, `docker compose stop`, run the `ALTER TABLE` in a one-off container, `docker compose up -d --build`. New tables need no step; the server makes them. Rehearse on a copy of the live database first.
- **Wipe:** `docker compose stop`, delete `data/hoard.sqlite3*`, `docker compose up -d --build`. The server makes the folder agent and token again; places must be added again on the Admin page, and catalog matching runs again.

To make a rescan silent (no events), set `sources.last_snapshot_at = NULL`.

## Admin commands

`python -m hoard.admin` : `ensure-agent`, `create-source`, `list-sources`, `delete-source`, `create-client`, `list-clients`, `test-notify`.
