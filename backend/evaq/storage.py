"""Project store (JSON records + PDF/PNG files).

Records (project, drawing, model, runs, comparisons, document control, audit) go
through a record backend: ``FileRecords`` (the original layout below, the default)
or ``DbRecords`` (the ``records`` table of the EVAQ database, chosen with
``EVAQ_RECORDS=db``).  Binary files (source PDF/DXF, overlay PNGs, logos) always
stay on disk under the data folder.

Layout::

    <data>/projects/<pid>/project.json
    <data>/projects/<pid>/audit.jsonl
    <data>/projects/<pid>/drawings/<did>/{drawing.json, source.pdf, model.json, analysis.json, scenarios.json}
    <data>/projects/<pid>/runs/<rid>.json
    <data>/projects/<pid>/comparisons/<cid>.json  (+ <cid>.png overlay)
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .models import DocumentControl, Drawing, DrawingModel, HazardScenario, Project

_lock = threading.RLock()


def run_content_hash(run: dict) -> str:
    """SHA-256 of a run record (excluding its own hash), canonical JSON."""
    body = {k: v for k, v in run.items() if k != "content_hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def verify_run(run: dict) -> bool:
    """True when the record has a content hash and it still matches the record."""
    return bool(run.get("content_hash")) and run["content_hash"] == run_content_hash(run)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:10]


class FileRecords:
    """JSON records as files under the data folder (the original EVAQ layout)."""
    kind = "file"

    def __init__(self, root: Path):
        self.root = root

    def _f(self, key: str) -> Path:
        return self.root / key

    def read(self, key: str):
        f = self._f(key)
        if not f.exists():
            raise KeyError(key)
        return json.loads(f.read_text())

    def write(self, key: str, data) -> None:
        path = self._f(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with _lock:
            tmp.write_text(json.dumps(data, indent=1, default=str))
            tmp.replace(path)

    def exists(self, key: str) -> bool:
        return self._f(key).exists()

    def list(self, prefix: str, suffix: str = ".json") -> list[str]:
        """Keys directly inside ``prefix`` (a folder) that end with ``suffix``."""
        base = self._f(prefix)
        if not base.exists():
            return []
        return sorted(f"{prefix}/{f.name}" for f in base.iterdir() if f.is_file() and f.name.endswith(suffix))

    def children(self, prefix: str) -> list[str]:
        base = self._f(prefix)
        if not base.exists():
            return []
        return sorted(d.name for d in base.iterdir() if d.is_dir())

    def delete_prefix(self, prefix: str) -> None:
        pass  # files are removed with the folder

    def append_audit(self, pid: str, entry: dict) -> None:
        f = self.root / "projects" / pid / "audit.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with _lock, f.open("a") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")

    def read_audit(self, pid: str, limit: int) -> list[dict]:
        f = self.root / "projects" / pid / "audit.jsonl"
        if not f.exists():
            return []
        return [json.loads(l) for l in reversed(f.read_text().splitlines()[-limit:])]


class DbRecords:
    """JSON records as rows of the ``records`` table (SQLite by default, PostgreSQL-ready)."""
    kind = "db"

    def __init__(self, engine):
        from . import db
        self.engine = engine
        self.t = db.records
        self.audit_t = db.audit_events

    @staticmethod
    def _pid(key: str) -> str:
        parts = key.split("/")
        return parts[1] if len(parts) > 1 and parts[0] == "projects" else ""

    def read(self, key: str):
        from sqlalchemy import select
        with self.engine.connect() as c:
            row = c.execute(select(self.t.c.data).where(self.t.c.key == key)).first()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def write(self, key: str, data) -> None:
        from sqlalchemy import delete, insert
        body = json.dumps(data, default=str)
        with _lock, self.engine.begin() as c:
            c.execute(delete(self.t).where(self.t.c.key == key))
            c.execute(insert(self.t).values(key=key, project_id=self._pid(key), data=body, updated_at=now()))

    def exists(self, key: str) -> bool:
        from sqlalchemy import select
        with self.engine.connect() as c:
            return c.execute(select(self.t.c.key).where(self.t.c.key == key)).first() is not None

    def _keys(self, prefix: str) -> list[str]:
        from sqlalchemy import select
        like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(select(self.t.c.key).where(self.t.c.key.like(like, escape="\\")))]

    def list(self, prefix: str, suffix: str = ".json") -> list[str]:
        n = prefix.count("/") + 1
        return sorted(k for k in self._keys(prefix) if k.count("/") == n and k.endswith(suffix))

    def children(self, prefix: str) -> list[str]:
        n = prefix.count("/") + 1
        return sorted({k.split("/")[n] for k in self._keys(prefix) if k.count("/") > n})

    def delete_prefix(self, prefix: str) -> None:
        from sqlalchemy import delete
        like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
        with _lock, self.engine.begin() as c:
            c.execute(delete(self.t).where(self.t.c.key.like(like, escape="\\")))

    def append_audit(self, pid: str, entry: dict) -> None:
        from sqlalchemy import insert
        e = dict(entry)
        row = dict(at=e.pop("at"), action=e.pop("action"), detail=e.pop("detail", ""), project_id=pid,
                   user_id=e.pop("user_id", None), username=e.pop("user", None),
                   extra=json.dumps(e, default=str) if e else None)
        with self.engine.begin() as c:
            c.execute(insert(self.audit_t).values(**row))

    def read_audit(self, pid: str, limit: int) -> list[dict]:
        from sqlalchemy import select
        t = self.audit_t
        q = (select(t).where(t.c.project_id == pid).where(t.c.method.is_(None))
             .order_by(t.c.id.desc()).limit(limit))
        out = []
        with self.engine.connect() as c:
            for r in c.execute(q).mappings():
                d = dict(at=r["at"], action=r["action"], detail=r["detail"])
                if r["username"]:
                    d["user"] = r["username"]
                if r["user_id"]:
                    d["user_id"] = r["user_id"]
                if r["extra"]:
                    d.update(json.loads(r["extra"]))
                out.append(d)
        return out


def make_records(root: Path):
    mode = os.environ.get("EVAQ_RECORDS", "file").strip().lower()
    if mode == "db":
        from .db import get_engine
        return DbRecords(get_engine(data_dir=root))
    if mode not in ("", "file"):
        raise ValueError(f"EVAQ_RECORDS must be 'file' or 'db', not {mode!r}")
    return FileRecords(root)


class Store:
    def __init__(self, root: Optional[str] = None, records=None):
        self.root = Path(root or os.environ.get("EVAQ_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
        (self.root / "projects").mkdir(parents=True, exist_ok=True)
        self.records = records or make_records(self.root)

    # -- helpers -------------------------------------------------------------
    def _p(self, pid: str) -> Path:
        if not pid.replace("_", "").replace("-", "").isalnum():
            raise KeyError(pid)
        return self.root / "projects" / pid

    def _d(self, pid: str, did: str) -> Path:
        if not did.replace("_", "").replace("-", "").isalnum():
            raise KeyError(did)
        return self._p(pid) / "drawings" / did

    def _key(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _write(self, path: Path, data) -> None:
        self.records.write(self._key(path), data)

    def _read(self, path: Path):
        return self.records.read(self._key(path))

    def _exists(self, path: Path) -> bool:
        return self.records.exists(self._key(path))

    def _list(self, folder: Path) -> list[Path]:
        return [self.root / k for k in self.records.list(self._key(folder))]

    # -- projects ------------------------------------------------------------
    def list_projects(self) -> list[Project]:
        out = []
        for name in self.records.children("projects"):
            f = self.root / "projects" / name / "project.json"
            if self._exists(f):
                out.append(Project(**self._read(f)))
        out.sort(key=lambda p: p.updated_at, reverse=True)
        return out

    def get_project(self, pid: str) -> Project:
        return Project(**self._read(self._p(pid) / "project.json"))

    def save_project(self, p: Project) -> Project:
        p.updated_at = now()
        self._write(self._p(p.id) / "project.json", p.model_dump())
        return p

    def delete_project(self, pid: str) -> None:
        self.records.delete_prefix(self._key(self._p(pid)))
        shutil.rmtree(self._p(pid), ignore_errors=True)

    # -- drawings ------------------------------------------------------------
    def list_drawings(self, pid: str) -> list[Drawing]:
        base = self._p(pid) / "drawings"
        out = [Drawing(**self._read(base / n / "drawing.json")) for n in self.records.children(self._key(base))
               if self._exists(base / n / "drawing.json")]
        out.sort(key=lambda d: d.uploaded_at)
        return out

    def get_drawing(self, pid: str, did: str) -> Drawing:
        return Drawing(**self._read(self._d(pid, did) / "drawing.json"))

    def save_drawing(self, d: Drawing) -> Drawing:
        self._write(self._d(d.project_id, d.id) / "drawing.json", d.model_dump())
        return d

    def pdf_path(self, pid: str, did: str) -> str:
        return str(self._d(pid, did) / "source.pdf")

    def save_pdf(self, pid: str, did: str, data: bytes) -> str:
        p = self._d(pid, did) / "source.pdf"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def save_source(self, pid: str, did: str, data: bytes, name: str) -> str:
        """Keep the original upload (e.g. the DXF) next to the PDF it was drawn onto."""
        p = self._d(pid, did) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def delete_drawing(self, pid: str, did: str) -> None:
        self.records.delete_prefix(self._key(self._d(pid, did)))
        shutil.rmtree(self._d(pid, did), ignore_errors=True)

    def get_model(self, pid: str, did: str) -> DrawingModel:
        f = self._d(pid, did) / "model.json"
        if not self._exists(f):
            return DrawingModel()
        return DrawingModel(**self._read(f))

    def save_model(self, pid: str, did: str, m: DrawingModel) -> None:
        self._write(self._d(pid, did) / "model.json", m.model_dump())

    def save_analysis(self, pid: str, did: str, a: dict) -> None:
        self._write(self._d(pid, did) / "analysis.json", a)

    def get_analysis(self, pid: str, did: str) -> dict:
        try:
            return self._read(self._d(pid, did) / "analysis.json")
        except KeyError:
            return {}

    # -- hazard scenarios (kept apart from the drawing model: editing one does not change the model) ----------
    def list_scenarios(self, pid: str, did: str) -> list[HazardScenario]:
        try:
            return [HazardScenario(**x) for x in self._read(self._d(pid, did) / "scenarios.json")]
        except KeyError:
            return []

    def get_scenario(self, pid: str, did: str, sid: str) -> HazardScenario:
        for sc in self.list_scenarios(pid, did):
            if sc.id == sid:
                return sc
        raise KeyError(sid)

    def save_scenario(self, pid: str, did: str, sc: HazardScenario) -> HazardScenario:
        with _lock:
            lst = [x for x in self.list_scenarios(pid, did) if x.id != sc.id]
            sc.updated_at = now()
            if not sc.created_at:
                sc.created_at = sc.updated_at
            lst.append(sc)
            self._write(self._d(pid, did) / "scenarios.json", [x.model_dump() for x in lst])
        return sc

    def delete_scenario(self, pid: str, did: str, sid: str) -> None:
        with _lock:
            lst = self.list_scenarios(pid, did)
            if not any(x.id == sid for x in lst):
                raise KeyError(sid)
            self._write(self._d(pid, did) / "scenarios.json", [x.model_dump() for x in lst if x.id != sid])

    # -- runs ------------------------------------------------------------------
    def save_run(self, pid: str, run: dict) -> dict:
        """Store a calculation / simulation run once. Runs are immutable records:
        an existing run file is never overwritten, and a content hash is stored so
        any later change to the record can be detected (see ``verify_run``)."""
        run.setdefault("id", new_id("r"))
        path = self._p(pid) / "runs" / f"{run['id']}.json"
        if self._exists(path):
            raise ValueError(f"Run {run['id']} already exists – runs are immutable")
        run["content_hash"] = run_content_hash(run)
        self._write(path, run)
        return run

    def get_run(self, pid: str, rid: str) -> dict:
        if not rid.isalnum():
            raise KeyError(rid)
        return self._read(self._p(pid) / "runs" / f"{rid}.json")

    def list_runs(self, pid: str, drawing_id: Optional[str] = None, kind: Optional[str] = None) -> list[dict]:
        base = self._p(pid) / "runs"
        out = []
        for f in self._list(base):
            r = self._read(f)
            if drawing_id and r.get("drawing", {}).get("id") != drawing_id:
                continue
            if kind and r.get("kind") != kind:
                continue
            out.append(dict(id=r["id"], kind=r.get("kind"), created_at=r["created_at"], drawing=r.get("drawing"),
                            summary=r.get("summary"), label=r.get("label", ""), overrides=r.get("overrides")))
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    def latest_run(self, pid: str, drawing_id: str, kind: str = "calculation") -> Optional[dict]:
        runs = self.list_runs(pid, drawing_id, kind)
        return self.get_run(pid, runs[0]["id"]) if runs else None

    # -- comparisons -------------------------------------------------------------
    def save_comparison(self, pid: str, cmp: dict, overlay: Optional[bytes]) -> dict:
        cmp.setdefault("id", new_id("c"))
        self._write(self._p(pid) / "comparisons" / f"{cmp['id']}.json", cmp)
        if overlay:
            png = self._p(pid) / "comparisons" / f"{cmp['id']}.png"
            png.parent.mkdir(parents=True, exist_ok=True)
            png.write_bytes(overlay)
        return cmp

    def get_comparison(self, pid: str, cid: str) -> dict:
        if not cid.isalnum():
            raise KeyError(cid)
        return self._read(self._p(pid) / "comparisons" / f"{cid}.json")

    def comparison_png(self, pid: str, cid: str) -> Path:
        if not cid.isalnum():
            raise KeyError(cid)
        return self._p(pid) / "comparisons" / f"{cid}.png"

    def list_comparisons(self, pid: str) -> list[dict]:
        base = self._p(pid) / "comparisons"
        out = []
        for f in self._list(base):
            c = self._read(f)
            out.append(dict(id=c["id"], created_at=c["created_at"], base=c["base"], revised=c["revised"],
                            summary=c["results"]["summary"]))
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    # -- document control (Phase 5) --------------------------------------------
    def get_document_control(self, pid: str) -> DocumentControl:
        self._p(pid)
        f = self._p(pid) / "document_control.json"
        return DocumentControl(**self._read(f)) if self._exists(f) else DocumentControl()

    def save_document_control(self, pid: str, dc: DocumentControl) -> DocumentControl:
        self._write(self._p(pid) / "document_control.json", dc.model_dump())
        return dc

    def logo_path(self, pid: str, name: str) -> Path:
        if not name.replace("_", "").replace("-", "").replace(".", "").isalnum() or ".." in name:
            raise KeyError(name)
        return self._p(pid) / "branding" / name

    def save_logo(self, pid: str, data: bytes, ext: str) -> str:
        name = f"logo.{ext}"
        f = self.logo_path(pid, name)
        f.parent.mkdir(parents=True, exist_ok=True)
        for old in f.parent.glob("logo.*"):
            old.unlink()
        f.write_bytes(data)
        return name

    # -- audit -------------------------------------------------------------------
    def audit(self, pid: str, action: str, detail: str = "", **extra) -> None:
        """Project audit line. When someone is signed in, their name and id are recorded with it."""
        from .auth.context import current_user
        u = current_user.get()
        entry = dict(at=now(), action=action, detail=detail, **extra)
        if u is not None:
            entry.setdefault("user", u.get("name") or u.get("username"))
            entry.setdefault("user_id", u.get("id"))
        self._p(pid)
        self.records.append_audit(pid, entry)

    def read_audit(self, pid: str, limit: int = 500) -> list[dict]:
        self._p(pid)
        return self.records.read_audit(pid, limit)
