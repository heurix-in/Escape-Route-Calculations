"""Accounts, sessions, project roles and the per-user audit log."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.engine import Engine

from .. import db
from .passwords import burn_time, check_policy, hash_password, verify_password
from .providers import Identity, LocalPasswordProvider
from .rbac import ROLES

MAX_FAILED = 5
LOCK_MINUTES = 15
USERNAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789._-@")


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso() -> str:
    return _now().isoformat(timespec="seconds")


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    if d is not None and d.tzinfo is None:   # SQLite gives back naive datetimes
        d = d.replace(tzinfo=timezone.utc)
    return d


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def public_user(row) -> dict:
    return dict(id=row["id"], username=row["username"], name=row["name"], email=row["email"], role=row["role"],
                is_admin=bool(row["is_admin"]), active=bool(row["active"]), auth_provider=row["auth_provider"],
                created_at=row["created_at"])


class AuthService:
    def __init__(self, engine: Engine, session_hours: Optional[float] = None):
        self.engine = engine
        self.session_hours = float(session_hours or os.environ.get("EVAQ_SESSION_HOURS", 12))
        self.providers = {"local": LocalPasswordProvider(self)}

    # -- users ------------------------------------------------------------------
    def _get(self, **where) -> Optional[dict]:
        t = db.users
        q = select(t).where(and_(*[getattr(t.c, k) == v for k, v in where.items()]))
        with self.engine.connect() as c:
            r = c.execute(q).mappings().first()
        return dict(r) if r else None

    def get_user(self, user_id: str) -> Optional[dict]:
        r = self._get(id=user_id)
        return public_user(r) if r else None

    def list_users(self) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(select(db.users).order_by(db.users.c.username)).mappings().all()
        return [public_user(r) for r in rows]

    def count_users(self) -> int:
        with self.engine.connect() as c:
            return c.execute(select(func.count()).select_from(db.users)).scalar_one()

    def create_user(self, username: str, name: str, role: str, password: Optional[str] = None, email: str = "",
                    is_admin: bool = False, auth_provider: str = "local", external_subject: Optional[str] = None,
                    by: Optional[dict] = None) -> dict:
        username = username.strip().lower()
        if not username or not set(username) <= USERNAME_OK or len(username) > 120:
            raise AuthError("User name may use letters, digits and . _ - @ only", 422)
        if role not in ROLES:
            raise AuthError(f"Role must be one of {', '.join(ROLES)}", 422)
        if not name.strip():
            raise AuthError("A display name is required", 422)
        if auth_provider == "local":
            if not password:
                raise AuthError("A password is required for a local account", 422)
            check_policy(password, username)
            pw = hash_password(password)
        else:
            if not external_subject:
                raise AuthError("An SSO account needs the subject id from the identity provider", 422)
            pw = None
        if self._get(username=username):
            raise AuthError("That user name is taken", 409)
        row = dict(id="u" + uuid.uuid4().hex[:12], username=username, name=name.strip(), email=email.strip(),
                   role=role, is_admin=is_admin, active=True, auth_provider=auth_provider,
                   external_subject=external_subject, password_hash=pw, failed_logins=0, locked_until=None,
                   created_at=_iso(), updated_at=_iso())
        with self.engine.begin() as c:
            c.execute(insert(db.users).values(**row))
        self.event("user.create", f"{username} ({role}{', admin' if is_admin else ''}, {auth_provider})", by=by)
        return public_user(row)

    def update_user(self, user_id: str, by: Optional[dict] = None, **changes) -> dict:
        row = self._get(id=user_id)
        if not row:
            raise AuthError("No such user", 404)
        allowed = {k: v for k, v in changes.items() if k in ("name", "email", "role", "is_admin", "active") and v is not None}
        if "role" in allowed and allowed["role"] not in ROLES:
            raise AuthError(f"Role must be one of {', '.join(ROLES)}", 422)
        if (allowed.get("is_admin") is False or allowed.get("active") is False) and row["is_admin"]:
            if self._admins(exclude=user_id) == 0:
                raise AuthError("At least one active administrator must remain", 409)
        if not allowed:
            return public_user(row)
        allowed["updated_at"] = _iso()
        with self.engine.begin() as c:
            c.execute(update(db.users).where(db.users.c.id == user_id).values(**allowed))
            if allowed.get("active") is False:
                c.execute(delete(db.sessions).where(db.sessions.c.user_id == user_id))
        self.event("user.update", f"{row['username']}: " + ", ".join(f"{k}={v}" for k, v in allowed.items()
                                                                     if k != "updated_at"), by=by)
        return self.get_user(user_id)

    def _admins(self, exclude: str = "") -> int:
        t = db.users
        with self.engine.connect() as c:
            return c.execute(select(func.count()).select_from(t).where(t.c.is_admin.is_(True), t.c.active.is_(True),
                                                                       t.c.id != exclude)).scalar_one()

    def set_password(self, user_id: str, new: str, old: Optional[str] = None, by: Optional[dict] = None) -> None:
        row = self._get(id=user_id)
        if not row or row["auth_provider"] != "local":
            raise AuthError("Only local accounts have an EVAQ password", 409)
        if old is not None and not verify_password(old, row["password_hash"]):
            raise AuthError("The current password is not right", 403)
        check_policy(new, row["username"])
        with self.engine.begin() as c:
            c.execute(update(db.users).where(db.users.c.id == user_id).values(
                password_hash=hash_password(new), failed_logins=0, locked_until=None, updated_at=_iso()))
            c.execute(delete(db.sessions).where(db.sessions.c.user_id == user_id))
        self.event("user.password", f"Password changed for {row['username']}", by=by)

    # -- signing in ---------------------------------------------------------------
    def check_password(self, username: str, password: str) -> Optional[dict]:
        row = self._get(username=(username or "").strip().lower())
        if row is None or row["auth_provider"] != "local":
            burn_time(password or "")
            return None
        locked = _aware(row["locked_until"])
        if locked and locked > _now():
            raise AuthError("Too many failed sign-ins. Try again later or ask an administrator.", 429)
        if not verify_password(password or "", row["password_hash"]):
            fails = row["failed_logins"] + 1
            vals = dict(failed_logins=fails)
            if fails >= MAX_FAILED:
                vals = dict(failed_logins=0, locked_until=_now() + timedelta(minutes=LOCK_MINUTES))
            with self.engine.begin() as c:
                c.execute(update(db.users).where(db.users.c.id == row["id"]).values(**vals))
            return None
        if row["failed_logins"] or row["locked_until"]:
            with self.engine.begin() as c:
                c.execute(update(db.users).where(db.users.c.id == row["id"]).values(failed_logins=0, locked_until=None))
        return row

    def login(self, provider: str, credentials: dict) -> tuple[str, dict]:
        prov = self.providers.get(provider)
        if prov is None:
            raise AuthError("Unknown sign-in method", 400)
        try:
            ident = prov.authenticate(credentials)
        except AuthError as e:
            self.event("auth.locked", str(credentials.get("username", ""))[:120])
            raise e
        if ident is None:
            self.event("auth.failed", str(credentials.get("username", ""))[:120])
            raise AuthError("User name or password is not right", 401)
        return self.login_identity(ident)

    def login_identity(self, ident: Identity) -> tuple[str, dict]:
        """Open a session for an identity a provider vouched for. SSO identities must
        match an account an administrator registered (no accounts are made on the fly)."""
        if ident.provider == "local":
            row = self._get(id=ident.subject)
        else:
            row = self._get(auth_provider=ident.provider, external_subject=ident.subject)
        if row is None:
            self.event("auth.failed", f"No EVAQ account for {ident.provider} subject")
            raise AuthError("There is no EVAQ account for this sign-in. Ask an administrator.", 403)
        if not row["active"]:
            self.event("auth.failed", f"{row['username']} is disabled")
            raise AuthError("This account is disabled", 403)
        token = secrets.token_urlsafe(32)
        t = _now()
        with self.engine.begin() as c:
            c.execute(insert(db.sessions).values(token_hash=_token_hash(token), user_id=row["id"], created_at=t,
                                                 expires_at=t + timedelta(hours=self.session_hours), last_seen=t))
        user = public_user(row)
        self.event("auth.login", f"{row['username']} via {ident.provider}", by=user)
        return token, user

    def resolve(self, token: Optional[str]) -> Optional[dict]:
        if not token:
            return None
        th = _token_hash(token)
        with self.engine.connect() as c:
            s = c.execute(select(db.sessions).where(db.sessions.c.token_hash == th)).mappings().first()
        if s is None:
            return None
        if _aware(s["expires_at"]) <= _now():
            with self.engine.begin() as c:
                c.execute(delete(db.sessions).where(db.sessions.c.token_hash == th))
            return None
        row = self._get(id=s["user_id"])
        if row is None or not row["active"]:
            return None
        return public_user(row)

    def logout(self, token: Optional[str], user: Optional[dict] = None) -> None:
        if token:
            with self.engine.begin() as c:
                c.execute(delete(db.sessions).where(db.sessions.c.token_hash == _token_hash(token)))
        self.event("auth.logout", (user or {}).get("username", ""), by=user)

    # -- project roles --------------------------------------------------------------
    def project_role(self, user: dict, project_id: Optional[str]) -> str:
        if project_id:
            t = db.project_members
            with self.engine.connect() as c:
                r = c.execute(select(t.c.role).where(t.c.project_id == project_id, t.c.user_id == user["id"])).first()
            if r:
                return r[0]
        return user["role"]

    def members(self, project_id: str) -> list[dict]:
        t, u = db.project_members, db.users
        q = select(t.c.user_id, t.c.role, t.c.added_at, u.c.username, u.c.name).join(u, u.c.id == t.c.user_id) \
            .where(t.c.project_id == project_id).order_by(u.c.username)
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(q).mappings()]

    def set_member(self, project_id: str, user_id: str, role: Optional[str], by: Optional[dict] = None) -> None:
        if role is not None and role not in ROLES:
            raise AuthError(f"Role must be one of {', '.join(ROLES)}", 422)
        if not self._get(id=user_id):
            raise AuthError("No such user", 404)
        t = db.project_members
        with self.engine.begin() as c:
            c.execute(delete(t).where(t.c.project_id == project_id, t.c.user_id == user_id))
            if role is not None:
                c.execute(insert(t).values(project_id=project_id, user_id=user_id, role=role, added_at=_iso()))
        self.event("project.member", f"{user_id} -> {role or 'global role'}", by=by, project_id=project_id)

    # -- audit ----------------------------------------------------------------------
    def event(self, action: str, detail: str = "", by: Optional[dict] = None, project_id: Optional[str] = None,
              method: Optional[str] = None, path: Optional[str] = None, status: Optional[int] = None,
              extra: Optional[dict] = None) -> None:
        row = dict(at=_iso(), action=action, detail=detail, user_id=(by or {}).get("id"),
                   username=(by or {}).get("username"), project_id=project_id, method=method, path=path,
                   status=status, extra=json.dumps(extra) if extra else None)
        with self.engine.begin() as c:
            c.execute(insert(db.audit_events).values(**row))

    def audit_log(self, user_id: Optional[str] = None, project_id: Optional[str] = None, limit: int = 500) -> list[dict]:
        t = db.audit_events
        q = select(t).order_by(t.c.id.desc()).limit(max(1, min(limit, 5000)))
        if user_id:
            q = q.where(t.c.user_id == user_id)
        if project_id:
            q = q.where(t.c.project_id == project_id)
        with self.engine.connect() as c:
            return [{k: v for k, v in dict(r).items() if v is not None} for r in c.execute(q).mappings()]
