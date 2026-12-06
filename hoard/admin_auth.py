"""The admin password: one password in .env (HOARD_ADMIN_PASSWORD) and a signed cookie, no user accounts.

Browsing, downloads and the Updates page stay open to anyone who can reach HOARD; the Review and Admin pages, every
change to the catalog and the folder paths need the password. Without one set, nobody is admin.
"""
import hashlib
import hmac
import os
import time

from fastapi import Depends, HTTPException, Request

COOKIE = "hoard_admin"
# How long a sign-in lasts.
DAYS = 30


def password() -> str | None:
    """Return the admin password from the environment, or None when it is not set."""
    return os.environ.get("HOARD_ADMIN_PASSWORD", "").strip() or None


def _signature(secret: str, expires: int) -> str:
    """Return the cookie's signature: an HMAC of its expiry, keyed by the password (a new password signs out all)."""
    key = hashlib.sha256(b"hoard-admin\0" + secret.encode("utf-8")).digest()
    return hmac.new(key, str(expires).encode(), hashlib.sha256).hexdigest()


def cookie_value(secret: str, now: float | None = None) -> str:
    """Return a cookie value valid for DAYS: '<expiry>.<signature>'."""
    expires = int(now if now is not None else time.time()) + DAYS * 86400
    return f"{expires}.{_signature(secret, expires)}"


def is_admin(request: Request) -> bool:
    """Tell whether the request carries a valid, unexpired admin cookie."""
    secret = password()
    if secret is None:
        return False
    expires, _, signature = request.cookies.get(COOKIE, "").partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return hmac.compare_digest(signature, _signature(secret, int(expires)))


def require_admin(request: Request) -> None:
    """Let only the admin through: a page asks for the password first, an action is refused.

    A part of a page fetched by htmx is refused too: htmx swaps no error in, while a redirect would put the login
    page inside the table that refreshes itself.
    """
    if is_admin(request):
        return
    if request.method == "GET" and "HX-Request" not in request.headers:
        raise HTTPException(303, headers={"Location": f"/login?next={request.url.path}"})
    raise HTTPException(403, "Sign in as admin first.")


# For a route that only the admin may use: dependencies=ADMIN.
ADMIN = [Depends(require_admin)]
