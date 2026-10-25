# HOARD

**Home Owned-library Archive, Registry and Downloader.** Don't trust the stores to stay online.

A private web app that catalogs everything you own (games first; apps, music and ROMs later), whether it sits on your drives or only on a store account (GOG, Epic, Steam). It shows covers and descriptions, lists versions, offers downloads (single files or one streamed zip), groups duplicates across sources and notifies you about updates.

Runs on a home server behind a reverse proxy. It is meant for LAN or Tailscale use only and must never be exposed to the public internet.

## Status

Early planning. Nothing runs yet beyond `tools/gog_probe.py`, a read-only probe for GOG's installer links. See [CLAUDE.md](CLAUDE.md) for the design summary and build stages.

## Development

```
python -m venv .venv
.venv\Scripts\activate          # Windows; use `source .venv/bin/activate` elsewhere
pip install -r requirements-dev.txt
```

Checks (run all three before a change is done; CI runs the same):

```
python -m pytest -q
python -m ruff check .
python -m pyright
```

Secrets (API keys, tokens) go in an env file that is never committed.

## Licence

[MIT](LICENSE).
