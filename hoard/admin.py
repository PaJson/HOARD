"""Command line admin: create sources and clients and their tokens (a token is shown once)."""
import argparse
import json
import os
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path
from typing import Any

from modules.sources import library_places

from . import db, notify
from .auth import hash_token, new_token

USAGE = """
python -m hoard.admin create-source --kind folder --label Local --badge-text LOCAL
python -m hoard.admin list-sources
python -m hoard.admin create-client --label "Desktop"
python -m hoard.admin list-clients
python -m hoard.admin test-notify
python -m hoard.admin ensure-sources --config /config/folder-agent.toml --credentials /data/folder-agent.json
python -m hoard.admin delete-source --id 1

The token is printed once; only its hash is stored. ensure-sources is for container start-up: it makes every
[[library]] block of the folder agent's config a source of kind folder (named after the library, found by its
path), writing the tokens to the credentials file when one is missing or no longer matches the database.
delete-source removes a source with its items, releases and events (catalog matches and review choices stay).
"""


def create_source(conn: sqlite3.Connection, kind: str, label: str,
                  badge_text: str | None = None, badge_color: str | None = None,
                  root_path: str | None = None) -> tuple[int, str]:
    """Add a source and return (id, token); only the token's hash is stored."""
    token = new_token()
    with conn:
        cur = conn.execute(
            "INSERT INTO sources (kind, label, badge_text, badge_color, root_path, token_hash)"
            " VALUES (?,?,?,?,?,?)",
            (kind, label, badge_text, badge_color, root_path, hash_token(token)),
        )
    assert cur.lastrowid is not None  # an INSERT always sets it
    return cur.lastrowid, token


def create_client(conn: sqlite3.Connection, label: str) -> tuple[int, str]:
    """Add a client that may read events and mark them read; return (id, token), storing only the hash."""
    token = new_token()
    with conn:
        cur = conn.execute("INSERT INTO clients (label, token_hash, created_at) VALUES (?,?,?)",
                           (label, hash_token(token), db.utcnow_iso()))
    assert cur.lastrowid is not None  # an INSERT always sets it
    return cur.lastrowid, token


