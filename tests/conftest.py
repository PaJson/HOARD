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
    from hoard.schemas import ReleaseIn

    def run(item, rules=None):
        return {r["label"]: classify(ReleaseIn(**r), item["title"], rules or Rules())[:3] for r in item["releases"]}

    return run
