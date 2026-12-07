import pytest

from hoard import admin_auth

REAL_ROLE = admin_auth.role


@pytest.fixture(autouse=True)
def signed_in_as_admin(monkeypatch):
    """Most tests use the Review and Admin pages; tests of what a visitor sees use the `visitor` fixture."""
    monkeypatch.setattr(admin_auth, "role", lambda request: admin_auth.ADMIN_ROLE)


@pytest.fixture
def visitor(monkeypatch, signed_in_as_admin):
    """The real check: admin only with a valid cookie for HOARD_ADMIN_PASSWORD (unset here unless a test sets it)."""
    monkeypatch.setattr(admin_auth, "role", REAL_ROLE)
    monkeypatch.delenv("HOARD_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("HOARD_USER_PASSWORDS", raising=False)


@pytest.fixture
def decide():
    """Return a function that runs the server's rules over a scanned item: {label: (role, tag, origin)}.

    The folder agent only reports what it sees; this is what the server makes of it.
    """
    from hoard.classify import Rules, classify
    from hoard.rule_set import template_rules
    from hoard.schemas import ReleaseIn

    def run(item, rules=None):
        rules = rules or Rules(template_rules())
        return {r["label"]: classify(ReleaseIn(**r), item["title"], rules)[:3] for r in item["releases"]}

    return run


@pytest.fixture
def folder_check(tmp_path):
    """Return a function that scans libraries, sends them to a new server and returns its Folder check findings.

    {rule: {path: Finding}}, over every place; each place's layout is stored with its source, as the Admin page does.
    """
    from fastapi.testclient import TestClient
    from helpers import build_snapshot, example_rules

    from hoard import db
    from hoard.admin import create_source
    from hoard.main import create_app
    from hoard.rules_web import folder_report

    def slash(path):
        return path.replace("\\", "/")

    def run(*libraries):
        path = str(tmp_path / "check.sqlite3")
        # Checked with one person's own rules (origin folders, advice), as the folder check is about them.
        app = create_app(path, rules=example_rules())
        client = TestClient(app)
        conn = db.connect(path)
        try:
            for lib in libraries:
                sid, token = create_source(conn, "folder", lib.library, root_path=slash(lib.path))
                with conn:
                    conn.execute("UPDATE sources SET layout = ? WHERE id = ?", (lib.layout, sid))
                body = build_snapshot(lib)
                r = client.put(f"/api/v1/sources/{sid}/snapshot", json=body,
                               headers={"Authorization": f"Bearer {token}"})
                assert r.status_code == 200, r.text
            report = folder_report(conn, app.state.rules)
        finally:
            conn.close()
        found: dict[str, dict] = {}
        for place in report["places"]:
            for group in place["groups"]:
                for f in group["findings"]:
                    found.setdefault(f.rule, {})[f.path] = f
        for group in report["across"]:
            for f in group["findings"]:
                found.setdefault(f.rule, {})[f.path] = f
        return found

    return run


@pytest.fixture
def folders_exist(monkeypatch):
    """Let every typed folder pass the check on save (the paths in these tests are made up)."""
    from hoard import folder_pick

    monkeypatch.setattr(folder_pick, "look", lambda path, wait=None: folder_pick.Look("ok"))
