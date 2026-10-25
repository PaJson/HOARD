#!/usr/bin/env python3
"""Send a snapshot JSON file to a running HOARD server, to try the API with fake data."""
import argparse
import json
import os
import sys

try:
    import requests
except ImportError:
    sys.exit("This script needs 'requests': pip install requests")

USAGE = """
python -m hoard.admin create-source --kind folder --label Local     # prints a token
python -m uvicorn hoard.main:app --factory
python tools/post_snapshot.py samples/snapshot.json --source 1 --token <token>

The token can also come from the HOARD_TOKEN environment variable.
Use --drop KEY (repeatable) to leave items out and see them marked missing.
"""


def main() -> None:
    """Read a snapshot file and PUT it to the server, optionally dropping items."""
    ap = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--source", type=int, required=True)
    ap.add_argument("--token", default=os.environ.get("HOARD_TOKEN"))
    ap.add_argument("--drop", action="append", default=[], metavar="KEY",
                    help="leave this item key out of the snapshot")
    ap.add_argument("--allow-empty", action="store_true")
    args = ap.parse_args()
    if not args.token:
        sys.exit("Give --token or set HOARD_TOKEN.")

    with open(args.file, encoding="utf-8") as f:
        body = json.load(f)
    body["items"] = [i for i in body["items"] if i["key"] not in args.drop]
    if args.allow_empty:
        body["allow_empty"] = True

    r = requests.put(f"{args.url}/api/v1/sources/{args.source}/snapshot", json=body,
                     headers={"Authorization": f"Bearer {args.token}"}, timeout=30)
    print(f"HTTP {r.status_code}")
    print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
