"""Ask the server which places to scan, walk each and PUT its folder tree to the server (once, or every N minutes).

Each place is its own source on the server, which makes games, movies and shows of the tree. If its folder cannot be
read, nothing is sent for it and it keeps its old data; the other places go on.
"""
import argparse
import gzip
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import requests

from .scanner import Place, ScanError, count_tree, watched_tree

USAGE = """
python -m agents.folder_agent --server http://127.0.0.1:7777 [--dry-run [--json]]
python -m agents.folder_agent --credentials /data/folder-agent.json --every 360

The places (each library's folders, their layouts and origins) are set on the server's Admin page (/admin); the
agent asks for them before every round (with how deep to list each), so it needs only the server's address and its
token. The address: --server,
else HOARD_SERVER_URL. The token: from the credentials file the server writes when it starts in Docker
(--credentials, {"agent_id", "token"}), else HOARD_AGENT_TOKEN (environment or .env).
With --every N it keeps running and scans every N minutes; a failed round is logged and retried after at most 5
minutes. Meanwhile it sends a heartbeat every 30 seconds per place, and scans a place at once when the answer says
the Admin page asked for it (the Rescan buttons, a new or changed place). A share that stops answering fails the
round once nothing new was read for --stall-seconds (default 120); while that read stays stuck, later rounds of that
place fail at once.
The agent reports what it sees (folders and files with sizes and dates) and decides nothing: the place's layout
on the server makes games, movies and shows of it, the server's rules (Rules page, /admin/rules) say what each
release is, and its Folder check page (/admin/folders) lists the folders that do not follow them.
"""

# How long a scan may go without reading anything new before the share counts as hanging.
DEFAULT_STALL_SECONDS = 120


@dataclass(frozen=True)
class Agent:
    """Where to send, with which token, and how (--dry-run prints instead of sending)."""
    server: str
    token: str
    stall_seconds: float = DEFAULT_STALL_SECONDS
    dry_run: bool = False
    json: bool = False

    def headers(self) -> dict[str, str]:
        """Return the request headers with the agent's token."""
        return {"Authorization": f"Bearer {self.token}"}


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


def read_token(credentials: str | None) -> str:
    """Return the agent's token from the credentials file, else from HOARD_AGENT_TOKEN; raise RuntimeError if none."""
    if credentials:
        with open(credentials, encoding="utf-8") as f:
            token = json.load(f).get("token")
        if not isinstance(token, str) or not token:
            raise RuntimeError(f"No token in {credentials}; restart the server to write one")
        return token
    token = os.environ.get("HOARD_AGENT_TOKEN")
    if not token:
        raise RuntimeError("Set HOARD_AGENT_TOKEN (environment or .env) or pass --credentials.")
    return token


def fetch_places(agent: Agent) -> list[Place]:
    """Ask the server for this agent's places; raise requests.RequestException, ValueError or KeyError on failure."""
    r = requests.get(f"{agent.server}/api/v1/agents/me/places", headers=agent.headers(), timeout=30)
    r.raise_for_status()
    return [Place(int(p["source_id"]), str(p["library"]), str(p["path"]),
                  None if p.get("depth") is None else int(p["depth"]))
            for p in r.json()["places"]]


# What fetch_places can raise when the server is down, refuses the token or answers something else.
FETCH_ERRORS = (requests.RequestException, ValueError, KeyError, TypeError)


def print_summary(body: dict[str, Any]) -> None:
    """Print each folder at the top of the place with its file count and size, then the totals.

    What the folders are is the server's to decide, so this only shows what was found.
    """
    for node in body["tree"]["folders"] + body["tree"]["files"]:
        _folders, files, size = count_tree(node)
        print(f"{node['name']}{'/' if 'size' not in node or 'count' in node else ''}  "
              f"({files} files, {size / 1024**3:.2f} GiB)")
    folders, files, size = count_tree(body["tree"])
    print(f"\n{folders - 1} folders, {files} files, {size / 1024**3:.2f} GiB (listed {body['depth'] or 'all the way'} "
          "levels down)")


def run_once(agent: Agent) -> bool:
    """Ask for the places, then scan and send (or print, --dry-run) each in turn; return False if any failed."""
    try:
        libraries = fetch_places(agent)
    except FETCH_ERRORS as e:
        # The server may still be starting.
        print(f"Could not ask the server for the places: {e}", file=sys.stderr, flush=True)
        return False
    if not libraries:
        print("No places to scan yet: add one on the server's Admin page (/admin).", flush=True)
    ok = True
    for place in libraries:
        ok = run_place(agent, place) and ok
    return ok


