# HOARD

HOARD (Web, API, Agents) stands for Home Owned-library Archive, Registry and Downloader. Tagline: don't trust the stores to stay online.

A private web app that catalogs everything I own (games, movies, TV shows; later apps, music, ROMs), whether it is on my drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists versions, offers downloads (files or one streamed zip), groups duplicates and notifies me about updates. The project is meant to be public.

## Docs: read the one you need

This file holds what applies to any task. Details live in `docs/`; read the matching file before working in that area.

| File | Read before working on |
| --- | --- |
| [docs/scanning.md](docs/scanning.md) | Places, libraries, folder agent, scan schedule, layouts, rules, Folder check |
| [docs/catalogs.md](docs/catalogs.md) | IGDB, TMDB, matching, grouping copies, titles, search, Review |
| [docs/web-ui.md](docs/web-ui.md) | Pages, sign-in, downloads and zips, download log |
| [docs/updates.md](docs/updates.md) | Events, Updates page, ntfy |
| [docs/agent-api.md](docs/agent-api.md) | The `/api/v1` contract, tokens, data model |
| [docs/deploy.md](docs/deploy.md) | Docker, deploying, schema changes on the server |
| [docs/plans.md](docs/plans.md) | Anything not built: store agents, staging, badge colours, open questions |

**Keeping docs current:** when behaviour changes, edit the matching doc in place so it describes how things work now. No dated history, branch names, deploy logs or "checked on" notes (git and the pull requests have that). Keep this file short: add here only what every task needs.

## Environment

- Runs on my homelab server, called "the test server" in this repo (its name, paths and ports are in `CLAUDE.local.md`, not committed): headless Debian 13, Docker, nginx reverse proxy, Homer, Tailscale.
- Reachable only from the LAN and Tailscale. Never expose it to the public internet.
- Storage is three Windows PC shares, systemd automounts (idle timeout 10 minutes) at `/srv/Storage1-3`, plus a local disk `/srv/Media` (movies, shows). Mounted read-only into the containers at the same paths.
- Do not add `RequiresMountsFor` for these mounts: if the Windows PC is off, it could stop Docker from starting.
- A scan must tolerate a slow or missing share. A failed scan leaves the existing catalog untouched.
- Secrets go in an env file with `chmod 600`, passed with `env_file`. Never in the compose file or the repo.

## Architecture

