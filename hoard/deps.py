"""FastAPI dependencies shared by the API and the web pages."""
from fastapi import Request

from . import db


def get_conn(request: Request):
    """One SQLite connection per request, closed afterwards."""
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()
