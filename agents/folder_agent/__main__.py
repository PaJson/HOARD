"""Scan the configured libraries and PUT one snapshot per source to the server (once, or every N minutes).

If a library cannot be read, nothing is sent for its source, which keeps its old data; other sources go on.
"""
import argparse
import json
import os
import sys
import time
import tomllib
from collections.abc import Callable
from typing import Any

from .check import run_check
from .kinds import merge_kinds
from .releases import merge_words
from .scanner import Library, ScanError, watched_snapshot

USAGE = """
python -m agents.folder_agent --config config/folder-agent.toml [--dry-run]
python -m agents.folder_agent --config config/folder-agent.toml --check
python -m agents.folder_agent --config /config/folder-agent.toml --credentials /data/folder-agent.json --every 360

Each library reports to a source (its `source` setting, else its own name): its own tab, token and snapshot.
The tokens come from a credentials file (--credentials) holding {"sources": {name: {"source_id", "token"}}},
which the server writes on start for the sources in this config. Without --credentials every library goes to
one source: source_id from the config and HOARD_AGENT_TOKEN (environment or a .env file).
With --every N it keeps running and scans every N minutes; a failed round is logged and retried
after at most 5 minutes. A share that stops answering fails the round once nothing new was read for
stall_seconds (config, default 120); while that read stays stuck, later rounds fail at once.
HOARD_SERVER_URL overrides server_url from the config.
--check only reads folder names and prints what does not follow the folder rules (wrong @ names,
update or DLC folders inside @P2P, release names that read as something other than the game...); it needs no token and sends nothing. Exit code 1
means problems were found. In Docker: docker compose run --rm --no-deps folder-agent python -m
agents.folder_agent --config /config/folder-agent.toml --check
"""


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
    # The name is part of every item's key: a game folder on two disks would be one item twice.
    names = [lib.name for lib in libraries]
    if twice := sorted({n for n in names if names.count(n) > 1}):
        sys.exit(f"Library names must differ: {', '.join(twice)}. Give each its own name; libraries that should be"
                 " one tab share a `source`.")
    try:
        kinds = merge_kinds(cfg.get("folders", {}))
        words = merge_words(cfg.get("words", {}))
    except ValueError as e:
        sys.exit(str(e))
    for lib in libraries:
        lib.kinds = kinds
        lib.words = words
    return cfg, libraries


def print_summary(snapshot: dict[str, Any]) -> None:
    """Print each scanned game with its versions, roles, file counts and sizes."""
    for item in snapshot["items"]:
        print(f"{item['subcategory'] or '-':10} {item['title']}")
        for v in item["versions"]:
            gib = v["size_bytes"] / 1024**3
            print(f"    [{v['role']}] {v['label']}  ({v['file_count']} files, {gib:.2f} GiB)")
    print(f"\n{len(snapshot['items'])} items")


def read_credentials(path: str | None, cfg: dict[str, Any], source: str | None = None) -> tuple[int, str]:
    """Return (source_id, token) of a source from the credentials file, else from the config and environment."""
    if path:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)["sources"]
        if source not in saved:
            raise RuntimeError(f"No token for source {source!r} yet; restart the server to make one")
        return int(saved[source]["source_id"]), str(saved[source]["token"])
    token = os.environ.get("HOARD_AGENT_TOKEN")
    if not token:
        raise RuntimeError("Set HOARD_AGENT_TOKEN (environment or .env) or pass --credentials.")
    return int(cfg["source_id"]), token


# How long a scan may go without reading anything new before the share counts as hanging.
DEFAULT_STALL_SECONDS = 120


def by_source(libraries: list[Library]) -> dict[str, list[Library]]:
    """Group the libraries by the source they report to, in config order."""
    groups: dict[str, list[Library]] = {}
    for lib in libraries:
        groups.setdefault(lib.source, []).append(lib)
    return groups


def run_once(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace) -> bool:
    """Scan and send (or print, --dry-run) each source in turn; return False if any of them failed.

    Without --credentials there is one token, so every library goes to that one source in one snapshot.
    """
    if not args.credentials and not args.dry_run:
        return run_source(cfg, None, libraries, args)
    ok = True
    for source, libs in by_source(libraries).items():
        ok = run_source(cfg, source, libs, args) and ok
    return ok


def run_source(cfg: dict[str, Any], source: str | None, libraries: list[Library], args: argparse.Namespace) -> bool:
    """Scan one source's libraries, then print or send them; return False if the round failed for it.

    Nothing is sent when one of its libraries cannot be read or stops answering, so the source keeps its old data.
    """
    tag = f"[{source}] " if source else ""
    try:
        snapshot = watched_snapshot(libraries, float(cfg.get("stall_seconds", DEFAULT_STALL_SECONDS)), source or "")
    except ScanError as e:
        print(f"{tag}Scan failed, nothing sent: {e}", file=sys.stderr, flush=True)
        return False

    if args.dry_run:
        if tag and not args.json:
            print(f"== {source}")
        if args.json:
            print(json.dumps(snapshot, indent=2))
        else:
            print_summary(snapshot)
        return True

    import requests

    try:
        source_id, token = read_credentials(args.credentials, cfg, source)
        base = os.environ.get("HOARD_SERVER_URL") or cfg["server_url"]
        r = requests.put(f"{base.rstrip('/')}/api/v1/sources/{source_id}/snapshot", json=snapshot,
                         headers={"Authorization": f"Bearer {token}"}, timeout=60)
    except (OSError, RuntimeError, ValueError, KeyError, requests.RequestException) as e:
        # The server may still be starting, or the credentials file not written yet.
        print(f"{tag}Could not send the snapshot: {e}", file=sys.stderr, flush=True)
        return False
    print(f"{tag}HTTP {r.status_code}: {r.text}", flush=True)
    return r.ok


def main() -> None:
    """Run one scan, or with --every keep scanning until stopped."""
    ap = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true", help="scan and print, do not send")
    ap.add_argument("--json", action="store_true", help="with --dry-run: print the raw JSON")
    ap.add_argument("--check", action="store_true", help="check the folder names, print a report, send nothing")
    ap.add_argument("--credentials", help="JSON file with source_id and token")
    ap.add_argument("--every", type=float, metavar="MINUTES", help="repeat the scan until stopped")
    args = ap.parse_args()

    load_dotenv()
    cfg, libraries = load_config(args.config)
    if args.check:
        sys.exit(0 if run_check(libraries) else 1)
    if args.every is None:
        sys.exit(0 if run_once(cfg, libraries, args) else 1)
    run_forever(cfg, libraries, args)


def run_forever(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace,
                sleep: Callable[[float], None] = time.sleep) -> None:
    """Scan every args.every minutes until stopped; a failed round is tried again after at most 5 minutes."""
    while True:
        ok = run_once(cfg, libraries, args)
        # After a failed round try again sooner (but not in a tight loop) than the normal interval.
        sleep(60 * (args.every if ok else min(args.every, 5)))


if __name__ == "__main__":
    main()
