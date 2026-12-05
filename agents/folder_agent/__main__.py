"""Scan the configured libraries and PUT one snapshot per [[library]] block to the server (once, or every N minutes).

Each block is its own source on the server. If its folder cannot be read, nothing is sent for it and it keeps its
old data; the other blocks go on.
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
from .rules import format_rules
from .scanner import Library, ScanError, watched_snapshot

USAGE = """
python -m agents.folder_agent --config config/folder-agent.toml [--dry-run]
python -m agents.folder_agent --config config/folder-agent.toml --check
python -m agents.folder_agent --config config/folder-agent.toml --show-rules
python -m agents.folder_agent --config /config/folder-agent.toml --credentials /data/folder-agent.json --every 360

Blocks with the same name are one library (one tab), spread over several folders, disks or shares. Each block is
sent on its own with its own token, from a credentials file (--credentials) holding {"sources": {path:
{"source_id", "token"}}}, which the server writes on start for the blocks in this config. Without --credentials
all blocks go to one source in one snapshot: source_id from the config and HOARD_AGENT_TOKEN (environment or .env).
With --every N it keeps running and scans every N minutes; a failed round is logged and retried
after at most 5 minutes. Meanwhile it sends a heartbeat every 30 seconds, and scans a place at once when the
answer says the Admin page asked for it (the Rescan buttons). A share that stops answering fails the round once nothing new was read for
stall_seconds (config, default 120); while that read stays stuck, later rounds fail at once.
HOARD_SERVER_URL overrides server_url from the config.
--check only reads folder names and prints what does not follow the folder rules (wrong @ names,
update or DLC folders inside @P2P, release names that read as something other than the game...); it needs no token and sends nothing. Exit code 1
means problems were found. In Docker: docker compose run --rm --no-deps folder-agent python -m
agents.folder_agent --config /config/folder-agent.toml --check
--show-rules prints what each @ folder name and each word in a release name means: the built-in rules. Your own
rules and the built-in ones you switched off live on the server's Rules page (/admin/rules), which --check and
--show-rules do not see. They read no folders (--show-rules) and send nothing.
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
    # A block is found by its path (its source's token is filed under it), so a path may appear once.
    paths = [lib.path for lib in libraries]
    if twice := sorted({p for p in paths if paths.count(p) > 1}):
        sys.exit(f"A library path appears more than once: {', '.join(twice)}.")
    return cfg, libraries


def print_summary(snapshot: dict[str, Any]) -> None:
    """Print each scanned item with its releases (the @ folder, else the origin), file counts and sizes.

    Roles are the server's to decide, so a release shows where it sits, not what it is.
    """
    for item in snapshot["items"]:
        print(item["title"])
        for r in item["releases"]:
            gib = r["size_bytes"] / 1024**3
            where = f"@{r['folder']}" if r.get("folder") else r.get("origin") or "-"
            print(f"    [{where}] {r['label']}  ({r['file_count']} files, {gib:.2f} GiB)")
    print(f"\n{len(snapshot['items'])} items")


def read_credentials(path: str | None, cfg: dict[str, Any], place: str | None = None) -> tuple[int, str]:
    """Return (source_id, token) of a library block (by its path) from the credentials file, else from the config."""
    if path:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)["sources"]
        if place not in saved:
            raise RuntimeError(f"No token for {place} yet; restart the server to make one")
        return int(saved[place]["source_id"]), str(saved[place]["token"])
    token = os.environ.get("HOARD_AGENT_TOKEN")
    if not token:
        raise RuntimeError("Set HOARD_AGENT_TOKEN (environment or .env) or pass --credentials.")
    return int(cfg["source_id"]), token


# How long a scan may go without reading anything new before the share counts as hanging.
DEFAULT_STALL_SECONDS = 120