def write_credentials(path: Path, sources: dict[str, dict[str, Any]]) -> None:
    """Write the agent's tokens per source as JSON, readable only by the owner, replacing any old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    # Create the file private from the start, so the tokens are never briefly world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"sources": sources}, f)
    os.replace(tmp, path)


def _saved_sources(credentials: Path) -> dict[str, Any]:
    """Return the sources in a credentials file, or {} when it is missing or not in the expected shape."""
    try:
        saved = json.loads(credentials.read_text(encoding="utf-8"))["sources"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return saved if isinstance(saved, dict) else {}


def ensure_sources(conn: sqlite3.Connection, kind: str, places: list[tuple[str, str]],
                   credentials: Path) -> list[str]:
    """Make sure each (library name, path) has a source and the file a working token; return the paths fixed.

    A source is found by its kind and path (root_path): it keeps its id and items when its token was lost, and takes
    a new library name from the config. Places no longer in the config are left alone (delete-source removes one);
    their tokens leave the file.
    """
    saved = _saved_sources(credentials)
    tokens: dict[str, dict[str, Any]] = {}
    fixed = []
    for label, root in places:
        row = conn.execute("SELECT id, label FROM sources WHERE kind = ? AND root_path = ? ORDER BY id",
                           (kind, root)).fetchone()
        if row is not None and row["label"] != label:
            with conn:
                conn.execute("UPDATE sources SET label = ? WHERE id = ?", (label, row["id"]))
        entry = saved.get(root)
        if (row is not None and isinstance(entry, dict) and entry.get("source_id") == row["id"]
                and isinstance(entry.get("token"), str) and conn.execute(
                    "SELECT 1 FROM sources WHERE id = ? AND token_hash = ?",
                    (row["id"], hash_token(entry["token"]))).fetchone()):
            tokens[root] = entry
            continue
        if row is None:
            source_id, token = create_source(conn, kind, label, root_path=root)
        else:
            source_id, token = row["id"], new_token()
            with conn:
                conn.execute("UPDATE sources SET token_hash = ? WHERE id = ?", (hash_token(token), source_id))
        tokens[root] = {"source_id": source_id, "token": token}
        fixed.append(root)
    if fixed or set(saved) != set(tokens):
        write_credentials(credentials, tokens)
    return fixed


def delete_source(conn: sqlite3.Connection, source_id: int) -> int:
    """Delete a source with its items, releases and events; return how many items went with it.

    The works (catalog matches and review choices) belong to titles, not sources, so they stay.
    """
    with conn:
        items = conn.execute("SELECT COUNT(*) FROM items WHERE source_id = ?", (source_id,)).fetchone()[0]
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
    return items


def test_notify() -> int:
    """Send a test message with the settings from the environment; return the exit code."""
    found = notify.settings()
    if found is None:
        print("Notifications are off: set HOARD_NTFY_URL and HOARD_NTFY_TOPIC.")
        return 1
    ntfy, page = found.ntfy, found.page
    try:
        ntfy.send("HOARD: test", "Notifications from HOARD reach this topic.",
                  f"{page}/updates" if page else None)
    except notify.NotifyError as e:
        print(f"Not sent: {e}")
        return 1
    print(f"Sent to {ntfy.url} (topic not shown){', counts only' if found.minimal else ''}.")
    return 0


def main() -> None:
    """Parse the command line and run one of the commands in USAGE."""
    ap = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.environ.get("HOARD_DB", db.DEFAULT_DB_PATH))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-source")
    c.add_argument("--kind", required=True, help="folder, steam, gog, epic or agent")
    c.add_argument("--label", required=True)
    c.add_argument("--badge-text")
    c.add_argument("--badge-color")
    c.add_argument("--root-path")
    e = sub.add_parser("ensure-sources", help="the folder agent's sources, from its config")
    e.add_argument("--config", required=True, help="the folder agent's TOML config")
    e.add_argument("--credentials", required=True, help="JSON file the agent reads its tokens from")
    d = sub.add_parser("delete-source", help="a source with its items, releases and events")
    d.add_argument("--id", type=int, required=True)
    sub.add_parser("list-sources")
    cl = sub.add_parser("create-client", help="a token for a program that follows the events")
    cl.add_argument("--label", required=True)
    sub.add_parser("list-clients")
    sub.add_parser("test-notify", help="send a test message with the HOARD_NTFY_* settings")
    args = ap.parse_args()

    if args.cmd == "test-notify":
        raise SystemExit(test_notify())
    db.init_db(args.db)
    # closing() because sqlite3's own `with` only ends the transaction and leaves the file open
    with closing(db.connect(args.db)) as conn:
        if args.cmd == "create-source":
            sid, token = create_source(conn, args.kind, args.label, args.badge_text,
                                       args.badge_color, args.root_path)
            print(f"Source {sid} created. Token (shown once, store it safely):\n{token}")
        elif args.cmd == "ensure-sources":
            with open(args.config, "rb") as f:
                places = library_places(tomllib.load(f))
            fixed = ensure_sources(conn, "folder", places, Path(args.credentials))
            print(f"New tokens for: {', '.join(fixed)}." if fixed else f"Tokens are up to date ({len(places)} sources).")
        elif args.cmd == "delete-source":
            row = conn.execute("SELECT label FROM sources WHERE id = ?", (args.id,)).fetchone()
            if row is None:
                raise SystemExit(f"No source {args.id}.")
            print(f"Deleted source {args.id} ({row['label']}) and its {delete_source(conn, args.id)} items.")
        elif args.cmd == "create-client":
            cid, token = create_client(conn, args.label)
            print(f"Client {cid} created. Token (shown once, store it safely):\n{token}")
        elif args.cmd == "list-clients":
            for r in conn.execute("SELECT id, label, created_at FROM clients"):
                print(f"{r['id']}\t{r['label']}\tcreated: {r['created_at']}")
        else:
            for r in conn.execute("SELECT id, kind, label, root_path, last_snapshot_at FROM sources ORDER BY id"):
                print(f"{r['id']}\t{r['kind']}\t{r['label']}\t{r['root_path'] or '-'}\t"
                      f"last snapshot: {r['last_snapshot_at']}")


if __name__ == "__main__":
    main()
