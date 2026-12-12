"""Password hashing with scrypt (Python standard library).

Stored form: ``scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>``.  Plain passwords are never
stored or logged.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

N, R, P, DKLEN = 2 ** 14, 8, 1, 64
MIN_LENGTH = 10


class PasswordPolicyError(ValueError):
    pass


def check_policy(password: str, username: str = "") -> None:
    if len(password) < MIN_LENGTH:
        raise PasswordPolicyError(f"Password must be at least {MIN_LENGTH} characters")
    if username and username.lower() in password.lower():
        raise PasswordPolicyError("Password must not contain the user name")
    if len(set(password)) < 4:
        raise PasswordPolicyError("Password is too simple")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=64 * 1024 * 1024)
    b = lambda x: base64.b64encode(x).decode()  # noqa: E731
    return f"scrypt${N}${R}${P}${b(salt)}${b(dk)}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        want = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(got, want)
    except Exception:
        return False


_DUMMY = None


def burn_time(password: str) -> None:
    """Spend the same time as a real check when the user does not exist (no user-name probing by timing)."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_hex(8))
    verify_password(password, _DUMMY)
