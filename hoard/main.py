"""FastAPI app: the versioned agent API and the web pages."""
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles

from modules import app_info

from . import (
    admin_web,
    classify,
    db,
    enrich,
    events,
    files,
    media_lookup,
    notify,
    own_rules,
    review,
    rules_web,
    web,
)
from .auth import hash_token
from .deps import get_conn
from .schemas import SnapshotIn, SnapshotResult
from .snapshot import apply_snapshot

# The folder agent's config: its [[library]] blocks give each library's layout (for the Folder check page).
DEFAULT_RULES_CONFIG = "config/folder-agent.toml"


def create_app(db_path: str | None = None, rules: classify.Rules | None = None) -> FastAPI:
    """Build the app: database, static files, web pages, file downloads and the agent API.

    Without `rules` they come from the database (the Rules page; a new database starts from the template), with
    the layouts from HOARD_RULES_CONFIG (default config/folder-agent.toml; none if it is missing).
    """
    db_path = db_path or os.environ.get("HOARD_DB", db.DEFAULT_DB_PATH)
    db.init_db(db_path)
    with closing(db.connect(db_path)) as conn:
        seeded = own_rules.seed(conn)
        if rules is None:
            layouts = classify.load_layouts(os.environ.get("HOARD_RULES_CONFIG", DEFAULT_RULES_CONFIG))
            rules = own_rules.read_rules(conn, layouts)
            if seeded:
                # Releases stored before the list existed (a database from before rules lived in it).
                own_rules.reclassify(conn, rules)
        events.TAG_NAMES.clear()
        events.TAG_NAMES.update(own_rules.tag_names(conn))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Run the catalog lookup and the notifications in the background (each only when it is set up)."""
        app.state.worker = enrich.start_worker(db_path, app.state.covers)
        app.state.media_worker = media_lookup.start_worker(db_path, app.state.covers)
        app.state.sender = notify.start_sender(db_path)
        yield
        for thread in (app.state.worker, app.state.media_worker, app.state.sender):
            if thread is not None:
                thread.stop()

    app = FastAPI(title=app_info.APP_NAME, version=app_info.__version__,
                  description=app_info.APP_TAGLINE, lifespan=lifespan)
    app.state.db_path = db_path
    app.state.rules = rules
    # Covers live next to the database (data/covers in the container's /data volume).
    app.state.covers = Path(db_path).resolve().parent / "covers"
    app.state.worker = app.state.media_worker = app.state.sender = app.state.notify_test = None
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(web.router)
    app.include_router(files.router)
    app.include_router(review.router)
    app.include_router(events.router)
    app.include_router(admin_web.router)
    app.include_router(rules_web.router)

    @app.get("/api/v1/info")
    def get_info() -> dict[str, str]:
        """Return the app name, version and API version."""
        return {"name": app_info.APP_NAME, "version": app_info.__version__,
                "api": app_info.API_VERSION}

    def source_from_token(source_id: int, authorization: str = Header(default=""),
                          conn: sqlite3.Connection = Depends(get_conn)) -> int:
        """The bearer token must belong to the source named in the URL."""
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Missing bearer token")
        row = conn.execute(
            "SELECT id FROM sources WHERE token_hash = ?", (hash_token(token),)
        ).fetchone()
        if row is None:
            raise HTTPException(401, "Invalid token")
        if row["id"] != source_id:
            raise HTTPException(403, "Token does not belong to this source")
        return row["id"]

    @app.put("/api/v1/sources/{source_id}/snapshot", response_model=SnapshotResult)
    def put_snapshot(snap: SnapshotIn, source_id: int = Depends(source_from_token),
                     conn: sqlite3.Connection = Depends(get_conn)) -> SnapshotResult:
        """Replace the calling source's items with the posted snapshot, then wake the lookup and the sender."""
        result = apply_snapshot(conn, source_id, snap, rules=app.state.rules)
        for thread in (app.state.worker, app.state.media_worker, app.state.sender):
            if thread is not None:
                thread.poke()
        return result

    @app.post("/api/v1/sources/{source_id}/heartbeat")
    def post_heartbeat(source_id: int = Depends(source_from_token),
                       conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, bool]:
        """Record that the agent is alive; answer whether the admin asked for a rescan of this source.

        Answering yes takes the request, so the next heartbeat says no unless the admin asks again.
        """
        with conn:
            conn.execute(
                "UPDATE sources SET last_heartbeat_at = ? WHERE id = ?",
                (db.utcnow_iso(), source_id),
            )
            taken = conn.execute("DELETE FROM rescans WHERE source_id = ?", (source_id,)).rowcount > 0
        return {"rescan": taken}

    return app


def app() -> FastAPI:
    """Factory entry point: uvicorn hoard.main:app --factory"""
    return create_app()
