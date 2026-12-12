# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the EVAQ desktop build.

Run from the repository root after building the screens (frontend/dist):

    pyinstaller --noconfirm --clean packaging/windows/evaq.spec            # one-folder build -> dist/EVAQ/
    set EVAQ_ONEFILE=1 & pyinstaller --noconfirm packaging/windows/evaq.spec  # single EVAQ.exe -> dist/EVAQ.exe

EVAQ_VERSION (e.g. 1.0.0) sets the version shown in the file's Properties; default is evaq.APP_VERSION.
Tesseract OCR and ffmpeg are NOT bundled: EVAQ uses them only if the user has installed them.
"""
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]          # noqa: F821  (SPECPATH is set by PyInstaller)
BACKEND = ROOT / "backend"
DIST_UI = ROOT / "frontend" / "dist"
HERE = ROOT / "packaging" / "windows"
ONEFILE = os.environ.get("EVAQ_ONEFILE", "") == "1"

if not (DIST_UI / "index.html").is_file():
    raise SystemExit("frontend/dist is missing - run 'npm ci && npm run build' in frontend/ first")

sys.path.insert(0, str(BACKEND))
init_src = (BACKEND / "evaq" / "__init__.py").read_text(encoding="utf-8")
VERSION = os.environ.get("EVAQ_VERSION") or re.search(r'APP_VERSION\s*=\s*"([^"]+)"', init_src).group(1)
nums = [int(x) for x in re.findall(r"\d+", VERSION)[:4]]
nums += [0] * (4 - len(nums))

datas = [(str(DIST_UI), "frontend_dist")]
for extra in ("THIRD-PARTY-LICENSES.txt", "LICENSE.txt"):
    if (HERE / extra).is_file():
        datas.append((str(HERE / extra), "."))
for pkg in ("reportlab", "docx", "openpyxl", "ezdxf", "pypdfium2", "pypdfium2_raw", "skimage", "shapely", "networkx"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

# PDFium's DLL sits inside pypdfium2_raw and is loaded by path, so collect it explicitly
binaries = collect_dynamic_libs("pypdfium2_raw")

# EVAQ's own window: pywebview (its PyInstaller hook brings the WebView2 DLLs) and, on Windows, pythonnet.
try:
    import webview  # noqa: F401
except ImportError:
    raise SystemExit("pywebview is missing - pip install -r packaging/windows/requirements-desktop.txt")
# pywebview picks its backend at run time, so name the Windows one (WinForms + Edge WebView2) here.
window_imports = ["webview", "webview.platforms.winforms", "webview.platforms.edgechromium", "clr", "clr_loader",
                  "pythonnet"] if sys.platform == "win32" else ["webview"]

hiddenimports = collect_submodules("evaq") + collect_submodules("pypdfium2") + collect_submodules("uvicorn") + window_imports + [
    "pypdfium2_raw",
    "multipart", "python_multipart", "h11", "anyio._backends._asyncio",
    "sqlalchemy.dialects.sqlite", "pytesseract", "PIL.Image", "PIL.ImageGrab",
]

excludes = ["tkinter", "matplotlib", "IPython", "pytest", "_pytest", "PyQt5", "PyQt6", "PySide2", "PySide6",
            "notebook", "jupyter", "sphinx"]

a = Analysis(  # noqa: F821
    [str(HERE / "evaq_launcher.py")],
    pathex=[str(BACKEND)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    # python-docx finds its templates through docx/parts/../templates, so keep its .py files on disk too.
    module_collection_mode={"docx": "pyz+py"},
)
# EVAQ never reads or writes video through OpenCV, so leave out OpenCV's FFmpeg plug-in
# (opencv_videoio_ffmpeg*.dll, LGPL, ~25 MB). Server-side video uses a user-installed ffmpeg.exe instead.
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0].lower()]
# pywebview carries files for other systems (Android, 32-bit and ARM Windows): leave them out.
# pywebview looks for all three WebView2Loader folders (win-arm64/x64/x86) at start-up, so they stay.
_other = ("pywebview-android.jar", "webbrowserinterop.x86.dll")
a.datas = [d for d in a.datas if not any(o in d[0].lower().replace("\\", "/") for o in _other)]
a.binaries = [b for b in a.binaries if not any(o in b[0].lower().replace("\\", "/") for o in _other)]

pyz = PYZ(a.pure)  # noqa: F821

version_info = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=tuple(nums), prodvers=tuple(nums)),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "Heurix"),
                StringStruct("FileDescription", "EVAQ - Escape Route & Evacuation Time Analysis"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "EVAQ"),
                StringStruct("LegalCopyright", "Copyright (c) Heurix"),
                StringStruct("OriginalFilename", "EVAQ.exe"),
                StringStruct("ProductName", "EVAQ"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )

# console=False: EVAQ is a window program (no black console window). Its log goes to evaq.log.
common = dict(name="EVAQ", icon=str(HERE / "evaq.ico"), console=False, upx=False, version=version_info,
              debug=False, strip=False, bootloader_ignore_signals=False)

if ONEFILE:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], runtime_tmpdir=None, **common)  # noqa: F821
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **common)  # noqa: F821
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="EVAQ")  # noqa: F821
