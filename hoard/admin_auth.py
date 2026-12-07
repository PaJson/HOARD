"""Passwords and sign-in: one admin password and any number of user passwords in .env, and a signed cookie.

HOARD_ADMIN_PASSWORD opens everything, the Review and Admin pages included. HOARD_USER_PASSWORDS (comma-separated,
one per computer or person, no user names) opens everything except the admin things. Without a signed-in cookie
nothing but the start page's logo and the sign-in form is served (agents and clients use their own tokens).
"""
import hashlib
import hmac
import json
import os
import time
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request

COOKIE = "hoard_session"
# How long a sign-in lasts.
DAYS = 30
ADMIN_ROLE = "admin"
USER_ROLE = "user"
# Reachable without signing in: the start page (it shows only the sign-in link), the sign-in form, monitors, and the
# browser's icon request. The agent and client API (/api/) checks bearer tokens of its own.
PUBLIC_PATHS = frozenset({"/", "/login", "/logout", "/health", "/favicon.ico"})
PUBLIC_PREFIXES = ("/api/",)


def password() -> str | None:
    """Return the admin password from the environment, or None when it is not set."""
    return os.environ.get("HOARD_ADMIN_PASSWORD", "").strip() or None


def user_passwords() -> list[str]:
    """Return the user passwords from HOARD_USER_PASSWORDS: a JSON list (["abc", "def"]) or comma-separated.

    Blanks are dropped. A value that starts with [ but is not a list of strings counts as comma-separated text.
    """
    raw = os.environ.get("HOARD_USER_PASSWORDS", "").strip()
    if raw.startswith("["):
        try:
            listed = json.loads(raw)
        except ValueError:
            listed = None
        if isinstance(listed, list) and all(isinstance(p, str) for p in listed):
            return [p.strip() for p in listed if p.strip()]
    return [p for p in (part.strip() for part in raw.split(",")) if p]


def _signature(secret: str, role: str, expires: int) -> str:
    """Return the cookie's signature: an HMAC of role and expiry keyed by the password (a new password signs out)."""
    key = hashlib.sha256(b"hoard-admin\0" + secret.encode("utf-8")).digest()
    return hmac.new(key, f"{role}.{expires}".encode(), hashlib.sha256).hexdigest()


def cookie_value(secret: str, role: str = ADMIN_ROLE, now: float | None = None) -> str:
    """Return a cookie value valid for DAYS: '<role>.<expiry>.<signature>'."""
    expires = int(now if now is not None else time.time()) + DAYS * 86400
    return f"{role}.{expires}.{_signature(secret, role, expires)}"


def sign_in(given: str) -> tuple[str, str] | None:
    """Return (role, password) when `given` is the admin password or a user password, else None.

    Every candidate is compared, so the time taken does not tell which one was close.
    """
    found: tuple[str, str] | None = None
    admin = password()
    candidates = ([(ADMIN_ROLE, admin)] if admin else []) + [(USER_ROLE, p) for p in user_passwords()]
    for role, secret in candidates:
        if hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8")) and found is None:
            found = (role, secret)
    return found


def role(request: Request) -> str | None:
    """Return 'admin' or 'user' when the request carries a valid, unexpired cookie for a current password."""
    kind, _, rest = request.cookies.get(COOKIE, "").partition(".")
    expires, _, signature = rest.partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return None
    if kind == ADMIN_ROLE:
        secrets = [password()]
    elif kind == USER_ROLE:
        secrets = list(user_passwords())
    else:
        return None
    for secret in secrets:
        if secret is not None and hmac.compare_digest(signature, _signature(secret, kind, int(expires))):
            return kind
    return None


def is_admin(request: Request) -> bool:
    """Tell whether the request is signed in as admin."""
    return role(request) == ADMIN_ROLE


def is_member(request: Request) -> bool:
    """Tell whether the request is signed in at all (admin or user)."""
    return role(request) is not None


def _refuse(request: Request, message: str, admin: bool = False) -> HTTPException:
    """Return the refusal: a page asks for the password first, an action or a part of a page is refused.

    A part of a page fetched by htmx is refused too: htmx swaps no error in, while a redirect would put the login
    page inside the table that refreshes itself.
    """
    if request.method == "GET" and "HX-Request" not in request.headers:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        # admin=1: the form asks for the admin password, and signing in with it replaces a user's session.
        return HTTPException(303, headers={
            "Location": f"/login?next={quote(target, safe='/%')}" + ("&admin=1" if admin else "")})
    return HTTPException(403, message)


def require_member(request: Request) -> None:
    """Let only a signed-in visitor through, except the public paths (the app's own dependency on every route)."""
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES) or is_member(request):
        return
    raise _refuse(request, "Sign in first.")


def require_admin(request: Request) -> None:
    """Let only the admin through: a page asks for the admin password (a user's session is upgraded by it)."""
    if is_admin(request):
        return
    raise _refuse(request, "Admin only." if is_member(request) else "Sign in as admin first.", admin=True)


# For a route that only the admin may use: dependencies=ADMIN.
ADMIN = [Depends(require_admin)]
