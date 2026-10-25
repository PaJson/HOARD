"""Command line: python -m agents.folder_agent --config agents/folder_agent/config.toml

Scans the configured libraries and PUTs a snapshot to the server. With --dry-run it
only prints what it found. If any library cannot be read, nothing is sent.
The token comes from HOARD_AGENT_TOKEN (environment or a .env file).
"""
import argparse
import json
import os
import sys
import tomllib
from typing import Any

from .scanner import Library, ScanError, build_snapshot


def load_dotenv(path: str = ".env") -> None:
    """Read KEY=VALUE lines from a .env file into the environment, keeping set variables."""
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def load_config(path: str) -> tuple[dict[str, Any], list[Library]]:
    """Load the TOML config and build the Library list; exit if it has no libraries."""
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    libraries = [Library(**lib) for lib in cfg.get("library", [])]
    if not libraries:
        sys.exit("The config has no [[library]] sections.")
    return cfg, libraries


def print_summary(snapshot: dict[str, Any]) -> None:
    """Print each scanned game with its versions, roles, file counts and sizes."""
    for item in snapshot["items"]:
        print(f"{item['subcategory'] or '-':10} {item['title']}")
        for v in item["versions"]:
            gib = v["size_bytes"] / 1024**3
            print(f"    [{v['role']}] {v['label']}  ({v['file_count']} files, {gib:.2f} GiB)")
    print(f"\n{len(snapshot['items'])} items")


def main() -> None:
    """Scan the libraries, then print the result (--dry-run) or PUT the snapshot to the server.

    Nothing is sent when any library cannot be read.
    """
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true", help="scan and print, do not send")
    ap.add_argument("--json", action="store_true", help="with --dry-run: print the raw JSON")
    args = ap.parse_args()

    load_dotenv()
    cfg, libraries = load_config(args.config)
    try:
        snapshot = build_snapshot(libraries)
    except ScanError as e:
        sys.exit(f"Scan failed, nothing sent: {e}")

    if args.dry_run:
        if args.json:
            print(json.dumps(snapshot, indent=2))
        else:
            print_summary(snapshot)
        return

    import requests

    token = os.environ.get("HOARD_AGENT_TOKEN")
    if not token:
        sys.exit("Set HOARD_AGENT_TOKEN (environment or .env).")
    url = f"{cfg['server_url'].rstrip('/')}/api/v1/sources/{cfg['source_id']}/snapshot"
    r = requests.put(url, json=snapshot, headers={"Authorization": f"Bearer {token}"},
                     timeout=60)
    print(f"HTTP {r.status_code}: {r.text}")
    if not r.ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
