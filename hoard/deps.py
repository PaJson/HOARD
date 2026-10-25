"""FastAPI dependencies shared by the API and the web pages."""
import sqlite3
from collections.abc import Iterator

from fastapi import Request

from . import db


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """One SQLite connection per request, closed afterwards."""
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()
