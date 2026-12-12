"""Database for multi-user EVAQ (Phase 5).

One SQLAlchemy Core schema serves SQLite (the default, a single file in the data
folder) and PostgreSQL (set ``EVAQ_DATABASE_URL=postgresql+psycopg://...`` and install
the driver).  Only portable column types are used, and every statement is built with
SQLAlchemy Core, so the same code runs on both.

Tables
  records          project JSON records when ``EVAQ_RECORDS=db`` (binaries stay on disk)
  users            local and SSO accounts; passwords are scrypt hashes, never plain text
  sessions         sign-in sessions; only a SHA-256 of the token is stored
  project_members  per-project role that overrides a user's global role
  audit_events     per-user audit log of sign-ins and every change made through the API
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from sqlalchemy import (Boolean, Column, DateTime, Integer, MetaData, String, Table, Text, UniqueConstraint,
                        create_engine, event)
from sqlalchemy.engine import Engine

metadata = MetaData()

records = Table(
    "records", metadata,
    Column("key", String(400), primary_key=True),
    Column("project_id", String(64), index=True, nullable=False, default=""),
    Column("data", Text, nullable=False),
    Column("updated_at", String(40), nullable=False),
)

users = Table(
    "users", metadata,
    Column("id", String(32), primary_key=True),
    Column("username", String(120), unique=True, nullable=False),
    Column("name", String(200), nullable=False),
    Column("email", String(200), nullable=False, default=""),
    Column("role", String(20), nullable=False),
    Column("is_admin", Boolean, nullable=False, default=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("auth_provider", String(40), nullable=False, default="local"),
    Column("external_subject", String(300), nullable=True),
    Column("password_hash", String(400), nullable=True),
    Column("failed_logins", Integer, nullable=False, default=0),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
    UniqueConstraint("auth_provider", "external_subject", name="uq_users_provider_subject"),
)

sessions = Table(
    "sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", String(32), index=True, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
)

project_members = Table(
    "project_members", metadata,
    Column("project_id", String(64), primary_key=True),
    Column("user_id", String(32), primary_key=True),
    Column("role", String(20), nullable=False),
    Column("added_at", String(40), nullable=False),
)

audit_events = Table(
    "audit_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String(40), nullable=False, index=True),
    Column("user_id", String(32), nullable=True, index=True),
    Column("username", String(120), nullable=True),
    Column("project_id", String(64), nullable=True, index=True),
    Column("action", String(80), nullable=False),
    Column("method", String(10), nullable=True),
    Column("path", String(400), nullable=True),
    Column("status", Integer, nullable=True),
    Column("detail", Text, nullable=False, default=""),
    Column("extra", Text, nullable=True),
)

_engines: dict[str, Engine] = {}
_lock = threading.Lock()


def database_url(data_dir: Optional[Path] = None) -> str:
    url = os.environ.get("EVAQ_DATABASE_URL", "").strip()
    if url:
        return url
    root = Path(data_dir or os.environ.get("EVAQ_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
    root.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{root / 'evaq.db'}"


def get_engine(url: Optional[str] = None, data_dir: Optional[Path] = None) -> Engine:
    """One engine per URL; the schema is created on first use."""
    url = url or database_url(data_dir)
    with _lock:
        eng = _engines.get(url)
        if eng is None:
            kw = {}
            if url.startswith("sqlite"):
                kw["connect_args"] = {"check_same_thread": False, "timeout": 30}
            eng = create_engine(url, future=True, **kw)
            if url.startswith("sqlite"):
                @event.listens_for(eng, "connect")
                def _sqlite_pragmas(dbapi_conn, _rec):  # pragma: no cover - driver hook
                    cur = dbapi_conn.cursor()
                    cur.execute("PRAGMA journal_mode=WAL")
                    cur.execute("PRAGMA foreign_keys=ON")
                    cur.close()
            metadata.create_all(eng)
            _engines[url] = eng
        return eng
