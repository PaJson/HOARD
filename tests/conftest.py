import pytest

from hoard import admin_auth

REAL_IS_ADMIN = admin_auth.is_admin


@pytest.fixture(autouse=True)
def signed_in_as_admin(monkeypatch):
    """Most tests use the Review and Admin pages; tests of what a visitor sees use the `visitor` fixture."""
    monkeypatch.setattr(admin_auth, "is_admin", lambda request: True)


@pytest.fixture
def visitor(monkeypatch, signed_in_as_admin):
    """The real check: admin only with a valid cookie for HOARD_ADMIN_PASSWORD (unset here unless a test sets it)."""
    monkeypatch.setattr(admin_auth, "is_admin", REAL_IS_ADMIN)
    monkeypatch.delenv("HOARD_ADMIN_PASSWORD", raising=False)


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
def folder_check(tmp_path, monkeypatch):
    """Return a function that scans libraries, sends them to a new server and returns its Folder check findings.

    {rule: {path: Finding}}, over every place; the layouts reach the server through HOARD_RULES_CONFIG.
    """
    from fastapi.testclient import TestClient

    from agents.folder_agent.scanner import build_snapshot
    from hoard import db
    from hoard.admin import create_source
    from hoard.main import create_app
    from hoard.rules_web import folder_report

    def slash(path):
        return path.replace("\\", "/")

    def run(*libraries):
        cfg = tmp_path / "check-config.toml"
        blocks = [f'[[library]]\nname = "{lib.name}"\npath = "{slash(lib.path)}"\nlayout = "{lib.layout}"\n'
                  for lib in libraries]
        cfg.write_text("".join(blocks), encoding="utf-8")
        monkeypatch.setenv("HOARD_RULES_CONFIG", str(cfg))
        path = str(tmp_path / "check.sqlite3")
        app = create_app(path)
        client = TestClient(app)
        conn = db.connect(path)
        try:
            for lib in libraries:
                sid, token = create_source(conn, "folder", lib.name, root_path=slash(lib.path))
                body = build_snapshot([lib])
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
        for f in report["spelling"]:
            found.setdefault("spelling", {})[f.path] = f
        return found

    return run