def run_once(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace) -> bool:
    """Scan and send (or print, --dry-run) each library block in turn; return False if any of them failed.

    Without --credentials there is one token, so every block goes to that one source in one snapshot.
    """
    if not args.credentials and not args.dry_run:
        names = [lib.name for lib in libraries]
        if len(set(names)) < len(names):
            # One snapshot would hold a game that is in two blocks of one library twice, under one key.
            print("Libraries spread over several folders need --credentials (one source each).", file=sys.stderr)
            return False
        return run_place(cfg, libraries, args, None)
    ok = True
    for lib in libraries:
        ok = run_place(cfg, [lib], args, lib.path) and ok
    return ok


def run_place(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace, place: str | None) -> bool:
    """Scan one library block (or, with place None, all of them), then print or send it; False if the round failed.

    Nothing is sent when its folder cannot be read or stops answering, so its source keeps its old data.
    """
    tag = f"[{place}] " if place else ""
    try:
        snapshot = watched_snapshot(libraries, float(cfg.get("stall_seconds", DEFAULT_STALL_SECONDS)), place or "")
    except ScanError as e:
        print(f"{tag}Scan failed, nothing sent: {e}", file=sys.stderr, flush=True)
        return False

    if args.dry_run:
        if tag and not args.json:
            print(f"== {libraries[0].name}: {place}")
        if args.json:
            print(json.dumps(snapshot, indent=2))
        else:
            print_summary(snapshot)
        return True

    import requests

    try:
        source_id, token = read_credentials(args.credentials, cfg, place)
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
    ap.add_argument("--show-rules", action="store_true",
                    help="print what @ names and release words mean (the built-in rules), send nothing")
    ap.add_argument("--credentials", help="JSON file with source_id and token")
    ap.add_argument("--every", type=float, metavar="MINUTES", help="repeat the scan until stopped")
    args = ap.parse_args()

    load_dotenv()
    cfg, libraries = load_config(args.config)
    if args.show_rules:
        print(format_rules())
        return
    if args.check:
        sys.exit(0 if run_check(libraries) else 1)
    if args.every is None:
        sys.exit(0 if run_once(cfg, libraries, args) else 1)
    run_forever(cfg, libraries, args)


# Between scans the agent asks the server this often whether the admin wants a place scanned now (the heartbeat).
POLL_SECONDS = 30


def run_forever(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace,
                sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
    """Scan every args.every minutes until stopped; a failed round is tried again after at most 5 minutes.

    While it waits it sends a heartbeat every POLL_SECONDS and scans at once each place the Admin page asked for.
    """
    while True:
        ok = run_once(cfg, libraries, args)
        # After a failed round try again sooner (but not in a tight loop) than the normal interval.
        due = clock() + 60 * (args.every if ok else min(args.every, 5))
        while (left := due - clock()) > 0:
            sleep(min(POLL_SECONDS, left))
            for place in asked_places(cfg, libraries, args):
                print(f"[{place or 'all'}] Rescan asked on the Admin page", flush=True)
                if place is None:
                    run_once(cfg, libraries, args)
                else:
                    run_place(cfg, [lib for lib in libraries if lib.path == place], args, place)


def asked_places(cfg: dict[str, Any], libraries: list[Library], args: argparse.Namespace) -> list[str | None]:
    """Send each source's heartbeat; return the places whose answer asks for a rescan (None: the one source).

    Quiet on errors: the server may be restarting, and a line per place every half minute would flood the log.
    """
    if args.dry_run:
        return []
    import requests

    base = (os.environ.get("HOARD_SERVER_URL") or cfg.get("server_url") or "").rstrip("/")
    wanted: list[str | None] = []
    for place in [lib.path for lib in libraries] if args.credentials else [None]:
        try:
            source_id, token = read_credentials(args.credentials, cfg, place)
            r = requests.post(f"{base}/api/v1/sources/{source_id}/heartbeat",
                              headers={"Authorization": f"Bearer {token}"}, timeout=10)
            if r.ok and r.json().get("rescan") is True:
                wanted.append(place)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError, requests.RequestException):
            continue
    return wanted

if __name__ == "__main__":
    main()
