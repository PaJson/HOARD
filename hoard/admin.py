"""Command line admin: create sources and their tokens (the token is shown once)."""
import argparse
import os
import sqlite3
from contextlib import closing

from . import db
from .auth import hash_token, new_token

USAGE = """
python -m hoard.admin create-source --kind folder --label Local --badge-text LOCAL
python -m hoard.admin list-sources

The token is printed once; only its hash is stored.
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


def main() -> None:
    """Parse the command line and run create-source or list-sources."""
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
    sub.add_parser("list-sources")
    args = ap.parse_args()

    db.init_db(args.db)
    # closing() because sqlite3's own `with` only ends the transaction and leaves the file open
    with closing(db.connect(args.db)) as conn:
        if args.cmd == "create-source":
            sid, token = create_source(conn, args.kind, args.label, args.badge_text,
                                       args.badge_color, args.root_path)
            print(f"Source {sid} created. Token (shown once, store it safely):\n{token}")
        else:
            for r in conn.execute("SELECT id, kind, label, last_snapshot_at FROM sources"):
                print(f"{r['id']}\t{r['kind']}\t{r['label']}\t"
                      f"last snapshot: {r['last_snapshot_at']}")


if __name__ == "__main__":
    main()
