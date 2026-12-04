"""The places a folder agent config scans: one per [[library]] block, shared by the agent and ensure-sources.

A library (what a tab shows) may be spread over several places, written as blocks with the same name; each place is
its own source on the server, with its own token and snapshot, found by its path.
"""
from typing import Any


def library_places(cfg: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (library name, path) of every [[library]] block, in config order."""
    return [(str(lib["name"]), str(lib["path"])) for lib in cfg.get("library", [])]
