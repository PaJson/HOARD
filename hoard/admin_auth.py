"""Passwords and sign-in: one admin password and named user passwords in .env, and a signed cookie.

HOARD_ADMIN_PASSWORD opens everything. HOARD_USER_PASSWORDS (a JSON object name: password, a list, or comma-separated
text) opens everything except the admin things; the name tells the download log which computer it was. Without a
signed-in cookie only the start page's logo and the sign-in form are served (agents and clients use tokens).
"""
import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any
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


def users() -> dict[str, str]:
    """Return the user passwords by name from HOARD_USER_PASSWORDS: label -> password.

    A JSON object ({"laptop": "abc"}) names them; a JSON list (["abc", "def"]) or comma-separated text gives them
    the names "user 1", "user 2" (by place in the list). Blanks are dropped; a value that starts with [ or { but
    is not valid counts as comma-separated text.
    """
    raw = os.environ.get("HOARD_USER_PASSWORDS", "").strip()
    listed: Any = None
    if raw[:1] in ("[", "{"):
        try:
            listed = json.loads(raw)
        except ValueError:
            listed = None
    if isinstance(listed, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in listed.items()):
        return {k.strip(): v.strip() for k, v in listed.items() if k.strip() and v.strip()}
    if not (isinstance(listed, list) and all(isinstance(p, str) for p in listed)):
        listed = raw.split(",")
    return {f"user {n}": p.strip() for n, p in enumerate((p for p in listed if p.strip()), 1)}


def user_passwords() -> list[str]:
    """Return the user passwords alone (see `users`)."""
    return list(users().values())


def _signature(secret: str, text: str) -> str:
    """Return the cookie's signature: an HMAC of its text keyed by the password (a new password signs out)."""
    key = hashlib.sha256(b"hoard-admin\0" + secret.encode("utf-8")).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def _pack(label: str) -> str:
    """Return a label as cookie-safe text (URL-safe base64 without padding)."""
    return base64.urlsafe_b64encode(label.encode("utf-8")).decode().rstrip("=")


def _unpack(text: str) -> str | None:
    """Return the label that `_pack` made `text` of, or None when it is not one."""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except ValueError:
        return None


def cookie_value(secret: str, role: str = ADMIN_ROLE, label: str = ADMIN_ROLE, now: float | None = None) -> str:
    """Return a cookie value valid for DAYS: '<role>.<expiry>.<label>.<signature>' (the label is for the log)."""
    expires = int(now if now is not None else time.time()) + DAYS * 86400
    body = f"{role}.{expires}.{_pack(label)}"
    return f"{body}.{_signature(secret, body)}"


def sign_in(given: str) -> tuple[str, str, str] | None:
    """Return (role, password, label) when `given` is the admin password or a user password, else None.

    Every candidate is compared, so the time taken does not tell which one was close.
    """
    found: tuple[str, str, str] | None = None
    admin = password()
    candidates = ([(ADMIN_ROLE, admin, ADMIN_ROLE)] if admin else []) + [(USER_ROLE, p, n) for n, p in users().items()]
    for role, secret, label in candidates:
        if hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8")) and found is None:
            found = (role, secret, label)
    return found


def session(request: Request) -> tuple[str, str] | None:
    """Return (role, label) when the request carries a valid, unexpired cookie for a current password, else None.

    A user's cookie is checked against the password of the name in it, so removing or changing that password
    signs that computer out and no other.
    """
    kind, _, rest = request.cookies.get(COOKIE, "").partition(".")
    expires, _, rest = rest.partition(".")
    packed, _, signature = rest.partition(".")
    label = _unpack(packed)
    if not expires.isdigit() or int(expires) < time.time() or label is None:
        return None
    if kind == ADMIN_ROLE:
        secret = password() if label == ADMIN_ROLE else None
    elif kind == USER_ROLE:
        secret = users().get(label)
    else:
        return None
    if secret is not None and hmac.compare_digest(signature, _signature(secret, f"{kind}.{expires}.{packed}")):
        return kind, label
    return None


def role(request: Request) -> str | None:
    """Return 'admin' or 'user' when the request is signed in, else None."""
    found = session(request)
    return found[0] if found else None


def who(request: Request) -> str:
    """Return the name of the password this request signed in with ('admin', or a user's name), else ''."""
    found = session(request)
    return found[1] if found else (role(request) or "")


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
