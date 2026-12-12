"""EVAQ desktop launcher (used by the Windows .exe, works from source on any OS).

Starts the EVAQ server on this computer only (127.0.0.1, a free port), keeps the user's projects in a
per-user folder and shows EVAQ in its own program window. The window is drawn by Microsoft Edge WebView2
through pywebview, so the screens, file uploads, report downloads (with a Save As box), the 3D view and
its video recording all work inside it. Closing the window stops EVAQ.

    python -m evaq.desktop                 # normal start: EVAQ in its own window
    python -m evaq.desktop --browser       # fallback: open EVAQ in the default web browser instead
    python -m evaq.desktop --no-browser    # server only, no window (used by the build smoke test)
    python -m evaq.desktop --port 8765 --data-dir D:\\EVAQ-data

If the window cannot be shown (pywebview missing, or on Windows the WebView2 Runtime or .NET 4.6.2
missing) EVAQ opens in the web browser instead and says why. EVAQ_BROWSER=1 forces the browser.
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
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

APP_NAME = "EVAQ"
WINDOW_TITLE = "EVAQ - Escape Route & Evacuation Time Analysis"
MIN_SIZE = (1024, 640)
DEFAULT_SIZE = (1440, 900)
WEBVIEW2_DOWNLOAD = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
LOG = logging.getLogger("evaq.desktop")

# Registry keys under which Microsoft Edge WebView2 records its version ("pv"): the Evergreen Runtime
# first, then the Beta, Dev and Canary channels, which also serve as a runtime.
WEBVIEW2_CLIENTS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
    "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",
    "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",
)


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


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def health(url: str, timeout: float = 1.5) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return data if data.get("status") == "ok" else None
    except Exception:
        return None


def read_marker(marker: Path) -> Optional[dict]:
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("url") else None
    except Exception:
        return None


def running_instance(marker: Path) -> Optional[str]:
    """URL of an EVAQ already running for this user, if its marker file points at a live server."""
    data = read_marker(marker)
    if not data:
        return None
    return data["url"] if health(data["url"]) else None


# ---------------------------------------------------------------------------
# Can EVAQ show its own window here?
# ---------------------------------------------------------------------------

def webview2_version() -> Optional[str]:
    """Installed Microsoft Edge WebView2 Runtime version (Windows only), or None."""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return None
    places = []
    for key in WEBVIEW2_CLIENTS:
        places += [
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{key}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{key}"),
            (winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{key}"),
        ]
    for root, path in places:
        try:
            with winreg.OpenKey(root, path) as k:
                pv, _ = winreg.QueryValueEx(k, "pv")
        except OSError:
            continue
        if valid_runtime_version(str(pv)):
            return str(pv)
    return None


def valid_runtime_version(pv: Optional[str]) -> bool:
    """WebView2 leaves "0.0.0.0" (or nothing) behind when the runtime was removed."""
    if not pv:
        return False
    parts = [p for p in str(pv).strip().split(".") if p]
    return bool(parts) and all(p.isdigit() for p in parts) and any(int(p) for p in parts)


def dotnet_release() -> Optional[int]:
    """.NET Framework 4.x release number (Windows only). pywebview's Windows backend needs 4.6.2+."""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as k:
            return int(winreg.QueryValueEx(k, "Release")[0])
    except Exception:
        return None


def window_support(is_windows: Optional[bool] = None, has_pywebview: Optional[bool] = None,
                   webview2: Optional[str] = "probe", dotnet: Optional[int] = -1) -> tuple[bool, str]:
    """(True, "") if EVAQ can show its own window, else (False, reason for the user).
    The keyword arguments exist for tests; by default everything is probed on this PC."""
    if is_windows is None:
        is_windows = os.name == "nt"
    if has_pywebview is None:
        try:
            import webview  # noqa: F401
            has_pywebview = True
        except Exception:
            has_pywebview = False
    if not has_pywebview:
        return False, "the window component (pywebview) is not part of this EVAQ copy"
    if not is_windows:
        return True, ""
    if dotnet == -1:
        dotnet = dotnet_release()
    if dotnet is not None and dotnet < 394802:
        return False, ".NET Framework 4.6.2 or newer is not installed on this PC"
    if webview2 == "probe":
        webview2 = webview2_version()
    if not webview2:
        return False, "Microsoft Edge WebView2 Runtime is not installed on this PC"
    return True, ""


