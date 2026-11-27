"""Credential primitives: argon2id password hashing and opaque session tokens.

Framework-agnostic. Tokens are 256-bit random values; only their SHA-256 hex digest is ever
stored or logged-adjacent. Passwords are hashed with argon2id (argon2-cffi defaults).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()  # argon2id, library-recommended parameters
# Verified when the email is unknown, so failed logins take the same time either way.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))

# Small built-in deny list; length >= 12 already rules out most of the common corpus.
COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "password1234",
        "password12345",
        "password123456",
        "123456789012",
        "1234567890123",
        "qwertyuiop12",
        "qwerty123456",
        "iloveyou1234",
        "letmein12345",
        "welcome12345",
        "administrator",
        "passwordpassword",
        "aaaaaaaaaaaa",
        "abcdefghijkl",
        "abc123abc123",
        "changeme1234",
        "datapilot123",
        "datapilotai1",
    }
)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-work verification. ``None`` (unknown user) verifies against a dummy hash."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def tokens_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


def fingerprint(value: str) -> str:
    """Non-reversible identifier for rate-limit keys and session metadata (IPs, emails)."""
    return hashlib.sha256(f"datapilot:{value}".encode()).hexdigest()
