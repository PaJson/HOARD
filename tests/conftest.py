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
