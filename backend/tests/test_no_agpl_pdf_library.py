"""EVAQ must not use PyMuPDF / MuPDF (AGPL). PDF reading uses pypdfium2 (PDFium, Apache-2.0 / BSD-3)
and PDF writing uses ReportLab (BSD). These tests fail if PyMuPDF comes back anywhere in the code or is
pulled in when the app loads."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BANNED = re.compile(r"^\s*(import|from)\s+(fitz|pymupdf)\b", re.M)


def _sources():
    for top in ("backend", "tools", "packaging"):
        for p in (ROOT / top).rglob("*.py"):
            if p.resolve() == Path(__file__).resolve():
                continue
            yield p


def test_no_pymupdf_import_in_source():
    hits = [str(p.relative_to(ROOT)) for p in _sources() if BANNED.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert not hits, f"PyMuPDF (AGPL) imported in: {hits}"


def test_pymupdf_not_in_requirements_or_build():
    for rel in ("backend/requirements.txt", "backend/requirements-dev.txt", "packaging/windows/evaq.spec", "Dockerfile"):
        p = ROOT / rel
        if p.exists():
            text = p.read_text(encoding="utf-8").lower()
            assert "pymupdf" not in text and '"fitz"' not in text, rel


def test_app_import_does_not_load_pymupdf():
    code = ("import sys, evaq.main, evaq.demo, evaq.cad.dxf_import, evaq.reports.render; "
            "bad = [m for m in sys.modules if m.split('.')[0] in ('fitz', 'pymupdf')]; "
            "print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT / "backend", capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
