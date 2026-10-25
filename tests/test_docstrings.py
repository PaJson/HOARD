"""Enforce the comment style from CLAUDE.md on the code (tests are not covered by the rule)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE_DIRS = ["hoard", "agents", "modules", "tools"]
MAX_LINES = 5
MAX_WIDTH = 120


def code_files():
    """Return every Python file of the application, not the tests or the virtual environment."""
    return [p for d in CODE_DIRS for p in sorted((ROOT / d).rglob("*.py"))]


def documented_nodes(tree):
    """Yield the module, every class and every function (nested ones too) of a parsed file."""
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node


def test_every_module_class_and_function_has_a_docstring():
    """List what lacks a docstring so one failure shows everything to fix."""
    missing = []
    for path in code_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in documented_nodes(tree):
            if ast.get_docstring(node) is None:
                name = getattr(node, "name", "module")
                missing.append(f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 1)} {name}")
    assert not missing, "missing docstring:\n" + "\n".join(missing)


def test_docstrings_are_short():
    """A docstring is at most 5 lines of at most 120 characters (rationale goes in # comments)."""
    too_long = []
    for path in code_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in documented_nodes(tree):
            doc = ast.get_docstring(node)
            if doc and (len(doc.split("\n")) > MAX_LINES
                        or any(len(line) > MAX_WIDTH for line in doc.split("\n"))):
                name = getattr(node, "name", "module")
                too_long.append(f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 1)} {name}")
    assert not too_long, "docstring too long:\n" + "\n".join(too_long)
