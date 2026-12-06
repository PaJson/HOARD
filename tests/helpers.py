"""Scan a folder as HOARD does since step 6b: the folder agent walks it into a tree, the server's layout reads it."""
from agents.folder_agent.scanner import Place as AgentPlace
from agents.folder_agent.scanner import build_tree
from hoard import layouts
from hoard.places import Place


def Library(name, path, layout="at-folders", origin=None, bundle=None):
    """Describe a place as the Admin page stores it (the agent's old Library, with the same arguments)."""
    return Place(name, str(path), layout, origin or "", list(bundle or []))


LAYOUTS = {lay.name: lay for lay in layouts.TEMPLATE}


def tree_of(lib, source_id=0, layout=None):
    """Walk a place as the folder agent does, as deep as its layout needs (the template's, unless given)."""
    return build_tree(AgentPlace(source_id, lib.library, lib.path, (layout or LAYOUTS[lib.layout]).depth))


def scan_library(lib, notes=None, layout=None):
    """Return the items the server makes of the place's folder; its notes go to `notes` when given."""
    layout = layout or LAYOUTS[lib.layout]
    body = tree_of(lib, layout=layout)
    items, found = layouts.read_tree(lib, layout, body["tree"], body["depth"])
    if notes is not None:
        notes.extend(found)
    return items


def build_snapshot(lib):
    """Return the snapshot the server makes of the place's folder (what the old agent sent)."""
    body = tree_of(lib)
    items, notes = layouts.read_tree(lib, LAYOUTS[lib.layout], body["tree"], body["depth"])
    return {"generated_at": body["generated_at"], "items": items, "notes": notes}
