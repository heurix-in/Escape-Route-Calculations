"""Move existing file projects into the database (``EVAQ_RECORDS=db``).

Copies every JSON record under ``<data>/projects`` into the ``records`` table and the
project audit trail into ``audit_events``.  Source files are left untouched (they
are the backup).  Run records keep their content hash and are checked after the
copy; a run whose hash no longer matches is reported and still copied as it is,
so the report shows the problem instead of hiding it.  Running it twice copies
nothing new.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import insert, select

from .. import db
from ..storage import DbRecords, verify_run


def migrate_file_projects(root: Path, engine, dry_run: bool = False) -> dict:
    root = Path(root)
    target = DbRecords(engine)
    out = dict(projects=0, records=0, skipped_same=0, conflicts=[], audit_lines=0, runs_checked=0,
               runs_hash_mismatch=[], dry_run=dry_run)
    base = root / "projects"
    if not base.exists():
        return out
    for pdir in sorted(d for d in base.iterdir() if d.is_dir()):
        if not (pdir / "project.json").exists():
            continue
        out["projects"] += 1
        for f in sorted(pdir.rglob("*.json")):
            key = f.relative_to(root).as_posix()
            data = json.loads(f.read_text())
            if "/runs/" in key:
                out["runs_checked"] += 1
                if not verify_run(data):
                    out["runs_hash_mismatch"].append(key)
            if target.exists(key):
                if target.read(key) == json.loads(json.dumps(data, default=str)):
                    out["skipped_same"] += 1
                else:
                    out["conflicts"].append(key)   # never overwrite something already in the database
                continue
            if not dry_run:
                target.write(key, data)
            out["records"] += 1
        audit = pdir / "audit.jsonl"
        if audit.exists():
            with engine.connect() as c:
                have = c.execute(select(db.audit_events.c.id).where(db.audit_events.c.project_id == pdir.name,
                                                                    db.audit_events.c.action == "migration.import")).first()
            if have is None:
                lines = [json.loads(l) for l in audit.read_text().splitlines() if l.strip()]
                if not dry_run:
                    for e in lines:
                        target.append_audit(pdir.name, dict(e))
                    with engine.begin() as c:
                        c.execute(insert(db.audit_events).values(
                            at=lines[-1]["at"] if lines else "", action="migration.import", project_id=pdir.name,
                            detail=f"{len(lines)} audit lines imported from the file store"))
                out["audit_lines"] += len(lines)
    # read every copied run back and check its hash in the database
    if not dry_run:
        for key in [k for k in _all_keys(engine) if "/runs/" in k]:
            if not verify_run(target.read(key)) and key not in out["runs_hash_mismatch"]:
                out["runs_hash_mismatch"].append(key)
    return out


def _all_keys(engine) -> list[str]:
    with engine.connect() as c:
        return [r[0] for r in c.execute(select(db.records.c.key))]