def choose_mode(no_browser: bool, browser: bool, env: Optional[dict] = None) -> str:
    """'server' (no window, no browser), 'browser' or 'window' (EVAQ's own window, the default)."""
    env = os.environ if env is None else env
    if no_browser:
        return "server"
    if browser or str(env.get("EVAQ_BROWSER", "")).strip().lower() in ("1", "true", "yes"):
        return "browser"
    return "window"


# ---------------------------------------------------------------------------
# Messages to the user (no console in the Windows build)
# ---------------------------------------------------------------------------

MB_OK, MB_ICONINFORMATION, MB_ICONWARNING, MB_SETFOREGROUND, MB_TOPMOST = 0x0, 0x40, 0x30, 0x10000, 0x40000


def message(title: str, text: str, warning: bool = False) -> None:
    """Show a message box on Windows (blocks until closed); print it elsewhere."""
    if os.name == "nt":
        try:
            import ctypes

            flags = MB_OK | (MB_ICONWARNING if warning else MB_ICONINFORMATION) | MB_SETFOREGROUND | MB_TOPMOST
            ctypes.windll.user32.MessageBoxW(None, text, title, flags)
            return
        except Exception:  # pragma: no cover
            pass
    print(f"{title}\n{text}", flush=True)


def has_console() -> bool:
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.kernel32.GetConsoleWindow())
        except Exception:  # pragma: no cover
            return False
    return bool(sys.stdin and sys.stdin.isatty())


