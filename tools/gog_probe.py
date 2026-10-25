#!/usr/bin/env python3
"""Read-only probe of GOG's installer download API.

Asks whether GET api.gog.com/products/{id}/downlink/installer/{file_id} still gives a usable
download link and checksum link. It never downloads more than the first 1 KiB of a file and
never prints tokens or signed links; the login stays in a private file on this machine.
"""
import argparse
import json
import os
import re
import stat
import sys
import time
import urllib.parse
from typing import Any

try:
    import requests
except ImportError:
    sys.exit("This script needs 'requests': pip install requests")

TOKEN_FILE = os.path.expanduser("~/.config/hoard-probe/gog_tokens.json")
REDIRECT = "https://embed.gog.com/on_login_success?origin=client"
UA = "hoard-probe/0.1"

USAGE = """
Setup (once):
    pip install requests
    copy .env.example to .env (repo root) and fill in GOG_CLIENT_ID and
    GOG_CLIENT_SECRET from gogdl/auth.py in your heroic-gogdl fork.
    Real environment variables take precedence over .env.

Use:
    python3 gog_probe.py login                     # prints a link; sign in; paste the result
    python3 gog_probe.py probe --slug knytt_classic
    python3 gog_probe.py probe --id 1234567890     # if you know the product id

Copy the output of "probe" back into the chat; it contains no secrets.
"""


def load_dotenv() -> None:
    """Read KEY=VALUE lines from .env (current folder, then repo root) into os.environ.

    Existing environment variables are not overwritten.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    for folder in (os.getcwd(), os.path.dirname(here)):
        path = os.path.join(folder, ".env")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                value = value.strip().strip("'\"")
                os.environ.setdefault(key.strip(), value)
        return


def client_creds() -> tuple[str, str]:
    """Return the GOG client id and secret from the environment or .env, or exit."""
    load_dotenv()
    cid = os.environ.get("GOG_CLIENT_ID")
    sec = os.environ.get("GOG_CLIENT_SECRET")
    if not cid or not sec:
        sys.exit("Set GOG_CLIENT_ID and GOG_CLIENT_SECRET in .env (see .env.example).")
    return cid, sec


def redact(url: str) -> str:
    """scheme://host/path only: drops the query string, which holds signatures.

    GOG's CDN also puts its signature in the path ("/token=...~token=.../"), so that
    segment is replaced too.
    """
    p = urllib.parse.urlsplit(url)
    path = re.sub(r"/token=[^/]*", "/token=<redacted>", p.path)
    return f"{p.scheme}://{p.netloc}{path}"


def save_tokens(data: dict[str, Any]) -> None:
    """Write the login tokens to the private token file (owner-only)."""
    os.makedirs(os.path.dirname(TOKEN_FILE), mode=0o700, exist_ok=True)
    data["loginTime"] = time.time()
    with open(TOKEN_FILE, "w") as f:
        json.dump(data, f)
    os.chmod(TOKEN_FILE, stat.S_IRUSR | stat.S_IWUSR)


def token_request(params: dict[str, str]) -> dict[str, Any]:
    """Ask GOG's token endpoint for tokens; exit with the HTTP status on failure."""
    r = requests.get("https://auth.gog.com/token", params=params,
                     headers={"User-Agent": UA}, timeout=20)
    if not r.ok:
        sys.exit(f"Token request failed: HTTP {r.status_code}")
    return r.json()


def cmd_login(_args: argparse.Namespace) -> None:
    """Walk through the browser login and save the tokens."""
    cid, _ = client_creds()
    url = ("https://auth.gog.com/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": REDIRECT,
        "response_type": "code", "layout": "client2"}))
    print("1. Open this link in a browser and sign in to GOG:\n")
    print(url)
    print("\n2. When you land on a page whose address contains 'code=', copy the")
    print("   whole address (or just the code) and paste it here.\n")
    pasted = input("Paste here: ").strip()
    m = re.search(r"[?&]code=([A-Za-z0-9_\-]+)", pasted)
    code = m.group(1) if m else pasted
    cid, sec = client_creds()
    data = token_request({"client_id": cid, "client_secret": sec,
                          "grant_type": "authorization_code",
                          "code": code, "redirect_uri": REDIRECT})
    save_tokens(data)
    print("Logged in. Tokens saved to", TOKEN_FILE, "(owner-only).")


def get_session() -> requests.Session:
    """Return a requests session with a valid bearer token, refreshing it when due."""
    if not os.path.exists(TOKEN_FILE):
        sys.exit("Not logged in. Run: python3 gog_probe.py login")
    with open(TOKEN_FILE) as f:
        tok = json.load(f)
    if time.time() >= tok["loginTime"] + tok.get("expires_in", 3600) - 60:
        cid, sec = client_creds()
        tok = token_request({"client_id": cid, "client_secret": sec,
                             "grant_type": "refresh_token",
                             "refresh_token": tok["refresh_token"]})
        save_tokens(tok)
    s = requests.Session()
    s.headers.update({"Authorization": "Bearer " + tok["access_token"],
                      "User-Agent": UA})
    return s


def step(n: int, title: str) -> None:
    """Print a numbered step heading."""
    print(f"\n[{n}] {title}")


def ok(msg: str) -> None:
    """Print a passing result line."""
    print("    OK   " + msg)


def fail(msg: str) -> None:
    """Print a failing result line."""
    print("    FAIL " + msg)


def resolve_slug(s: requests.Session, owned: list[int], slug: str) -> int | None:
    """Return the product id of an owned game's slug, or None."""
    for i in range(0, len(owned), 50):
        batch = owned[i:i + 50]
        r = s.get("https://api.gog.com/products",
                  params={"ids": ",".join(str(x) for x in batch)}, timeout=30)
        if not r.ok:
            fail(f"products?ids= returned HTTP {r.status_code}")
            return None
        for p in r.json():
            if p.get("slug") == slug:
                return p.get("id")
    return None


