"""User accounts: password hashing, signed session tokens, admin bootstrap.

The app started as one shared password in an env var. Multi-user means real
per-person accounts with per-user salts (PBKDF2, stdlib only — no new
dependencies for a small team), and session cookies signed under a server
secret that survives restarts (a gitignored file, created on first boot).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from .config import BASE_DIR

_PBKDF2_ITERATIONS = 200_000
_SECRET_FILE = BASE_DIR / ".oyorecon_secret"
_TOKEN_TAG = "oyorecon-auth-v3"


def hash_password(password: str) -> tuple[str, str]:
    """PBKDF2-SHA256 hash and a fresh random salt, both hex-encoded."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt,
                                 _PBKDF2_ITERATIONS)
    return digest.hex(), salt.hex()


def verify_password(password: str, pass_hash: str, salt_hex: str) -> bool:
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(pass_hash)
    except ValueError:
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode(), salt,
                              _PBKDF2_ITERATIONS)
    return secrets.compare_digest(got, expected)


def server_secret() -> bytes:
    """The signing key for session tokens.

    Read from the gitignored secret file, or create it (0600) on first boot.
    A secret that changed on every restart would sign every session out, so
    the file is the durable home; losing it only invalidates old cookies.
    """
    if _SECRET_FILE.exists():
        data = _SECRET_FILE.read_bytes()
        if len(data) >= 32:
            return data
    data = os.urandom(32)
    _SECRET_FILE.write_bytes(data)
    try:
        os.chmod(_SECRET_FILE, 0o600)
    except OSError:  # noqa: BLE001 — best-effort on filesystems without chmod
        pass
    return data


def mint_token(user_id: int, expires: int | None = None) -> str:
    """A signed session token: '{expiry}.{hmac}' over user + expiry."""
    exp = expires if expires is not None else int(time.time()) + 12 * 3600
    payload = f"{_TOKEN_TAG}|{user_id}|{exp}".encode()
    sig = hmac.new(server_secret(), payload, hashlib.sha256).hexdigest()
    return f"{user_id}.{exp}.{sig}"


def verify_token(token: str) -> int | None:
    """The user_id the token grants, or None if it is forged/expired/garbage."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    uid_s, exp_s, sig = parts
    if not (uid_s.isdigit() and exp_s.isdigit()):
        return None
    user_id, exp = int(uid_s), int(exp_s)
    if exp < int(time.time()):
        return None
    payload = f"{_TOKEN_TAG}|{user_id}|{exp}".encode()
    expected = hmac.new(server_secret(), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return user_id


def bootstrap_admin(conn) -> None:
    """First boot on a hosted box: the old shared OYORECON_PASSWORD becomes
    the initial `admin` account. Does nothing once any user exists, and does
    nothing at all without a password (loopback-open local use stays as is)."""
    from . import storage
    pw = os.getenv("OYORECON_PASSWORD")
    if not pw or storage.user_count(conn) > 0:
        return
    pass_hash, salt = hash_password(pw)
    storage.create_user(conn, "admin", pass_hash, salt,
                        role="admin", display_name="Administrator")


def user_for_token(conn, token: str):
    """The active user row for a token, or None."""
    user_id = verify_token(token)
    if user_id is None:
        return None
    from . import storage
    user = storage.get_user_by_id(conn, user_id)
    if user is None or not user["active"]:
        return None
    return user
