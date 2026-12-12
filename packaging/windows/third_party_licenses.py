"""List the third-party software that ships inside the EVAQ desktop build, with licence texts.

Python side: every package needed by backend/requirements.txt (the full dependency closure, read from
the installed packages' metadata, so run it in the build environment). Screens side: the production
dependencies of frontend/package-lock.json (read from frontend/node_modules, so run 'npm ci' first).
Native libraries that some Python wheels carry inside them are listed from a fixed table below.

    python packaging/windows/third_party_licenses.py --txt packaging/windows/THIRD-PARTY-LICENSES.txt \
        --csv third-party-inventory.csv

The .txt goes into the build next to EVAQ.exe (most licences ask for their notice to travel with the
software). The .csv is the inventory for review. It is generated, not legal advice.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Libraries compiled into Python wheels or into the build itself. They have no package metadata of their
# own, so they are listed by hand. "where" names the wheel or file that carries them.
NATIVE = [
    ("Python (CPython runtime)", "3.12", "PSF-2.0", "python3*.dll / python runtime", ""),
    ("PyInstaller bootloader", "-", "GPL-2.0-or-later WITH Bootloader exception", "EVAQ.exe stub",
     "The exception allows distributing the bootloader with closed-source programs."),
    ("PDFium (PDF reading and page drawing)", "bundled with pypdfium2", "BSD-3-Clause / Apache-2.0",
     "pypdfium2_raw/pdfium.dll",
     "Built by pdfium-binaries. Its own third-party parts (FreeType under the FreeType Licence, HarfBuzz, ICU, "
     "libjpeg-turbo, OpenJPEG, Little CMS, libpng, libtiff, zlib, Abseil, AGG 2.3, fast_float, simdutf, Highway, "
     "Brotli, libyuv, llvm-libc) are permissive; their texts ship in the pypdfium2 notices below."),
    ("OpenBLAS", "bundled with NumPy/SciPy", "BSD-3-Clause", "numpy.libs / scipy.libs", ""),
    ("libgfortran / libquadmath (MinGW runtime)", "bundled with SciPy", "GPL-3.0-or-later WITH GCC Runtime Library Exception",
     "scipy.libs", "The runtime exception allows use in closed-source programs."),
    ("GEOS", "bundled with Shapely", "LGPL-2.1-only", "shapely.libs / geos*.dll", "Dynamically linked; LGPL terms apply."),
    ("OpenCV third-party code (e.g. libpng, libjpeg-turbo, zlib, OpenJPEG, protobuf)", "inside opencv-python-headless",
     "BSD / zlib / IJG / Apache-2.0", "cv2/cv2*.pyd", "OpenCV's FFmpeg plug-in is removed from the EVAQ build."),
    ("libjpeg-turbo, libpng, zlib, libtiff, libwebp, freetype, lcms2, openjpeg", "bundled with Pillow",
     "IJG / zlib / libpng / BSD / FTL", "PIL/*.dll", ""),
    ("libxml2, libxslt", "bundled with lxml", "MIT", "lxml/*.pyd", ""),
    ("Microsoft Edge WebView2 SDK (Microsoft.Web.WebView2.Core.dll, Microsoft.Web.WebView2.WinForms.dll, "
     "WebView2Loader.dll)", "bundled with pywebview", "BSD-3-Clause (Microsoft)", "webview/lib/",
     "Microsoft's WebView2 SDK licence allows redistribution in binary form with the copyright notice."),
    ("Python.Runtime.dll (pythonnet)", "bundled with pythonnet", "MIT", "pythonnet/runtime/", ""),
    ("Microsoft Edge WebView2 Runtime bootstrapper (MicrosoftEdgeWebview2Setup.exe)", "Evergreen",
     "Microsoft Software License Terms (WebView2 Runtime)", "installer only (runs if the PC lacks WebView2)",
     "Microsoft permits distributing the Evergreen bootstrapper with an application. The runtime itself is "
     "downloaded from Microsoft and is not part of EVAQ. Not open source: keep for review."),
]

COPYLEFT = re.compile(r"\b(A?GPL|LGPL|MPL|EPL|CDDL|EUPL|OSL|SSPL|copyleft)\b", re.I)


def _req_name(req: str) -> str:
    return re.split(r"[\s;<>=!~\[\(]", req.strip(), maxsplit=1)[0]


def python_closure(requirements: Path) -> list[metadata.Distribution]:
    try:
        from packaging.requirements import Requirement
    except ImportError:  # pragma: no cover
        Requirement = None
    todo = [_req_name(line) for line in requirements.read_text().splitlines()
            if line.strip() and not line.startswith(("#", "-"))]
    seen: dict[str, metadata.Distribution] = {}
    while todo:
        name = todo.pop()
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        seen[key] = dist
        for r in dist.requires or []:
            if Requirement is not None:
                req = Requirement(r)
                if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                    continue
                todo.append(req.name)
            elif "extra ==" not in r:
                todo.append(_req_name(r))
    return sorted(seen.values(), key=lambda d: d.metadata["Name"].lower())


def bundled_files(workdir: Path) -> set[str]:
    """Source paths of everything PyInstaller put into the build (read from its .toc files)."""
    import ast
    import os

    found: set[str] = set()

    def walk(x):
        if isinstance(x, str):
            if os.path.isabs(x):
                found.add(os.path.normcase(os.path.realpath(x)))
        elif isinstance(x, (list, tuple)):
            for y in x:
                walk(y)

    for toc in workdir.glob("*.toc"):
        try:
            walk(ast.literal_eval(toc.read_text(encoding="utf-8")))
        except (ValueError, SyntaxError):
            pass
    return found


def python_bundled(workdir: Path) -> list[metadata.Distribution]:
    """Installed packages that have at least one file inside the PyInstaller build."""
    import os

    files = bundled_files(workdir)
    out = {}
    for dist in metadata.distributions():
        name = (dist.metadata["Name"] or "").lower()
        if not name or name in out or name in ("pyinstaller", "pyinstaller-hooks-contrib", "pip", "setuptools", "wheel"):
            continue
        for f in dist.files or []:
            if str(f).endswith((".py", ".pyd", ".so", ".dll", ".json", ".xml", ".ttf", ".afm", ".pfb", ".txt")) or "." in f.name:
                if os.path.normcase(os.path.realpath(dist.locate_file(f))) in files:
                    out[name] = dist
                    break
    return sorted(out.values(), key=lambda d: d.metadata["Name"].lower())


# Packages whose metadata gives no licence, checked by hand against the project's own LICENSE file.
CHECKED_BY_HAND = {
    "clr_loader": "MIT (LICENSE file of github.com/pythonnet/clr-loader)",
    "clr-loader": "MIT (LICENSE file of github.com/pythonnet/clr-loader)",
}


def python_licence(dist: metadata.Distribution) -> str:
    lic = _python_licence(dist)
    if lic == "UNKNOWN":
        return CHECKED_BY_HAND.get((dist.metadata["Name"] or "").lower(), lic)
    return lic


def _python_licence(dist: metadata.Distribution) -> str:
    md = dist.metadata
    expr = md.get("License-Expression")
    if expr:
        return expr
    classifiers = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
    classifiers = [c for c in classifiers if c not in ("OSI Approved",)]
    lic = (md.get("License") or "").strip()
    if classifiers:
        return "; ".join(classifiers)
    if lic and len(lic) < 120:
        return lic
    return (lic.splitlines()[0][:100] + " ...") if lic else "UNKNOWN"


def python_licence_text(dist: metadata.Distribution) -> str:
    texts = []
    for f in dist.files or []:
        n = f.name.upper()
        if any(n.startswith(p) for p in ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")) or \
                "/LICENSES/" in str(f).upper() or "/LICENSE" in str(f).upper():
            try:
                p = Path(dist.locate_file(f))
                if p.is_file() and p.stat().st_size < 400_000:
                    texts.append(f"--- {f} ---\n" + p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    if not texts:
        lic = dist.metadata.get("License") or ""
        if len(lic) > 120:
            texts.append(lic)
    return "\n\n".join(texts)


def npm_closure(frontend: Path) -> list[dict]:
    lock = json.loads((frontend / "package-lock.json").read_text(encoding="utf-8"))
    out = []
    for path, info in (lock.get("packages") or {}).items():
        if not path or info.get("dev") or info.get("devOptional"):
            continue
        name = path.split("node_modules/")[-1]
        pkg_dir = frontend / path
        text = ""
        if pkg_dir.is_dir():
            for f in sorted(pkg_dir.iterdir()):
                if f.is_file() and re.match(r"(LICEN[SC]E|COPYING|NOTICE)", f.name, re.I):
                    text += f"--- {f.name} ---\n" + f.read_text(encoding="utf-8", errors="replace") + "\n"
        out.append(dict(name=name, version=info.get("version", ""), license=info.get("license", "UNKNOWN"), text=text))
    return sorted(out, key=lambda x: x["name"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--txt", required=True)
    ap.add_argument("--csv", default=None)
    ap.add_argument("--pyi-workdir", default=None,
                    help="PyInstaller work folder (build/evaq): list only Python packages really in the build")
    args = ap.parse_args()

    rows = []
    blocks = []
    dists = (python_bundled(Path(args.pyi_workdir)) if args.pyi_workdir
             else python_closure(ROOT / "backend" / "requirements.txt"))
    for dist in dists:
        name, ver = dist.metadata["Name"], dist.version
        lic = python_licence(dist)
        rows.append(dict(component=name, version=ver, licence=lic, kind="python package", where="_internal/",
                         flag="REVIEW" if COPYLEFT.search(lic) or lic == "UNKNOWN" else "", note=""))
        blocks.append((f"{name} {ver} (Python) - {lic}", python_licence_text(dist)))
    fe = ROOT / "frontend"
    if (fe / "node_modules").is_dir():
        for p in npm_closure(fe):
            rows.append(dict(component=p["name"], version=p["version"], licence=p["license"], kind="npm package (screens)",
                             where="frontend_dist/", flag="REVIEW" if COPYLEFT.search(p["license"]) else "", note=""))
            blocks.append((f"{p['name']} {p['version']} (JavaScript) - {p['license']}", p["text"]))
    else:
        print("warning: frontend/node_modules missing - screens' packages not listed", file=sys.stderr)
    for name, ver, lic, where, note in NATIVE:
        rows.append(dict(component=name, version=ver, licence=lic, kind="native library", where=where,
                         flag="REVIEW" if COPYLEFT.search(lic) or "Microsoft Software License" in lic else "",
                         note=note))
        text = f"Carried inside: {where}. {note}".strip()
        if name.startswith("Microsoft Edge WebView2 SDK"):
            sdk = Path(__file__).with_name("WEBVIEW2-SDK-LICENSE.txt")
            if sdk.is_file():
                text += "\n\n" + sdk.read_text(encoding="utf-8")
        blocks.append((f"{name} ({ver}) - {lic}", text))

    with open(args.txt, "w", encoding="utf-8") as f:
        f.write("EVAQ - third-party software notices\n" + "=" * 40 + "\n\n"
                "EVAQ includes the third-party software listed below. Each item is the property of its\n"
                "authors and is used under the licence named. Licence texts follow where the package\n"
                "ships one.\n\n")
        for title, _ in blocks:
            f.write(f"* {title}\n")
        for title, text in blocks:
            f.write("\n\n" + "#" * 78 + f"\n# {title}\n" + "#" * 78 + "\n\n" + (text.strip() or "(no licence file shipped)") + "\n")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["component", "version", "licence", "kind", "where", "flag", "note"])
            w.writeheader()
            w.writerows(rows)
    flagged = [r for r in rows if r["flag"]]
    print(f"{len(rows)} components listed, {len(flagged)} to review:")
    for r in flagged:
        print(f"  - {r['component']} {r['version']}: {r['licence']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
