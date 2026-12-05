# HOARD configuration

One file per agent, all in this folder.

| File | What it is |
| --- | --- |
| `folder-agent.example.toml` | The documented example for the folder agent (in git). |
| `folder-agent.toml` | Your copy of it: the libraries, `[folders]` and `[words]`. Not in git, never overwritten by an update. |

Copy the example to `folder-agent.toml` and edit that. Docker mounts it read-only into the folder
agent's container and the server's, which makes each `[[library]]` block a source with its own token (see
"Libraries and sources" in the main README: renaming a library only renames its tab, a new path makes a new
source). Both read it only when they start, so after changing it run `./update.sh`, which recreates both
containers (the agent once the server is up). `./check-folders.sh` reads it fresh every time.

Elsewhere, on purpose:

- `.env` stays in the project folder: Docker Compose reads it from there (see `.env.example`).
- `data/` holds the database and the folder agent's tokens. It is runtime data, not configuration.
