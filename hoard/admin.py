"""Command line admin: create sources and clients and their tokens (a token is shown once)."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import db, notify
from .auth import hash_token, new_token

USAGE = """
python -m hoard.admin create-source --kind folder --label Local --badge-text LOCAL
python -m hoard.admin list-sources
python -m hoard.admin create-client --label "Desktop"
python -m hoard.admin list-clients
python -m hoard.admin test-notify
python -m hoard.admin ensure-source --kind folder --label Local --credentials /data/folder-agent.json

The token is printed once; only its hash is stored. ensure-source is for container start-up:
it creates the source and writes {"source_id", "token"} to the credentials file only when
that file is missing or no longer matches the database (for example after a wipe).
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


def write_credentials(path: Path, source_id: int, token: str) -> None:
    """Write the agent's credentials as JSON, readable only by the owner, replacing any old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    # Create the file private from the start, so the token is never briefly world-readable.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"source_id": source_id, "token": token}, f)
    os.replace(tmp, path)


def ensure_source(conn: sqlite3.Connection, kind: str, label: str, credentials: Path,
                  badge_text: str | None = None, badge_color: str | None = None) -> bool:
    """Make sure a source exists and the credentials file holds a working token; True if it wrote one.

    A source with the same kind and label whose token was lost keeps its id and items; it only
    gets a new token. Without such a source a new one is created.
    """
    try:
        saved = json.loads(credentials.read_text(encoding="utf-8"))
        row = conn.execute("SELECT id FROM sources WHERE id = ? AND token_hash = ?",
                           (saved["source_id"], hash_token(saved["token"]))).fetchone()
    except (OSError, ValueError, KeyError, TypeError):
        row = None
    if row is not None:
        return False
    existing = conn.execute("SELECT id FROM sources WHERE kind = ? AND label = ? ORDER BY id",
                            (kind, label)).fetchone()
    if existing is None:
        source_id, token = create_source(conn, kind, label, badge_text, badge_color)
    else:
        source_id, token = existing["id"], new_token()
        with conn:
            conn.execute("UPDATE sources SET token_hash = ? WHERE id = ?",
                         (hash_token(token), source_id))
    write_credentials(credentials, source_id, token)
    return True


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
    e = sub.add_parser("ensure-source")
    e.add_argument("--kind", required=True)
    e.add_argument("--label", required=True)
    e.add_argument("--badge-text")
    e.add_argument("--badge-color")
    e.add_argument("--credentials", required=True, help="JSON file the agent reads its token from")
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
        elif args.cmd == "ensure-source":
            wrote = ensure_source(conn, args.kind, args.label, Path(args.credentials),
                                  args.badge_text, args.badge_color)
            print("Wrote new credentials." if wrote else "Credentials are up to date.")
        elif args.cmd == "create-client":
            cid, token = create_client(conn, args.label)
            print(f"Client {cid} created. Token (shown once, store it safely):\n{token}")
        elif args.cmd == "list-clients":
            for r in conn.execute("SELECT id, label, created_at FROM clients"):
                print(f"{r['id']}\t{r['label']}\tcreated: {r['created_at']}")
        else:
            for r in conn.execute("SELECT id, kind, label, last_snapshot_at FROM sources"):
                print(f"{r['id']}\t{r['kind']}\t{r['label']}\t"
                      f"last snapshot: {r['last_snapshot_at']}")


if __name__ == "__main__":
    main()
