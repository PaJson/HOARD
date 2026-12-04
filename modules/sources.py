"""Which source a folder agent library reports to; shared by the agent and the server's ensure-sources."""
from typing import Any


def source_label(name: str, source: str | None = None) -> str:
    """Return the source a library reports to: its `source` setting, else its own name."""
    return (source or "").strip() or name


def library_sources(cfg: dict[str, Any]) -> list[str]:
    """Return the sources the config's [[library]] blocks report to, each once, in config order."""
    return list(dict.fromkeys(source_label(str(lib["name"]), lib.get("source")) for lib in cfg.get("library", [])))
