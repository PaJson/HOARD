# Agent API, events API and data model

Code: `hoard/main.py`, `hoard/schemas.py`, `hoard/snapshot.py`, `hoard/trees.py`, `hoard/events.py`, `hoard/auth.py`, `hoard/db.py` (`SCHEMA`).

## Public contract

The agent API is a stable, versioned (`/api/v1/...`) contract that other people may build agents against. Keep the server generic even though games came first.

Intended, not all built yet:

- Category registry: an agent can declare a category with name, icon, poster shape and extra fields; no server code change. (Today `hoard/categories.py` lists them in code.)
- A free-form `fields` block on each item for category-only values (author, platform).
- Agents may supply their own description and cover; the server fetches metadata only when they did not.
- Enrichment and duplicate matching are plug-ins keyed by category; a category without them still works with plainer pages.
- Categories and sub-categories are plain text on the item, so a new one needs no schema change.

## Agents and tokens

Each agent has its own bearer token, stored hashed (table `agents`). A source belongs to one agent (`sources.agent_id`), and a token may replace only its own sources' items.

- Kind `folder`: the folder agent compose starts. `python -m hoard.admin ensure-agent --credentials /data/folder-agent.json` writes `{"agent_id", "token"}` when the file is missing or stale.
- Kind `single`: an agent with one source, made by `create-source` (a store agent later).

## Endpoints

- `GET /api/v1/agents/me/places`: the folders a folder agent scans, set on the Admin page: `{"agent_id", "places": [{"source_id", "library", "path", "layout", "category", "origin", "bundle", "every", "depth"}]}`. `every` is minutes between scans (0 = only on Rescan; the server keeps the schedule). `depth` is how deep to list (null: everything).
- `PUT /api/v1/sources/{id}/tree` (folder places): `{"generated_at", "depth", "tree"}`, plain or `Content-Encoding: gzip` (512 MiB unpacked limit). A listed folder is `{"name", "created", "folders", "files"}`; a folder at the depth `{"name", "created", "size", "count", "newest"}`; a file `{"name", "created", "size", "modified"}`. Times are UTC to the second. The server reads it with the place's layout, stores items as for a snapshot and keeps the tree. 422 when not listed as deep as the layout needs.
- `PUT /api/v1/sources/{id}/snapshot`: replace everything this source knows (what store agents use).
- `POST /api/v1/sources/{id}/heartbeat`: alive, no data change. Answers `{"rescan": true|false, "reason": "asked"|"due"|null}`. True once after the admin pressed Rescan (`asked`), or when a folder place's interval is up (`due`). The answer takes the scan; the source's next snapshot fulfils it. An agent that ignores the body still works.
- `GET /api/v1/info`.
- `GET /health`: no sign-in; 200 `{"status": "ok", "version"}` when the database can be read, else 503.

## Snapshot shape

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

- `delivery`: `files` (the server can read the path and streams files or a zip), `store` (owned on a store, shows a store link), `remote` (only the agent's PC can reach them; the server proxies the agent's URL; proxying and zipping it is not built).
- `role`: `main`, `dlc`, `update`, `extra`; an extra may carry a `tag`. An agent that knows sends them; otherwise it sends `folder` (the `@` folder name without `@`) and the label, and the server's rules decide.
- `origin`: where the files came from. For a release in an `@` folder of the game itself the server takes the folder's name.

Rules:

- A snapshot replaces only that source's items, matched by `key`, so metadata and manual corrections survive.
- An item missing from a snapshot is marked missing and removed after 30 days (or at once with Forget on the Admin page).
- Empty snapshots are rejected unless `"allow_empty": true`.
- Optional `notes` list (`path` relative to the source's root, `kind` `empty` or `loose-file`, optional `message`): things to tidy. The server keeps the last snapshot's notes per source for the Folder check.
- No snapshot means old data stays.

## Events API (for clients)

- `GET /api/v1/events?since=<id>&limit=`: oldest first, with `last_id`, `more`, `unread`. A client asks for everything after the last id it saw.
- `POST /api/v1/events/read` with `ids` or `up_to`: keeps the page's bell and clients in sync.
- Only client tokens (`python -m hoard.admin create-client --label X`, `list-clients`). Agent tokens cannot read events; client tokens cannot send snapshots.

## Data model

| Entity | Purpose |
| --- | --- |
| `agents` | One token holder |
| `sources` | One place or account; owns a badge. Folder places carry `root_path`, `layout`, `origin`, `bundle`, `scan_every` |
| `libraries` | Settings of a library name (title sources, order). A library is the name its sources share; no row means defaults |
| `items` | One thing a source reports; unique per source and key |
| `releases` | Something downloadable or a store entitlement: label, delivery, role, tag, origin, folder, `sent_origin`, decided by, rule, location (`server_path` may carry `only`: the file names of the folder this release owns), size, file count, dates |
| `works` | The real title, one per title group (`category` + `group_key`): catalog match, metadata, `confirmed`, `alone` |
| `external_ids` | Work to outside catalog id |
| `rules`, `tags`, `template_seen` | The folder rules |
| `layouts` | Named folder layouts |
| `trees`, `notes` | Last tree and notes per source |
| `rescans` | Requested or taken scans |
| `events`, `clients` | News and its readers |
| `downloads` | The admin's download log |
| `api_cache`, `settings` | Cached catalog answers; small settings |

No `overrides` or `images` table yet: a confirmed work is the stored correction, and covers are files named by the catalog's image id.