def cmd_probe(args: argparse.Namespace) -> None:
    """Run the read-only checks of the installer download API against one game."""
    s = get_session()

    step(1, "Owned games: GET embed.gog.com/user/data/games")
    r = s.get("https://embed.gog.com/user/data/games", timeout=30)
    if not r.ok:
        fail(f"HTTP {r.status_code}")
        return
    owned = r.json().get("owned", [])
    ok(f"HTTP 200, {len(owned)} owned product ids")

    pid = args.id
    if not pid:
        if not args.slug:
            sys.exit("Give --slug or --id")
        step(2, f"Resolve slug '{args.slug}' to a product id (api.gog.com/products?ids=...)")
        pid = resolve_slug(s, owned, args.slug)
        if not pid:
            fail("slug not found among owned games (or the response has no 'slug' field)")
            return
        ok(f"product id {pid}")

    step(3, f"Product info with downloads: GET api.gog.com/products/{pid}?expand=downloads")
    r = s.get(f"https://api.gog.com/products/{pid}", params={"expand": "downloads"}, timeout=30)
    if not r.ok:
        fail(f"HTTP {r.status_code}")
        return
    prod = r.json()
    inst = (prod.get("downloads") or {}).get("installers") or []
    ok(f"title={prod.get('title')!r}, {len(inst)} installer group(s)")
    file_id = None
    file_url = None
    for g in inst[:6]:
        files = g.get("files") or []
        print(f"         group id={g.get('id')} os={g.get('os')} lang={g.get('language')} "
              f"version={g.get('version')} total_size={g.get('total_size')} files={len(files)}")
        for f in files[:3]:
            print(f"           file id={f.get('id')} size={f.get('size')} "
                  f"downlink={redact(f.get('downlink', '')) or '-'}")
        if not file_id and files:
            file_id = files[0].get("id")
            file_url = files[0].get("downlink")
    if not file_id:
        fail("no installer file ids found in the response")
        return

    step(4, "Installer link: GET api.gog.com/products/{id}/downlink/installer/{file_id}")
    url = file_url or f"https://api.gog.com/products/{pid}/downlink/installer/{file_id}"
    print("    URL (redacted):", redact(url))
    r = s.get(url, timeout=30)
    if not r.ok:
        fail(f"HTTP {r.status_code}")
        return
    try:
        link = r.json()
    except ValueError:
        fail("response is not JSON")
        return
    ok(f"HTTP 200, keys={sorted(link.keys())}")
    dl = link.get("downlink")
    cs = link.get("checksum")
    if not dl:
        fail("no 'downlink' key")
        return
    print("    downlink host/path:", redact(dl))

    step(5, "Fetch the first 1 KiB of the installer (Range request, no full download)")
    r = requests.get(dl, headers={"Range": "bytes=0-1023", "User-Agent": UA},
                     stream=True, timeout=30)
    head = r.raw.read(1024, decode_content=False)
    print(f"    HTTP {r.status_code}, Content-Range={r.headers.get('Content-Range')}, "
          f"Accept-Ranges={r.headers.get('Accept-Ranges')}, "
          f"Content-Length={r.headers.get('Content-Length')}, "
          f"first bytes={head[:2]!r}")
    r.close()
    if r.status_code in (200, 206):
        ok("download link works" + (" and supports Range" if r.status_code == 206 else
                                     " (Range not honoured, got the whole stream)"))
    else:
        fail("download link did not work")

    step(6, "Checksum link")
    if not cs:
        fail("no 'checksum' key")
    else:
        print("    checksum host/path:", redact(cs))
        r = requests.get(cs, headers={"User-Agent": UA}, timeout=30)
        text = r.text[:400].replace("\n", " ")
        if r.ok:
            ok(f"HTTP 200, starts with: {text}")
        else:
            fail(f"HTTP {r.status_code}")

    step(7, f"Old-style links from gameDetails: GET embed.gog.com/account/gameDetails/{pid}.json")
    r = s.get(f"https://embed.gog.com/account/gameDetails/{pid}.json", timeout=30)
    if not r.ok:
        fail(f"HTTP {r.status_code}")
        return
    gd = r.json()
    manual = None
    for entry in gd.get("downloads", []):
        # each entry: [language, {"windows": [ {manualUrl,...} ], ...}]
        if isinstance(entry, list) and len(entry) == 2 and isinstance(entry[1], dict):
            for plat, items in entry[1].items():
                for it in items:
                    manual = manual or it.get("manualUrl")
                    print(f"         {entry[0]}/{plat}: name={it.get('name')!r} "
                          f"version={it.get('version')} size={it.get('size')} "
                          f"manualUrl={it.get('manualUrl')}")
    ok(f"{len(gd.get('downloads', []))} language group(s), dlcs={len(gd.get('dlcs', []))}")
    if manual:
        u = "https://www.gog.com" + manual if manual.startswith("/") else manual
        r = s.get(u, allow_redirects=False, timeout=30)
        loc = r.headers.get("Location", "")
        print(f"    GET {redact(u)} -> HTTP {r.status_code}, Location={redact(loc) if loc else '-'}")

    print("\nDone. Nothing was written except the token file.")


def main() -> None:
    """Parse the command line and run login or probe."""
    ap = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    p = sub.add_parser("probe")
    p.add_argument("--slug")
    p.add_argument("--id", type=int)
    args = ap.parse_args()
    {"login": cmd_login, "probe": cmd_probe}[args.cmd](args)


if __name__ == "__main__":
    main()
