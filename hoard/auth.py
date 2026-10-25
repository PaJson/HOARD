"""Agent tokens: random, shown once, stored only as a SHA-256 hash."""
import hashlib
import secrets


def new_token():
    return secrets.token_urlsafe(32)


def hash_token(token):
    # Tokens are 256-bit random values, so a plain fast hash is enough.
    return hashlib.sha256(token.encode()).hexdigest()