- One Python server (FastAPI, SQLite), server-rendered Jinja pages with a little htmx, no JavaScript build step.
- Agents are separate programs in any language that push to the server's API. They report facts; the server does all classification and enrichment.
- The folder agent ships in this repo and compose starts it; its token is created automatically. It only walks folders and sends a tree: layouts, libraries and rules live in the database and are managed on the Admin pages.
- Store agents (not built): GOG (own Python), Epic (around `legendary`), Steam (C# with SteamKit2).
- The agent API is a stable, versioned public contract; keep the server generic (any category).
- Non-goals: no launching or installing games, no music, ROM or video playback, no public access, no per-user accounts (one admin password plus user passwords), no desktop app at first, no price tracking.

Where the code is:

| Path | Holds |
| --- | --- |
| `hoard/main.py`, `schemas.py`, `snapshot.py`, `trees.py`, `db.py` | API, storing snapshots and trees, `SCHEMA` |
| `hoard/layouts.py`, `places.py`, `libraries.py`, `folder_pick.py` | Reading trees, places, library settings |
| `hoard/classify.py`, `own_rules.py`, `rule_set.py`, `rules_template.toml`, `folder_check.py` | Folder rules and the check |
| `hoard/igdb.py`, `matching.py`, `enrich.py`, `tmdb.py`, `media_lookup.py`, `grouping.py`, `review.py` | Catalog lookups, grouping, Review |
| `hoard/web.py`, `*_web.py`, `categories.py`, `templates/`, `static/` | Pages |
| `hoard/admin_auth.py`, `files.py`, `zipstream.py`, `download_log.py`, `transfers.py` | Sign-in, downloads |
| `hoard/events.py`, `notify.py` | Updates and ntfy |
| `hoard/admin.py` | Command line (`python -m hoard.admin`) |
| `agents/folder_agent/`, `modules/`, `tools/` | The scanner, code shared with it, tools |

## Names and roles

Use these words in code, pages and docs.

| Word | Meaning |
| --- | --- |
| Category | Games, Movies, TV Shows |
| Library | What a tab shows, a name (`Games (GOG)`); read from one or more sources |
| Source | One place a library is read from: a folder (a "place"), later a store account |
| Layout | How a place's folders are arranged |
| Item | One game folder (or store entry) in one source; internal |
| Game (title) | The real game (`works`), what a game page shows; built from items |
| Release | One downloadable thing (a Scene release folder, a GOG installer set, an update, a trainer) |
| Role | Game (`main`), DLC, Update or Extra; decides the section of the game page. At most these four |
| Tag | Extras only: what kind (patch, crack, trainer, doc...) |
| Origin | Where a release's files came from (GOG, Scene, P2P, GitHub...); drawn as badges |
| Delivery | `files`, `store`, `remote` |
| Catalog | IGDB, TMDB: outside catalogs, not sources |

- A patch is an Extra (tag `patch`): usually a quick fix, sometimes a crack. Notifications skip Extras by default.
- My game folders: `<game>/@GOG`, `@P2P`, `@Release`, `@GitHub`... (the game itself; the name is the origin), `@Update`, `@DLC`, `@Xtra/<Name>` (extra, tag from the name). A folder without `@` is a release; only `Games (Scene)` holds those on purpose. Editions live inside the plain game's folder. This is my setup, not the shipped default: no folder name of mine is fixed in the server's code.

## Current status

Version 0.18.0; the test server runs `main`. Stage 1 is done. From stage 2: IGDB and TMDB lookups, grouping of copies, Review. From stage 3: update events and ntfy. Not built: store agents, music, ROMs, manual overrides, staging.

Next, in my order:

1. My own folder cleanup, driven by the Folder check page.
2. I go through the Review list on the test server.
3. Store agents (they need my logins).
4. Stage 2 continued: matching copies by store ids, title plus year for two games sharing a name, "possible duplicate" confirmation, the origins table.

## Code rules

- **No legacy baggage, no migrations before v1.0:** no migration code, dead columns or compatibility shims. Change the schema or stored format in place (`hoard/db.py` `SCHEMA`) and say so when it needs a wipe or an `ALTER TABLE` (see [docs/deploy.md](docs/deploy.md)).
- **Comment style:** every module, class and function (nested helpers too) gets a `"""docstring"""`: one imperative summary line, then at most 3-4 lines of why/how/gotchas, 5 lines in total, at most 120 characters wide, no Args/Returns sections. Inside function bodies use `# comments`, never bare strings. Longer rationale goes in a `#` comment at the code. Command line tools put usage text in a `USAGE` constant (argparse epilog). Enforced by `tests/test_docstrings.py` on `hoard/`, `agents/`, `modules/`, `tools/`.
- **Type annotations:** every parameter and return value in those folders (Python 3.11 syntax). Enforced by ruff `ANN`; tests are exempt; explicit `Any` is fine for JSON-shaped data.
- **Line endings:** LF everywhere.
- **Close every SQLite connection** (`try/finally` or `contextlib.closing()`; sqlite3's `with` only ends the transaction). `pytest.ini` turns the `ResourceWarning` into a failure.
- **Verification (end of every change):** `python -m pytest -q`, `python -m ruff check .`, `python -m pyright` (0 errors; activate `.venv` first), and only then report done; say plainly if any is red or was not run. Add or update tests for new behaviour. Do not loosen `pyrightconfig.json`; fix the type, or use a one-line `# pyright: ignore[rule]` with a reason. Docs or comment-only changes need none of this.
- **Pinned around a bug:** `opentelemetry-api<1.46` in `requirements.txt` (FastAPI 0.165.1 breaks with 1.46); remove once FastAPI fixes it.
- **Version:** `modules/app_info.py` is the only source (`MAJOR.MINOR.PATCH`).
- **Commit messages and release notes:** Markdown: short imperative subject, body with bullet lists and `code` names.
- **CI:** `.github/workflows/ci.yml` runs tests (Ubuntu, Windows, macOS; Python 3.11 and 3.14), ruff and Pyright on every PR and push to `main`. 3.11 is the minimum. `main` is protected: PR and green checks required.

## Workflow

- **Branch:** Claude works on a branch, never on `main`, commits there and runs the Verification checks.
- **Deploy before the pull request:** I want to see a change on the test server before it is merged. Claude deploys the branch without asking (a standing yes until v1.0, covering the deploy, its backup and its database step or wipe; anything else on the server needs a yes), always before pushing or opening/updating the PR. See [docs/deploy.md](docs/deploy.md). Claude always says which branch the server is running. A dropped branch means redeploying `main`.
- **Pull request:** only when I approve what I saw, Claude pushes and opens it (`gh`, or `C:\Program Files\GitHub CLI\gh.exe`) and hands me the link. I wait for CI, squash-merge and delete the branch. After the merge nothing is redeployed unless the branch changed in review.
- **Release:** Claude also bumps `modules/app_info.py` and writes `HOARD_RELEASE_NOTES.md` (gitignored). After the merge Claude pulls `main`, runs `git tag -a vX.Y.Z -F HOARD_RELEASE_NOTES.md --cleanup=verbatim` and pushes the tag without asking again; `release.yml` makes the GitHub release. It fails on a lightweight tag, an empty message or a version mismatch. A new file the app needs at run time must be added to its "Build the zip" step. Claude then deletes the local branch.

## How to work with me

- I am comfortable with Python; my C# is rusty and I have not used Kotlin. Prefer Python and shell; C# only for the SteamKit2 part.
- Say plainly when something is read from code or docs but not run or verified.
- Check external tools' real options before claiming them.
- Keep each stage small and runnable; do not build later stages early.
- Never write secrets into files that are committed.
