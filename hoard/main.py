"""FastAPI app: the versioned agent API."""
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request

from modules import app_info

from . import db
from .auth import hash_token
from .schemas import SnapshotIn, SnapshotResult
from .snapshot import apply_snapshot


def create_app(db_path=None):
    db_path = db_path or os.environ.get("HOARD_DB", db.DEFAULT_DB_PATH)
    db.init_db(db_path)

    app = FastAPI(title=app_info.APP_NAME, version=app_info.__version__,
                  description=app_info.APP_TAGLINE)
    app.state.db_path = db_path

    @app.get("/api/v1/info")
    def get_info():
        return {"name": app_info.APP_NAME, "version": app_info.__version__,
                "api": app_info.API_VERSION}

    def get_conn(request: Request):
        conn = db.connect(request.app.state.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def source_from_token(source_id: int, authorization: str = Header(default=""),
                          conn=Depends(get_conn)):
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
                     conn=Depends(get_conn)):
        return apply_snapshot(conn, source_id, snap)

    @app.post("/api/v1/sources/{source_id}/heartbeat", status_code=204)
    def post_heartbeat(source_id: int = Depends(source_from_token), conn=Depends(get_conn)):
        with conn:
            conn.execute(
                "UPDATE sources SET last_heartbeat_at = ? WHERE id = ?",
                (db.utcnow_iso(), source_id),
            )

    return app


def app():
    """Factory entry point: uvicorn hoard.main:app --factory"""
    return create_app()
