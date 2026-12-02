#!/usr/bin/env python3
"""Build a deploy zip of the committed code into dist/.

The zip holds the files the app needs at run time (the same list as the release workflow) with no top
folder, so it unpacks straight into the server's HOARD folder: unzip -o HOARD-x.zip, then ./update.sh.
Server-only files (.env, config/folder-agent.toml, data/) are never in it, so unpacking cannot overwrite them.
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from modules.app_info import __version__

# Keep in step with the "Build the zip" step of .github/workflows/release.yml.
FILES = [
    "hoard", "agents", "modules", "tools", "samples", "config",
    "requirements.txt", ".env.example", "README.md", "LICENSE",
    "Dockerfile", "compose.yaml", "update.sh", "check-folders.sh", ".dockerignore", "deploy",
]

USAGE = """
Use:
    python tools/make_dist.py                 # zips the committed state of the current branch
    python tools/make_dist.py --ref main      # zips another branch, tag or commit
On the server:
    cd /opt/docker/hoard && unzip -o HOARD-<version>-<commit>.zip && ./update.sh
Only committed files are zipped: commit first. unzip never deletes, so a file removed from the code
stays on the server until you delete it by hand.
"""


def git(*args: str) -> str:
    """Run git in the repository and return its output without the trailing newline."""
    done = subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def build(ref: str, out_dir: Path) -> Path:
    """Write the zip for a git ref into out_dir and return its path (name: version and short commit)."""
    commit = git("rev-parse", "--short", ref)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"HOARD-{__version__}-{commit}.zip"
    git("archive", "--format=zip", "-o", str(target), ref, "--", *FILES)
    return target


def main() -> int:
    """Parse the command line, build the zip and say where it is."""
    parser = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ref", default="HEAD", help="branch, tag or commit to zip (default: HEAD)")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="output folder (default: dist)")
    args = parser.parse_args()
    if args.ref == "HEAD" and git("status", "--porcelain", "--untracked-files=no"):
        print("Warning: uncommitted changes are not in the zip.", file=sys.stderr)
    print(build(args.ref, Path(args.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