def run_place(agent: Agent, place: Place) -> bool:
    """Walk one place, then print or send its tree (gzipped); False if the round failed.

    Nothing is sent when its folder cannot be read or stops answering, so its source keeps its old data.
    """
    tag = f"[{place.path}] "
    try:
        body = watched_tree(place, agent.stall_seconds)
    except ScanError as e:
        print(f"{tag}Scan failed, nothing sent: {e}", file=sys.stderr, flush=True)
        return False

    if agent.dry_run:
        if agent.json:
            print(json.dumps(body, indent=2))
        else:
            print(f"== {place.library}: {place.path}")
            print_summary(body)
        return True

    data = gzip.compress(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    headers = {**agent.headers(), "Content-Type": "application/json", "Content-Encoding": "gzip"}
    try:
        r = requests.put(f"{agent.server}/api/v1/sources/{place.source_id}/tree", data=data, headers=headers,
                         timeout=120)
    except requests.RequestException as e:
        print(f"{tag}Could not send the tree: {e}", file=sys.stderr, flush=True)
        return False
    print(f"{tag}HTTP {r.status_code}: {r.text}", flush=True)
    return r.ok


def main() -> None:
    """Run one round, or with --every keep scanning until stopped."""
    ap = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", help="the server's address (default: HOARD_SERVER_URL)")
    ap.add_argument("--credentials", help="JSON file with the agent's token, written by the server")
    ap.add_argument("--dry-run", action="store_true", help="scan and print, do not send")
    ap.add_argument("--json", action="store_true", help="with --dry-run: print the raw JSON")
    ap.add_argument("--every", type=float, metavar="MINUTES", help="repeat the scan until stopped")
    ap.add_argument("--stall-seconds", type=float, default=DEFAULT_STALL_SECONDS,
                    help="give up on a place that reads nothing new for this long (default 120)")
    args = ap.parse_args()

    load_dotenv()
    server = (args.server or os.environ.get("HOARD_SERVER_URL") or "").rstrip("/")
    if not server:
        sys.exit("Give the server's address: --server or HOARD_SERVER_URL.")
    try:
        token = read_token(args.credentials)
    except (OSError, ValueError, RuntimeError) as e:
        sys.exit(str(e))
    agent = Agent(server, token, args.stall_seconds, args.dry_run, args.json)
    if args.every is None:
        sys.exit(0 if run_once(agent) else 1)
    run_forever(agent, args.every)


# Between scans the agent asks the server this often whether the admin wants a place scanned now (the heartbeat).
POLL_SECONDS = 30


def run_forever(agent: Agent, every: float, sleep: Callable[[float], None] = time.sleep,
                clock: Callable[[], float] = time.monotonic) -> None:
    """Scan every `every` minutes until stopped; a failed round is tried again after at most 5 minutes.

    While it waits it sends a heartbeat every POLL_SECONDS and scans at once each place the Admin page asked for.
    """
    while True:
        ok = run_once(agent)
        # After a failed round try again sooner (but not in a tight loop) than the normal interval.
        due = clock() + 60 * (every if ok else min(every, 5))
        while (left := due - clock()) > 0:
            sleep(min(POLL_SECONDS, left))
            for place in asked_places(agent):
                print(f"[{place.path}] Rescan asked on the Admin page", flush=True)
                run_place(agent, place)


def asked_places(agent: Agent) -> list[Place]:
    """Ask for the places and send each one's heartbeat; return those whose answer asks for a scan now.

    Quiet on errors: the server may be restarting, and a line per place every half minute would flood the log.
    """
    if agent.dry_run:
        return []
    try:
        libraries = fetch_places(agent)
    except FETCH_ERRORS:
        return []
    wanted = []
    for place in libraries:
        try:
            r = requests.post(f"{agent.server}/api/v1/sources/{place.source_id}/heartbeat", headers=agent.headers(),
                              timeout=10)
            if r.ok and r.json().get("rescan") is True:
                wanted.append(place)
        except (requests.RequestException, ValueError, AttributeError):
            continue
    return wanted


if __name__ == "__main__":
    main()
