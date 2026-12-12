"""EVAQ desktop launcher (used by the Windows .exe, works on any OS).

Starts the EVAQ server on this computer only (127.0.0.1, a free port), keeps the
user's projects in a per-user folder and opens EVAQ in the default web browser.
Closing the console window, or pressing Ctrl+C in it, stops EVAQ.

    python -m evaq.desktop                 # normal start
    python -m evaq.desktop --no-browser    # server only (used by the build smoke test)
    python -m evaq.desktop --port 8765 --data-dir D:\\EVAQ-data

Environment variables still win: EVAQ_DATA_DIR, EVAQ_FRONTEND_DIST, EVAQ_AUTH, ...
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

APP_NAME = "EVAQ"
LOG = logging.getLogger("evaq.desktop")


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """Folder holding the bundled files (PyInstaller) or the repository root (source run)."""
    if frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[2]


def default_frontend_dist() -> Path:
    if frozen():
        return bundle_dir() / "frontend_dist"
    return bundle_dir() / "frontend" / "dist"


def default_data_dir() -> Path:
    """Per-user data folder: %LOCALAPPDATA%\\EVAQ on Windows, ~/Library/Application Support/EVAQ on
    macOS, $XDG_DATA_HOME/evaq (or ~/.local/share/evaq) elsewhere."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "evaq"


# ---------------------------------------------------------------------------
# Optional external programs (not bundled): Tesseract OCR and ffmpeg
# ---------------------------------------------------------------------------

_TESSERACT_GUESSES = [
    r"C:\Program Files\Tesseract-OCR",
    r"C:\Program Files (x86)\Tesseract-OCR",
]


def find_optional_tools() -> dict:
    """Put a user-installed Tesseract on PATH if it sits in its usual Windows folder, and report
    which optional programs EVAQ can use. Nothing is downloaded or installed."""
    if shutil.which("tesseract") is None and os.name == "nt":
        guesses = list(_TESSERACT_GUESSES)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            guesses.append(str(Path(local) / "Programs" / "Tesseract-OCR"))
        for g in guesses:
            if (Path(g) / "tesseract.exe").is_file():
                os.environ["PATH"] = g + os.pathsep + os.environ.get("PATH", "")
                break
    return dict(tesseract=shutil.which("tesseract"), ffmpeg=shutil.which("ffmpeg"))


# ---------------------------------------------------------------------------
# Ports and the "already running" marker
# ---------------------------------------------------------------------------

def free_port(preferred: int = 8000) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def health(url: str, timeout: float = 1.5) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return data if data.get("status") == "ok" else None
    except Exception:
        return None


def running_instance(marker: Path) -> Optional[str]:
    """URL of an EVAQ already running for this user, if its marker file points at a live server."""
    try:
        url = json.loads(marker.read_text(encoding="utf-8"))["url"]
    except Exception:
        return None
    return url if health(url) else None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="EVAQ", description="EVAQ escape route and evacuation time analysis")
    p.add_argument("--port", type=int, default=int(os.environ.get("EVAQ_PORT", 0) or 0),
                   help="port on 127.0.0.1 (default: 8000 or the next free one)")
    p.add_argument("--data-dir", default=None, help="folder for projects and settings")
    p.add_argument("--no-browser", action="store_true", help="do not open the web browser")
    p.add_argument("--new-instance", action="store_true", help="start even if EVAQ is already running")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    return p.parse_args(argv)


def main(argv=None) -> int:
    from . import APP_VERSION, ENGINE_VERSION

    args = parse_args(argv)
    if args.version:
        print(f"EVAQ {APP_VERSION} (engine {ENGINE_VERSION})")
        return 0

    data_dir = Path(args.data_dir or os.environ.get("EVAQ_DATA_DIR") or default_data_dir() / "data").resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["EVAQ_DATA_DIR"] = str(data_dir)
    os.environ.setdefault("EVAQ_FRONTEND_DIST", str(default_frontend_dist()))

    log_file = data_dir.parent / "evaq.log" if args.data_dir is None else data_dir / "evaq.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")])

    marker = data_dir / "running.json"
    if not args.new_instance:
        url = running_instance(marker)
        if url:
            print(f"EVAQ is already running at {url} - opening it in your browser.")
            if not args.no_browser:
                webbrowser.open(url)
            return 0

    tools = find_optional_tools()
    port = args.port or free_port(8000)
    url = f"http://127.0.0.1:{port}"

    print("=" * 64)
    print(f" EVAQ {APP_VERSION} - escape route and evacuation time analysis")
    print(f" Address : {url}")
    print(f" Data    : {data_dir}")
    print(f" OCR     : {'Tesseract found' if tools['tesseract'] else 'off (install Tesseract OCR to read scanned text)'}")
    print(f" Video   : {'ffmpeg found' if tools['ffmpeg'] else 'server export off (use Record WebM in the 3D view)'}")
    print(" Close this window, or press Ctrl+C, to stop EVAQ.")
    print("=" * 64, flush=True)

    # Import the app only now, so it picks up the folders set above.
    import uvicorn
    from .main import app

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", access_log=False, lifespan="off",
                            log_config=None)
    server = uvicorn.Server(config)

    def _open_when_ready():
        for _ in range(120):
            if server.should_exit:
                return
            if health(url, timeout=1.0):
                marker.write_text(json.dumps(dict(url=url, pid=os.getpid(), version=APP_VERSION)), encoding="utf-8")
                LOG.info("EVAQ is ready at %s", url)
                if not args.no_browser:
                    webbrowser.open(url)
                return
            time.sleep(0.5)
        LOG.error("EVAQ did not answer at %s within 60 s", url)

    threading.Thread(target=_open_when_ready, daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if running_instance(marker) is None:
                marker.unlink(missing_ok=True)
        except OSError:
            pass
        print("EVAQ stopped.", flush=True)
    return 0


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
