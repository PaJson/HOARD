"""The Layouts page (admin only): name, write and edit the ways a library's folders are laid out (step 6b part 2).

A game layout is a list of path patterns (hoard/layouts.py), each Expected, Misplaced or Ignore. Changes are
previewed on the places' kept trees and applied at once, as a baseline (no rescan, no news). Movies and shows
are built in: only name, note, video types and ids in names change.
"""
import asyncio
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import layouts, places, trees
from .admin_auth import ADMIN
from .categories import CATEGORIES
from .deps import get_conn
from .web import templates

router = APIRouter()

DONE = {
    "saved": "Saved, and applied to the places that use it.",
    "added": "Added. Pick it for a place on the Admin page.",
    "deleted": "Deleted.",
    "rescan": "Saved. A place's last scan did not list folders deep enough for it, so the agent scans it again.",
}


def _users(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Return the places that use each layout: source id, library and folder."""
    found: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT id, label, root_path, layout FROM sources WHERE kind = 'folder'"
                          " ORDER BY label COLLATE NOCASE, id"):
        found.setdefault(r["layout"] or "", []).append({"id": r["id"], "library": r["label"],
                                                         "path": r["root_path"] or ""})
    return found


def _form_of(layout: layouts.Layout | None, copy: bool = False) -> dict[str, str]:
    """Return the form's fields for a layout being edited (or copied into a new one), or for a new empty one."""
    if layout is None:
        return {"pattern_0": "{game}/@{group}/{release}", "mode_0": "expected", "rest": "misplaced"}
    fields = {"name": f"{layout.name} (copy)" if copy else layout.name, "about": layout.about,
              "videos": " ".join(layout.videos), "rest": layout.rest,
              "ids": "on" if layout.ids else "", "loose": "on" if layout.loose else "", "kind": layout.kind}
    if not copy:
        fields["old"] = layout.name
    for n, (text, mode, advice) in enumerate(layout.patterns):
        fields[f"pattern_{n}"] = text
        fields[f"mode_{n}"] = mode
        fields[f"advice_{n}"] = advice
    return fields


def _rows(fields: dict[str, str]) -> int:
    """Return how many pattern rows the form shows: the filled ones and two empty ones, at most MAX_PATTERNS."""
    filled = [n for n in range(layouts.MAX_PATTERNS) if fields.get(f"pattern_{n}", "").strip()]
    return min(layouts.MAX_PATTERNS, (max(filled) + 1 if filled else 0) + 2)


def render(request: Request, conn: sqlite3.Connection, fields: dict[str, str] | None = None,
           errors: list[str] | None = None, previews: list[dict[str, Any]] | None = None, done: str = "",
           delete: str = "") -> HTMLResponse:
    """Render the Layouts page, with the form filled in (an edit, a copy, a refused change or a preview)."""
    known = layouts.load(conn)
    fields = fields if fields is not None else _form_of(None)
    old = known.get(fields.get("old", ""))
    return templates.TemplateResponse(request, "layouts.html", {
        "layouts": known, "kind": old.kind if old else fields.get("kind", "games"), "users": _users(conn), "form": fields, "old": old, "errors": errors or [],
        "previews": previews, "done": DONE.get(done, ""), "rows": range(_rows(fields)),
        "takes": layouts.TAKES, "modes": layouts.MODES, "rest_modes": layouts.REST_MODES, "delete": delete if delete in known else "",
        "catalog_ids": layouts.CATALOG_IDS, "category_names": {key: c.name for key, c in CATEGORIES.items()}})


@router.get("/admin/layouts", response_class=HTMLResponse, include_in_schema=False, dependencies=ADMIN)
def layouts_page(request: Request, edit: str = "", copy: str = "", delete: str = "", done: str = "",
                 conn: sqlite3.Connection = Depends(get_conn)) -> HTMLResponse:
    """Render the Layouts page; `edit` or `copy` fills the form from a layout, `delete` asks to confirm."""
    name = edit or copy
    layout = layouts.get(conn, name) if name else None
    return render(request, conn, _form_of(layout, copy=bool(copy)) if layout else None, done=done, delete=delete)


async def _read(request: Request, conn: sqlite3.Connection) -> tuple[dict[str, str], layouts.Layout, list[str],
                                                                     layouts.Layout | None]:
    """Read the posted form: its fields, the layout it describes, what is wrong with it, and the layout it edits."""
    from .review import form

    fields = await form(request)
    known = layouts.load(conn)
    old = known.get(fields["old"]) if fields.get("old") else None
    if fields.get("old") and old is None:
        return fields, layouts.TEMPLATE[0], [f"There is no layout called {fields['old']} any more."], None
    layout, errors = layouts.from_form(fields, known, old)
    return fields, layout, errors, old


@router.post("/admin/layouts/preview", include_in_schema=False, dependencies=ADMIN)
async def preview_layout(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Show what the edited layout would make of the last scan of every place that uses it; saves nothing."""
    fields, layout, errors, old = await _read(request, conn)
    if errors:
        return render(request, conn, fields, errors)
    rules = request.app.state.rules
    found = []
    for user in (_users(conn).get(old.name, []) if old else []):
        place = places.read(conn, user["id"])
        assert place is not None  # listed as a folder place just now
        result = await asyncio.to_thread(trees.preview, conn, user["id"], place, rules, layout)
        found.append({**user, "preview": result})
    return render(request, conn, fields, previews=found)


@router.post("/admin/layouts/apply", include_in_schema=False, dependencies=ADMIN)
async def apply_layout(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Store a new or changed layout and apply it at once to the last scan of every place that uses it.

    A place whose last scan is not listed deep enough for the new patterns is asked to scan again, as a baseline.
    """
    fields, layout, errors, old = await _read(request, conn)
    if errors:
        return render(request, conn, fields, errors)
    layouts.save(conn, old.name if old else None, layout)
    done = "added" if old is None else "saved"
    if old is not None and (old.patterns, old.videos, old.rest, old.ids, old.loose) != (
            layout.patterns, layout.videos, layout.rest, layout.ids, layout.loose):
        rules = request.app.state.rules
        for sid in layouts.users(conn, layout.name):
            if not await asyncio.to_thread(trees.reread, conn, sid, rules):
                places.ask_baseline(conn, sid)
                done = "rescan"
    return RedirectResponse(f"/admin/layouts?done={done}", status_code=303)


@router.post("/admin/layouts/delete", include_in_schema=False, dependencies=ADMIN)
async def delete_layout(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """Delete a layout that no place uses."""
    from .review import form

    name = (await form(request)).get("name", "")
    try:
        layouts.delete(conn, name)
    except ValueError as e:
        return render(request, conn, errors=[str(e)])
    return RedirectResponse("/admin/layouts?done=deleted", status_code=303)
