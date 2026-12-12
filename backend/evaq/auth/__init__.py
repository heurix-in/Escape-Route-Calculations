"""Multi-user sign-in, roles and audit log (Phase 5).

Sign-in is off unless ``EVAQ_AUTH=1``; with it off EVAQ behaves as the single-user
tool it was before.  See ``service.py`` for roles and ``cli.py`` for set-up.
"""
import os

from .rbac import ROLES, role_at_least  # noqa: F401


def enabled() -> bool:
    return os.environ.get("EVAQ_AUTH", "").strip().lower() in ("1", "true", "yes", "on")
