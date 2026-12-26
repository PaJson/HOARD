"""FastAPI app: the versioned agent API and the web pages."""
import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from modules import app_info

from . import (
    admin_auth,
    admin_web,
    classify,
    db,
    download_log,
    enrich,
    events,
    files,
    layouts_web,
    media_lookup,
    notify,
    own_rules,
    places,
    review,
    rules_web,
    transfers,
    trees,
    web,
)
from .auth import hash_token
from .deps import get_conn
from .schemas import SnapshotIn, SnapshotResult
from .snapshot import apply_snapshot


def create_app(db_path: str | None = None, rules: classify.Rules | None = None) -> FastAPI:
    """Build the app: database, static files, web pages, file downloads and the agent API.

    Without `rules` they come from the database (the Rules page; a new database starts from the template).
    """
    db_path = db_path or os.environ.get("HOARD_DB", db.DEFAULT_DB_PATH)
    db.init_db(db_path)
    with closing(db.connect(db_path)) as conn:
        seeded = own_rules.seed(conn)
        if rules is None:
            rules = own_rules.read_rules(conn)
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

    # Every route needs a signed-in visitor (admin_auth.require_member); the interactive API docs are switched off,
    # as they would be a page anyone could open.
    app = FastAPI(title=app_info.APP_NAME, version=app_info.__version__, description=app_info.APP_TAGLINE,
                  lifespan=lifespan, dependencies=[Depends(admin_auth.require_member)],
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = db_path
    app.state.rules = rules
    app.state.transfers = transfers.Transfers(db_path)
    # Covers live next to the database (data/covers in the container's /data volume).
    app.state.covers = Path(db_path).resolve().parent / "covers"
    app.state.worker = app.state.media_worker = app.state.sender = app.state.notify_test = None
    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")
    @app.middleware("http")
    async def drop_folder_count(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Forget the top bar's Folder check count after any request that changes something."""
        response = await call_next(request)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            app.state.folder_problems = None
        return response

    app.include_router(web.router)
    app.include_router(files.router)
    app.include_router(review.router)
    app.include_router(events.router)
    app.include_router(admin_web.router)
    app.include_router(download_log.router)
    app.include_router(rules_web.router)
    app.include_router(layouts_web.router)

    @app.get("/api/v1/info")
    def get_info() -> dict[str, str]:
        """Return the app name, version and API version."""
        return {"name": app_info.APP_NAME, "version": app_info.__version__,
                "api": app_info.API_VERSION}

    # HEAD too: Homer's Ping card and some monitors ask with HEAD, and FastAPI only answers the methods listed.
    @app.api_route("/health", methods=["GET", "HEAD"], response_model=None)
    def get_health() -> dict[str, str] | JSONResponse:
        """Answer 200 when the server runs and its database can be read, else 503 (for uptime monitors).

        Nothing secret in it and no sign-in needed: Uptime Kuma, Homer or the container's health check ask it.
        """
        try:
            with closing(db.connect(db_path)) as conn:
                conn.execute("SELECT COUNT(*) FROM sources").fetchone()
        except sqlite3.Error:
            return JSONResponse({"status": "error", "detail": "database not readable"}, status_code=503)
        return {"status": "ok", "version": app_info.__version__}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        """Serve the icon at the address browsers, dashboards and monitors ask for without a link."""
        return FileResponse(static / "favicon.ico", media_type="image/x-icon",
                            headers={"Cache-Control": "public, max-age=86400"})

    def agent_from_token(authorization: str = Header(default=""),
                         conn: sqlite3.Connection = Depends(get_conn)) -> int:
        """Return the agent whose bearer token this is."""
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Missing bearer token")
        row = conn.execute("SELECT id FROM agents WHERE token_hash = ?", (hash_token(token),)).fetchone()
        if row is None:
            raise HTTPException(401, "Invalid token")
        return row["id"]

    def source_from_token(source_id: int, agent_id: int = Depends(agent_from_token),
                          conn: sqlite3.Connection = Depends(get_conn)) -> int:
        """The bearer token must be the agent's that the source named in the URL belongs to."""
        if conn.execute("SELECT 1 FROM sources WHERE id = ? AND agent_id = ?", (source_id, agent_id)).fetchone() is None:
            raise HTTPException(403, "Token does not belong to this source")
        return source_id

    @app.get("/api/v1/agents/me/places")
    def get_places(agent_id: int = Depends(agent_from_token),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, object]:
        """Return the folders the calling agent scans and how each is laid out (edited on the Admin page)."""
        return {"agent_id": agent_id, "places": places.for_agent(conn, agent_id)}

    @app.put("/api/v1/sources/{source_id}/snapshot", response_model=SnapshotResult)
    def put_snapshot(snap: SnapshotIn, source_id: int = Depends(source_from_token),
                     conn: sqlite3.Connection = Depends(get_conn)) -> SnapshotResult:
        """Replace the calling source's items with the posted snapshot, then wake the lookup and the sender."""
        result = apply_snapshot(conn, source_id, snap, rules=app.state.rules)
        for thread in (app.state.worker, app.state.media_worker, app.state.sender):
            if thread is not None:
                thread.poke()
        return result

    @app.put("/api/v1/sources/{source_id}/tree", response_model=SnapshotResult)
    async def put_tree(request: Request, source_id: int = Depends(source_from_token),
                       conn: sqlite3.Connection = Depends(get_conn)) -> SnapshotResult:
        """Take a folder place's tree (gzipped JSON or plain), make its items with the place's layout and store them.

        422 when the body is not a tree, the tree is not listed as deep as the layout needs (the agent asks the
        places again on its next round) or it holds nothing; the place then keeps its last items.
        """
        raw = await request.body()
        try:
            doc = trees.parse(raw, request.headers.get("content-encoding", "").lower() == "gzip")
            result = trees.apply_tree(conn, source_id, doc, app.state.rules)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        for thread in (app.state.worker, app.state.media_worker, app.state.sender):
            if thread is not None:
                thread.poke()
        return result

    @app.post("/api/v1/sources/{source_id}/heartbeat")
    def post_heartbeat(source_id: int = Depends(source_from_token),
                       conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, object]:
        """Record that the agent is alive; answer whether to scan this source now, and why ('asked' or 'due').

        Asked: the admin pressed Rescan (or a place was added or changed). Due: a folder place's interval is up.
        Answering yes takes the scan, so the next heartbeat says no; the source's next snapshot fulfils it (until then
        the Admin page says the place is being scanned).
        """
        with conn:
            conn.execute("UPDATE sources SET last_heartbeat_at = ? WHERE id = ?", (db.utcnow_iso(), source_id))
        reason = places.take_scan(conn, source_id)
        return {"rescan": reason is not None, "reason": reason}

    return app


def app() -> FastAPI:
    """Factory entry point: uvicorn hoard.main:app --factory"""
    return create_app()