def focus_existing_window(title: str = WINDOW_TITLE) -> bool:
    """Bring an open EVAQ window to the front (Windows). True if one was found."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:  # pragma: no cover
        return False


# ---------------------------------------------------------------------------
# Window size memory
# ---------------------------------------------------------------------------

@dataclass
class WindowState:
    width: int = DEFAULT_SIZE[0]
    height: int = DEFAULT_SIZE[1]
    maximized: bool = True     # first start: fill the screen

    @classmethod
    def load(cls, path: Path) -> "WindowState":
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            w, h = int(d.get("width", DEFAULT_SIZE[0])), int(d.get("height", DEFAULT_SIZE[1]))
            return cls(width=max(MIN_SIZE[0], min(w, 7680)), height=max(MIN_SIZE[1], min(h, 4320)),
                       maximized=bool(d.get("maximized", False)))
        except Exception:
            return cls()

    def save(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(self)), encoding="utf-8")
        except OSError:
            LOG.warning("could not save the window size to %s", path)


# ---------------------------------------------------------------------------
# Links that leave EVAQ open in the system browser
# ---------------------------------------------------------------------------

def is_external_url(href: str, app_url: str) -> bool:
    """True for http(s)/mailto links that point anywhere other than this EVAQ server."""
    try:
        u = urllib.parse.urlsplit(str(href))
        a = urllib.parse.urlsplit(app_url)
    except ValueError:
        return False
    if u.scheme == "mailto":
        return True
    if u.scheme not in ("http", "https") or not u.netloc:
        return False
    return (u.scheme, u.hostname, u.port) != (a.scheme, a.hostname, a.port)


# Runs in every page the window loads: a click on a link to another site opens the system browser
# instead of leaving EVAQ. Links with target=_blank are already sent to the browser by pywebview.
LINK_GUARD_JS = r"""
(function () {
  if (window.__evaqLinkGuard) return;
  window.__evaqLinkGuard = true;
  document.addEventListener('click', function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a || a.hasAttribute('download')) return;
    var u;
    try { u = new URL(a.getAttribute('href'), location.href); } catch (_) { return; }
    var outside = u.protocol === 'mailto:' ||
      ((u.protocol === 'http:' || u.protocol === 'https:') && u.origin !== location.origin);
    if (!outside) return;
    e.preventDefault();
    e.stopPropagation();
    if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external) {
      window.pywebview.api.open_external(u.href);
    }
  }, true);
})();
"""


class DesktopApi:
    """The only Python functions the EVAQ pages can call in the desktop window."""

    def __init__(self, app_url: str, opener: Callable[[str], object] = webbrowser.open):
        self._app_url = app_url
        self._opener = opener

    def open_external(self, href: str) -> bool:
        if not isinstance(href, str) or len(href) > 4000 or not is_external_url(href, self._app_url):
            return False
        self._opener(href)
        return True


# ---------------------------------------------------------------------------
# Server in a background thread
# ---------------------------------------------------------------------------

class ServerThread:
    def __init__(self, app, port: int):
        import uvicorn

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", access_log=False,
                                lifespan="off", log_config=None)
        self.server = uvicorn.Server(config)
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.server.run, name="evaq-server", daemon=True)

    def start(self) -> "ServerThread":
        self.thread.start()
        return self

    def wait_ready(self, timeout: float = 90.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if not self.thread.is_alive():
                return False
            if health(self.url, timeout=1.0):
                return True
            time.sleep(0.3)
        return False

    def stop(self, timeout: float = 15.0) -> bool:
        self.server.should_exit = True
        self.thread.join(timeout)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(5)
        return not self.thread.is_alive()


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------

def run_window(url: str, ui_dir: Path, self_test_dir: Optional[Path] = None, server: Optional[ServerThread] = None):
    """Show EVAQ in its own window and return when the user closes it."""
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True                # reports: Save As box, then saved
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # target=_blank / window.open -> browser
    if self_test_dir is not None:
        _self_test_downloads(self_test_dir / "downloads")
    _allow_repeated_downloads(url)

    state_file = ui_dir / "window.json"
    state = WindowState.load(state_file)
    if self_test_dir is not None:
        state = WindowState(maximized=False)
    api = DesktopApi(url)
    window = webview.create_window(
        WINDOW_TITLE, url, js_api=api, width=state.width, height=state.height, min_size=MIN_SIZE,
        maximized=state.maximized, text_select=True, background_color="#FFFFFF")

    def on_loaded(*_):
        try:
            window.evaluate_js(LINK_GUARD_JS)
        except Exception:  # pragma: no cover
            LOG.exception("could not add the link guard")

    def on_resized(*args):
        if not state.maximized and len(args) >= 2:
            try:
                w, h = int(args[0]), int(args[1])
                if w >= MIN_SIZE[0] and h >= MIN_SIZE[1]:
                    state.width, state.height = w, h
            except (TypeError, ValueError):
                pass

    def on_maximized(*_):
        state.maximized = True

    def on_restored(*_):
        state.maximized = False

    def on_closing(*_):
        if self_test_dir is None:
            state.save(state_file)

    window.events.loaded += on_loaded
    window.events.resized += on_resized
    window.events.maximized += on_maximized
    window.events.restored += on_restored
    window.events.closing += on_closing

    start_kwargs = dict(private_mode=False, storage_path=str(ui_dir / "webview"), debug=False)
    if self_test_dir is not None:
        webview.start(_self_test, (window, url, self_test_dir, server), **start_kwargs)
    else:
        webview.start(**start_kwargs)


# ---------------------------------------------------------------------------
# Self-test of the window (build checks only; hidden option --self-test DIR)
# ---------------------------------------------------------------------------

def _allow_repeated_downloads(app_url: str) -> None:
    """Let EVAQ's own pages save several files in a row without WebView2 asking each time.

    Chromium asks before a page starts a second download on its own (for example the 3D view saving a
    recorded video after the recording ends). For EVAQ's own address that question only gets in the way;
    every download still goes through the Save As box. Other addresses keep WebView2's default.
    """
    try:
        from webview.platforms import edgechromium
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionKind, CoreWebView2PermissionState
    except Exception:  # not the Windows WebView2 backend
        return
    if getattr(edgechromium.EdgeChrome, "_evaq_permissions", False):
        return
    original = edgechromium.EdgeChrome.on_webview_ready

    def on_permission(sender, args):
        try:
            if (args.PermissionKind == CoreWebView2PermissionKind.MultipleAutomaticDownloads
                    and str(args.Uri).replace("blob:", "", 1).startswith(app_url)):
                args.State = CoreWebView2PermissionState.Allow
        except Exception:  # pragma: no cover
            LOG.exception("permission request not handled")

    def on_webview_ready(self, sender, args):
        original(self, sender, args)
        try:
            if args.IsSuccess:
                sender.CoreWebView2.PermissionRequested += on_permission
        except Exception:  # pragma: no cover
            LOG.exception("could not add the download permission handler")

    edgechromium.EdgeChrome.on_webview_ready = on_webview_ready
    edgechromium.EdgeChrome._evaq_permissions = True


def _self_test_downloads(folder: Path) -> None:
    """In the self-test, save downloads straight into a folder instead of asking with a Save As box."""
    folder.mkdir(parents=True, exist_ok=True)
    try:
        from webview.platforms import edgechromium
    except Exception:  # not the Windows WebView2 backend: the self-test reports downloads as not checked
        return

    def auto_save(self, sender, args):
        name = os.path.basename(str(args.ResultFilePath)) or "download.bin"
        args.ResultFilePath = str(folder / name)

    edgechromium.EdgeChrome.on_download_starting = auto_save


def _js(window, expr: str, timeout: float = 20.0):
    """window.evaluate_js with a time limit (pywebview itself can wait forever for an answer)."""
    box: dict = {}

    def run():
        try:
            box["value"] = window.evaluate_js(expr)
        except Exception as e:
            box["error"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise TimeoutError(f"no answer from the page within {timeout:.0f} s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _wait_js(window, expr: str, timeout: float, step: float = 0.5, diag: Optional[dict] = None, key: str = ""):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = _js(window, expr, min(20.0, max(1.0, end - time.time())))
            if last:
                return last
        except Exception as e:  # page still loading
            last = repr(e)
        time.sleep(step)
    if diag is not None and key:
        diag[key] = str(last)[:300]
    return None


def _safe_js(window, expr: str):
    try:
        return _js(window, expr, 10)
    except Exception as e:
        return repr(e)


def _wait_file(folder: Path, name_part: str, magic: bytes, timeout: float) -> Optional[Path]:
    end = time.time() + timeout
    while time.time() < end:
        for f in folder.glob(f"*{name_part}*"):
            if f.suffix.lower() in (".crdownload", ".tmp", ".partial"):
                continue
            try:
                if f.stat().st_size > 0 and f.read_bytes()[:len(magic)] == magic:
                    return f
            except OSError:
                pass
        time.sleep(0.5)
    return None


def _self_test(window, url: str, out: Path, server: Optional[ServerThread]):
    res: dict = dict(url=url, checks={}, info={})
    chk = res["checks"]
    try:
        import webview

        res["info"]["renderer"] = getattr(webview, "renderer", None) or ""
        res["info"]["webview2"] = webview2_version()
        diag = res["info"]
        chk["window_shown"] = bool(window.events.loaded.wait(90))
        chk["page_rendered"] = bool(_wait_js(
            window, "(function(){var r=document.getElementById('root');"
                    "return !!(r && r.children.length && document.body.innerText.indexOf('EVAQ')>=0);})()", 60,
            diag=diag, key="page_rendered_last"))
        diag["user_agent"] = _js(window, "navigator.userAgent")
        chk["js_bridge"] = bool(_wait_js(window, "!!(window.pywebview && window.pywebview.api && "
                                                 "window.pywebview.api.open_external)", 30, diag=diag, key="js_bridge_last"))
        chk["link_guard"] = bool(_wait_js(window, "window.__evaqLinkGuard === true", 15, diag=diag, key="link_guard_last"))
        chk["webgl"] = bool(_js(
            window, "(function(){var c=document.createElement('canvas');"
                    "return !!(c.getContext('webgl2')||c.getContext('webgl'));})()"))
        chk["video_recording"] = bool(_js(
            window, "typeof MediaRecorder!=='undefined' && (MediaRecorder.isTypeSupported('video/webm;codecs=vp9')||"
                    "MediaRecorder.isTypeSupported('video/webm'))"))
        chk["file_picker_input"] = bool(_js(
            window, "(function(){var i=document.createElement('input');i.type='file';return i.type==='file' && 'files' in i;})()"))

        # Demo project, opened in the 3D view
        req = urllib.request.Request(url + "/api/demo", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            demo = json.loads(r.read().decode("utf-8"))
        pid, run_id, did = demo["project"]["id"], demo["run_id"], demo["drawings"]["A"]
        _js(window, "localStorage.setItem('evaq.ctx', JSON.stringify(%s))" % json.dumps(dict(pid=pid, did=did)))
        window.load_url(url + "/view3d")
        window.events.loaded.wait(60)
        chk["view3d_canvas"] = bool(_wait_js(
            window, "(function(){var c=document.querySelector('canvas');if(!c)return false;"
                    "return c.width>0 && c.height>0;})()", 90, diag=diag, key="view3d_last"))
        diag["view3d_page"] = str(_safe_js(window, "location.pathname + ' | canvases: ' + "
                                                   "document.querySelectorAll('canvas').length"))
        link_guard_again = _wait_js(window, "window.__evaqLinkGuard === true", 15)
        chk["link_guard_after_reload"] = bool(link_guard_again)

        # Reports downloaded from inside the window, as a user's clicks on the Reports page would
        dl = out / "downloads"
        click = ("(function(h,n){var a=document.createElement('a');a.href=h;if(n)a.download=n;"
                 "document.body.appendChild(a);a.click();a.remove();return true;})(%s,%s)")
        for kind, magic in (("pdf", b"%PDF"), ("docx", b"PK"), ("xlsx", b"PK")):
            href = f"/api/projects/{pid}/reports/{kind}?run_id={run_id}"
            _js(window, click % (json.dumps(href), "null"))
            f = _wait_file(dl, f".{kind}", magic, 120)
            chk[f"download_{kind}"] = bool(f)
            if f:
                diag[f"download_{kind}"] = f"{f.name} ({f.stat().st_size} bytes)"
        _js(window,
            "(function(){var b=new Blob(['EVAQ blob download'],{type:'text/plain'});var u=URL.createObjectURL(b);"
            "var a=document.createElement('a');a.href=u;a.download='evaq-blob-test.txt';document.body.appendChild(a);"
            "a.click();a.remove();return true;})()")
        chk["download_blob"] = bool(_wait_file(dl, "evaq-blob-test", b"EVAQ blob download", 60))
        time.sleep(3)
        _screenshot(window, out / "window.png", res)
    except Exception as e:
        res["error"] = repr(e)
        LOG.exception("window self-test failed")
    finally:
        res["passed"] = bool(chk) and all(chk.values()) and "error" not in res
        (out / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        window.destroy()


def _screenshot(window, path: Path, res: dict) -> None:
    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        img.save(path)
        small = img.copy()
        small.thumbnail((800, 500))
        small.convert("RGB").save(path.with_name("window-small.jpg"), quality=70)
        res["info"]["screenshot"] = f"{img.width}x{img.height}"
    except Exception as e:
        res["info"]["screenshot"] = f"not taken: {e!r}"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="EVAQ", description="EVAQ escape route and evacuation time analysis")
    p.add_argument("--port", type=int, default=int(os.environ.get("EVAQ_PORT", 0) or 0),
                   help="port on 127.0.0.1 (default: 8000 or the next free one)")
    p.add_argument("--data-dir", default=None, help="folder for projects and settings")
    p.add_argument("--browser", action="store_true", help="open EVAQ in the web browser instead of its own window")
    p.add_argument("--no-browser", action="store_true", help="start the server only: no window, no browser")
    p.add_argument("--new-instance", action="store_true", help="start even if EVAQ is already running")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    p.add_argument("--self-test", default=None, help=argparse.SUPPRESS)
    return p.parse_args(argv)


def _setup_logging(log_file: Path) -> None:
    handlers: list[logging.Handler] = []
    if sys.stdout is not None:          # None in the windowed .exe when nothing captures its output
        handlers.append(logging.StreamHandler(sys.stdout))
    try:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers or [logging.NullHandler()], force=True)


def main(argv=None) -> int:
    from . import APP_VERSION, ENGINE_VERSION

    args = parse_args(argv)
    if args.version:
        print(f"EVAQ {APP_VERSION} (engine {ENGINE_VERSION})")
        return 0

    self_test_dir = Path(args.self_test).resolve() if args.self_test else None
    mode = "window" if self_test_dir else choose_mode(args.no_browser, args.browser)

    data_dir = Path(args.data_dir or os.environ.get("EVAQ_DATA_DIR") or default_data_dir() / "data").resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["EVAQ_DATA_DIR"] = str(data_dir)
    os.environ.setdefault("EVAQ_FRONTEND_DIST", str(default_frontend_dist()))
    ui_dir = data_dir.parent if args.data_dir is None else data_dir   # window size, WebView2 profile, log
    if self_test_dir:
        self_test_dir.mkdir(parents=True, exist_ok=True)
        ui_dir = self_test_dir

    _setup_logging(ui_dir / "evaq.log")

    marker = data_dir / "running.json"
    if not args.new_instance and not self_test_dir:
        url = running_instance(marker)
        if url:
            info = read_marker(marker) or {}
            if mode == "server":
                print(f"EVAQ is already running at {url}.")
            elif info.get("mode") == "window" and focus_existing_window():
                pass
            elif info.get("mode") == "window":
                message(APP_NAME, "EVAQ is already open. Look for the EVAQ window on the taskbar.")
            else:
                webbrowser.open(url)
            return 0

    fallback_reason = ""
    if mode == "window":
        ok, fallback_reason = window_support()
        if not ok:
            if self_test_dir:
                (self_test_dir / "result.json").write_text(json.dumps(
                    dict(passed=False, error=f"no window: {fallback_reason}", info=dict(webview2=webview2_version()))),
                    encoding="utf-8")
                return 2
            LOG.warning("EVAQ window not available: %s", fallback_reason)
            mode = "browser"

    tools = find_optional_tools()
    port = args.port or free_port(8000)
    url = f"http://127.0.0.1:{port}"

    print("=" * 64)
    print(f" EVAQ {APP_VERSION} - escape route and evacuation time analysis")
    print(f" Address : {url}")
    print(f" Data    : {data_dir}")
    print(f" Shown in: {dict(window='its own window', browser='the web browser', server='nothing (server only)')[mode]}")
    print(f" OCR     : {'Tesseract found' if tools['tesseract'] else 'off (install Tesseract OCR to read scanned text)'}")
    print(f" Video   : {'ffmpeg found' if tools['ffmpeg'] else 'server export off (use Record WebM in the 3D view)'}")
    print("=" * 64, flush=True)

    # Import the app only now, so it picks up the folders set above.
    from .main import app

    server = ServerThread(app, port)
    if mode == "server":
        return _serve_in_foreground(server, marker, APP_VERSION)

    server.start()
    code = 0
    try:
        if not server.wait_ready():
            LOG.error("EVAQ did not start at %s", url)
            message(APP_NAME, f"EVAQ could not start. Details are in {ui_dir / 'evaq.log'}", warning=True)
            return 1
        _write_marker(marker, url, mode, APP_VERSION)
        LOG.info("EVAQ is ready at %s (%s)", url, mode)
        if mode == "window":
            try:
                run_window(url, ui_dir, self_test_dir, server)
            except Exception as e:
                if self_test_dir:
                    LOG.exception("the EVAQ window failed to open")
                    (self_test_dir / "result.json").write_text(json.dumps(dict(
                        url=url, passed=False, checks={}, error=f"window failed to open: {e!r}"), indent=2),
                        encoding="utf-8")
                    raise _SelfTestDone() from e
                LOG.exception("the EVAQ window failed; using the web browser instead")
                fallback_reason = f"the EVAQ window could not open ({e.__class__.__name__})"
                _write_marker(marker, url, "browser", APP_VERSION)
                mode = "browser"
        if mode == "browser":
            _browser_mode(url, fallback_reason, server)
    except (KeyboardInterrupt, _SelfTestDone):
        pass
    finally:
        stopped = server.stop()
        LOG.info("EVAQ stopped (server thread ended: %s)", stopped)
        _remove_marker(marker, url)
        print("EVAQ stopped.", flush=True)
    if self_test_dir:
        try:
            res = json.loads((self_test_dir / "result.json").read_text(encoding="utf-8"))
        except Exception:
            return 3
        res["server_stopped"] = not port_in_use(port)
        (self_test_dir / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        code = 0 if res.get("passed") and res["server_stopped"] else 1
    return code


class _SelfTestDone(Exception):
    """Ends a --self-test run early; result.json already says why."""


def safe_main(argv=None) -> int:
    """Entry point for the windowed .exe: an unexpected error is logged and shown in EVAQ's own words.

    PyInstaller's windowed build would otherwise show its own "Unhandled exception" box, which also
    blocks the automatic self-test until someone clicks it.
    """
    try:
        return main(argv)
    except SystemExit:
        raise
    except Exception as e:
        LOG.exception("EVAQ stopped because of an error")
        if "--self-test" not in (sys.argv[1:] if argv is None else argv):
            message(APP_NAME, f"EVAQ stopped because of an error: {e.__class__.__name__}: {e}\n\n"
                              f"Details are in {default_data_dir() / 'evaq.log'}", warning=True)
        return 4


def _browser_mode(url: str, reason: str, server: ServerThread) -> None:
    webbrowser.open(url)
    text = f"EVAQ is open in your web browser at {url}."
    if reason:
        text = (f"EVAQ opened in your web browser because {reason}.\n\n"
                f"To use EVAQ in its own window, install the Microsoft Edge WebView2 Runtime "
                f"(free from Microsoft: {WEBVIEW2_DOWNLOAD}) and start EVAQ again.\n\n" + text)
    if has_console() or os.name != "nt":
        print(text + "\nPress Ctrl+C here to stop EVAQ.", flush=True)
        while server.thread.is_alive():
            server.thread.join(0.5)
    else:
        message(APP_NAME, text + "\n\nEVAQ keeps running while this box is open. Click OK to stop EVAQ.",
                warning=bool(reason))


def _serve_in_foreground(server: ServerThread, marker: Path, version: str) -> int:
    def _mark_when_ready():
        if server.wait_ready():
            _write_marker(marker, server.url, "server", version)
            LOG.info("EVAQ is ready at %s", server.url)

    threading.Thread(target=_mark_when_ready, daemon=True).start()
    try:
        server.server.run()
    except KeyboardInterrupt:
        pass
    finally:
        _remove_marker(marker, server.url)
        print("EVAQ stopped.", flush=True)
    return 0


def _write_marker(marker: Path, url: str, mode: str, version: str) -> None:
    try:
        marker.write_text(json.dumps(dict(url=url, pid=os.getpid(), version=version, mode=mode)), encoding="utf-8")
    except OSError:
        LOG.warning("could not write %s", marker)


def _remove_marker(marker: Path, url: str) -> None:
    try:
        data = read_marker(marker)
        if data is None or data.get("url") == url:
            marker.unlink(missing_ok=True)
    except OSError:
        pass


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    sys.exit(main())
