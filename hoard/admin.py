"""Command line admin: create agents, sources and clients and their tokens (a token is shown once)."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import db, notify
from .auth import hash_token, new_token

USAGE = """
python -m hoard.admin create-source --kind gog --label GOG --badge-text GOG
python -m hoard.admin list-sources
python -m hoard.admin create-client --label "Desktop"
python -m hoard.admin list-clients
python -m hoard.admin test-notify
python -m hoard.admin ensure-agent --credentials /data/folder-agent.json
python -m hoard.admin delete-source --id 1

The token is printed once; only its hash is stored. create-source makes a source with an agent of its own (a store
agent sends to it with that token). ensure-agent is for container start-up: it makes the folder agent and writes
its token to the credentials file when the file is missing or no longer matches the database. The folder agent's
places (libraries) are edited on the Admin page. delete-source removes a source with its items, releases and events
(catalog matches and review choices stay).
"""

# The folder agent compose starts: found by its kind, so a lost credentials file only gives it a new token.
FOLDER_AGENT = ("folder", "Folder agent")


def create_agent(conn: sqlite3.Connection, kind: str, label: str) -> tuple[int, str]:
    """Add an agent and return (id, token); only the token's hash is stored."""
    token = new_token()
    with conn:
        cur = conn.execute("INSERT INTO agents (kind, label, token_hash, created_at) VALUES (?,?,?,?)",
                           (kind, label, hash_token(token), db.utcnow_iso()))
    assert cur.lastrowid is not None  # an INSERT always sets it
    return cur.lastrowid, token


def create_source(conn: sqlite3.Connection, kind: str, label: str,
                  badge_text: str | None = None, badge_color: str | None = None,
                  root_path: str | None = None) -> tuple[int, str]:
    """Add a source with an agent of its own and return (source id, the agent's token).

    The agent is of kind "single" (it sends this one source), so it is never taken for the folder agent.
    """
    agent_id, token = create_agent(conn, "single", label)
    with conn:
        cur = conn.execute(
            "INSERT INTO sources (agent_id, kind, label, badge_text, badge_color, root_path) VALUES (?,?,?,?,?,?)",
            (agent_id, kind, label, badge_text, badge_color, root_path),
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


def write_credentials(path: Path, credentials: dict[str, Any]) -> None:
    """Write an agent's id and token as JSON, readable only by the owner, replacing any old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    # Create the file private from the start, so the token is never briefly world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(credentials, f)
    os.replace(tmp, path)


def _saved(credentials: Path) -> dict[str, Any]:
    """Return the agent id and token in a credentials file, or {} when it is missing or not in the expected shape."""
    try:
        saved = json.loads(credentials.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def ensure_agent(conn: sqlite3.Connection, kind: str, label: str, credentials: Path) -> bool:
    """Make sure an agent of this kind exists and the file holds its working token; return True when it was written.

    The agent is found by its kind (the oldest one), so a lost or stale file gives it a new token and its places
    stay its own.
    """
    row = conn.execute("SELECT id FROM agents WHERE kind = ? ORDER BY id", (kind,)).fetchone()
    saved = _saved(credentials)
    token = saved.get("token")
    if (row is not None and saved.get("agent_id") == row["id"] and isinstance(token, str)
            and conn.execute("SELECT 1 FROM agents WHERE id = ? AND token_hash = ?",
                             (row["id"], hash_token(token))).fetchone()):
        return False
    if row is None:
        agent_id, token = create_agent(conn, kind, label)
    else:
        agent_id, token = row["id"], new_token()
        with conn:
            conn.execute("UPDATE agents SET token_hash = ? WHERE id = ?", (hash_token(token), agent_id))
    write_credentials(credentials, {"agent_id": agent_id, "token": token})
    return True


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
    e = sub.add_parser("ensure-agent", help="the folder agent and its token, at container start")
    e.add_argument("--credentials", required=True, help="JSON file the agent reads its token from")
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
        elif args.cmd == "ensure-agent":
            written = ensure_agent(conn, *FOLDER_AGENT, Path(args.credentials))
            print("The folder agent has a new token." if written else "The folder agent's token is up to date.")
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
            for r in conn.execute("SELECT id, agent_id, kind, label, root_path, layout, last_snapshot_at"
                                  " FROM sources ORDER BY id"):
                print(f"{r['id']}\t{r['kind']}\t{r['label']}\t{r['root_path'] or '-'}\t{r['layout'] or '-'}\t"
                      f"agent {r['agent_id']}\tlast snapshot: {r['last_snapshot_at']}")


if __name__ == "__main__":
    main()
