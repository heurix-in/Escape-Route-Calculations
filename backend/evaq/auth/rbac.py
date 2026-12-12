"""Roles and what each may do through the API.

Roles rise in this order, and each includes what the one before it may do:

  viewer    read everything, download reports
  engineer  change projects, drawings, models, settings; run calculations; prepare reports
  checker   as engineer, and check or return a report revision
  approver  as checker, and approve a report revision; delete projects

``is_admin`` is separate from the role: it allows managing users, project roles and
reading the whole audit log.  A project role (project_members) replaces the user's
global role inside that project.  The signing steps are checked in the sign
endpoint itself, because the step is in the request body.
"""
from __future__ import annotations

import re
from typing import Optional

ROLES = ("viewer", "engineer", "checker", "approver")
_RANK = {r: i for i, r in enumerate(ROLES)}

SIGN_STEP_ROLE = {"prepare": "engineer", "check": "checker", "return": "checker", "approve": "approver"}

PUBLIC = {"/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/providers"}
SIGNED_IN_ONLY = {"/api/auth/me", "/api/auth/logout", "/api/auth/password"}
_PID = re.compile(r"^/api/projects/([A-Za-z0-9_-]+)")
_SIGN = re.compile(r"^/api/projects/[A-Za-z0-9_-]+/document/revisions/[^/]+/sign$")


def role_at_least(role: Optional[str], need: str) -> bool:
    return role in _RANK and _RANK[role] >= _RANK[need]


def project_of(path: str) -> Optional[str]:
    m = _PID.match(path)
    return m.group(1) if m else None


def rule(method: str, path: str) -> tuple[str, Optional[str]]:
    """What a request needs: ("public"|"signed_in"|"admin"|"role", minimum role or None)."""
    method = method.upper()
    if not path.startswith("/api/") or path in PUBLIC or method == "OPTIONS":
        return "public", None
    if path in SIGNED_IN_ONLY:
        return "signed_in", None
    if path.startswith("/api/auth/"):
        return "admin", None
    if method in ("GET", "HEAD"):
        return "role", "viewer"
    if _SIGN.match(path):
        return "role", "viewer"   # the step decides; see SIGN_STEP_ROLE
    if method == "DELETE" and re.fullmatch(r"/api/projects/[A-Za-z0-9_-]+", path):
        return "role", "approver"
    return "role", "engineer"
