"""File-based project store (JSON + PDF files).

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


class Store:
    def __init__(self, root: Optional[str] = None):
        self.root = Path(root or os.environ.get("EVAQ_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
        (self.root / "projects").mkdir(parents=True, exist_ok=True)

    # -- helpers -------------------------------------------------------------
    def _p(self, pid: str) -> Path:
        if not pid.replace("_", "").replace("-", "").isalnum():
            raise KeyError(pid)
        return self.root / "projects" / pid

    def _d(self, pid: str, did: str) -> Path:
        if not did.replace("_", "").replace("-", "").isalnum():
            raise KeyError(did)
        return self._p(pid) / "drawings" / did

    @staticmethod
    def _write(path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with _lock:
            tmp.write_text(json.dumps(data, indent=1, default=str))
            tmp.replace(path)

    @staticmethod
    def _read(path: Path):
        if not path.exists():
            raise KeyError(str(path))
        return json.loads(path.read_text())

    # -- projects ------------------------------------------------------------
    def list_projects(self) -> list[Project]:
        out = []
        for d in sorted((self.root / "projects").iterdir()):
            f = d / "project.json"
            if f.exists():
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
        shutil.rmtree(self._p(pid), ignore_errors=True)

    # -- drawings ------------------------------------------------------------
    def list_drawings(self, pid: str) -> list[Drawing]:
        base = self._p(pid) / "drawings"
        if not base.exists():
            return []
        out = [Drawing(**self._read(d / "drawing.json")) for d in base.iterdir() if (d / "drawing.json").exists()]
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
        shutil.rmtree(self._d(pid, did), ignore_errors=True)

    def get_model(self, pid: str, did: str) -> DrawingModel:
        f = self._d(pid, did) / "model.json"
        if not f.exists():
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
        if path.exists():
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
        if not base.exists():
            return []
        out = []
        for f in base.glob("*.json"):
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
            (self._p(pid) / "comparisons" / f"{cmp['id']}.png").write_bytes(overlay)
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
        if not base.exists():
            return []
        out = []
        for f in base.glob("*.json"):
            c = self._read(f)
            out.append(dict(id=c["id"], created_at=c["created_at"], base=c["base"], revised=c["revised"],
                            summary=c["results"]["summary"]))
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    # -- document control (Phase 5) --------------------------------------------
    def get_document_control(self, pid: str) -> DocumentControl:
        self._p(pid)
        f = self._p(pid) / "document_control.json"
        return DocumentControl(**self._read(f)) if f.exists() else DocumentControl()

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
        f = self._p(pid) / "audit.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with _lock, f.open("a") as fh:
            fh.write(json.dumps(dict(at=now(), action=action, detail=detail, **extra), default=str) + "\n")

    def read_audit(self, pid: str, limit: int = 500) -> list[dict]:
        f = self._p(pid) / "audit.jsonl"
        if not f.exists():
            return []
        lines = f.read_text().splitlines()[-limit:]
        return [json.loads(l) for l in reversed(lines)]
