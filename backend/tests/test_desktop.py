"""Desktop launcher (evaq.desktop) helpers used by the Windows .exe."""
import json
import time
import socket

from evaq import APP_VERSION, desktop


def test_version_string():
    assert APP_VERSION.count(".") >= 2


def test_free_port_skips_a_busy_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        busy = s.getsockname()[1]
        assert desktop.free_port(busy) != busy


def test_default_folders(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    d = desktop.default_data_dir()
    assert d.name.lower() == "evaq"
    if desktop.os.name == "nt":
        assert d == tmp_path / "EVAQ"
    assert desktop.default_frontend_dist().name == "dist"


def test_stale_marker_is_not_a_running_instance(tmp_path):
    marker = tmp_path / "running.json"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    marker.write_text(json.dumps(dict(url=f"http://127.0.0.1:{port}")))
    assert desktop.running_instance(marker) is None
    assert desktop.running_instance(tmp_path / "missing.json") is None


def test_version_flag(capsys):
    assert desktop.main(["--version"]) == 0
    assert APP_VERSION in capsys.readouterr().out


# ---------------------------------------------------------------------------
# EVAQ in its own window (1.0.1)
# ---------------------------------------------------------------------------
import threading  # noqa: E402
import urllib.request  # noqa: E402

import pytest  # noqa: E402


def test_mode_choice():
    assert desktop.choose_mode(False, False, env={}) == "window"
    assert desktop.choose_mode(False, True, env={}) == "browser"
    assert desktop.choose_mode(False, False, env={"EVAQ_BROWSER": "1"}) == "browser"
    assert desktop.choose_mode(True, False, env={"EVAQ_BROWSER": "1"}) == "server"


def test_window_support_reasons():
    ok, why = desktop.window_support(is_windows=True, has_pywebview=True, webview2="131.0.2903.70", dotnet=533320)
    assert ok and why == ""
    ok, why = desktop.window_support(is_windows=True, has_pywebview=True, webview2=None, dotnet=533320)
    assert not ok and "WebView2" in why
    ok, why = desktop.window_support(is_windows=True, has_pywebview=True, webview2="131.0", dotnet=378389)
    assert not ok and ".NET" in why
    ok, why = desktop.window_support(is_windows=True, has_pywebview=False)
    assert not ok and "pywebview" in why
    assert desktop.window_support(is_windows=False, has_pywebview=True) == (True, "")


def test_runtime_version_check():
    assert desktop.valid_runtime_version("131.0.2903.70")
    for bad in (None, "", "0.0.0.0", "abc", "..."):
        assert not desktop.valid_runtime_version(bad)


def test_external_links_go_to_the_browser():
    app = "http://127.0.0.1:8000"
    assert desktop.is_external_url("https://www.heurix.in/evaq", app)
    assert desktop.is_external_url("http://127.0.0.1:9000/", app)
    assert desktop.is_external_url("mailto:support@example.com", app)
    assert not desktop.is_external_url("http://127.0.0.1:8000/reports", app)
    assert not desktop.is_external_url("/api/projects/x/reports/pdf", app)
    assert not desktop.is_external_url("javascript:alert(1)", app)
    assert not desktop.is_external_url("file:///C:/Windows/notepad.exe", app)
    opened = []
    api = desktop.DesktopApi(app, opener=opened.append)
    assert api.open_external("https://www.heurix.in") is True
    assert api.open_external("http://127.0.0.1:8000/x") is False
    assert api.open_external("file:///etc/passwd") is False
    assert api.open_external(None) is False
    assert opened == ["https://www.heurix.in"]
    assert [m for m in dir(api) if not m.startswith("_")] == ["open_external"]


def test_window_size_is_remembered(tmp_path):
    f = tmp_path / "window.json"
    first = desktop.WindowState.load(f)
    assert first.maximized and (first.width, first.height) == desktop.DEFAULT_SIZE
    desktop.WindowState(width=1300, height=820, maximized=False).save(f)
    again = desktop.WindowState.load(f)
    assert (again.width, again.height, again.maximized) == (1300, 820, False)
    f.write_text(json.dumps(dict(width=10, height=99999, maximized=False)))
    clamped = desktop.WindowState.load(f)
    assert clamped.width == desktop.MIN_SIZE[0] and clamped.height == 4320
    f.write_text("not json")
    assert desktop.WindowState.load(f) == desktop.WindowState()


def _tiny_app():
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/api/health")
    def _h():
        return {"status": "ok"}

    return app


def test_server_thread_starts_and_stops():
    port = desktop.free_port(18700)
    srv = desktop.ServerThread(_tiny_app(), port).start()
    assert srv.wait_ready(30)
    assert desktop.health(srv.url)["status"] == "ok"
    assert srv.stop(15)
    assert not desktop.port_in_use(port)


@pytest.fixture
def launch(tmp_path, monkeypatch):
    """Run desktop.main() with the window replaced by a stand-in."""
    monkeypatch.setattr(desktop, "find_optional_tools", lambda: dict(tesseract=None, ffmpeg=None))
    calls = {}

    def run(argv, window_ok=(True, ""), window=None):
        monkeypatch.setattr(desktop, "window_support", lambda: window_ok)
        monkeypatch.setattr(desktop, "run_window", window or (lambda *a, **k: None))
        monkeypatch.setattr(desktop, "_browser_mode", lambda url, reason, server: calls.update(browser=(url, reason)))
        return desktop.main(argv + ["--data-dir", str(tmp_path), "--port", str(desktop.free_port(18750))])

    return run, calls, tmp_path


def test_closing_the_window_stops_the_server(launch):
    run, calls, data = launch
    seen = {}

    def fake_window(url, ui_dir, self_test_dir=None, server=None):
        seen["health"] = desktop.health(url)
        seen["marker"] = json.loads((data / "running.json").read_text())
        seen["url"] = url

    assert run([], window=fake_window) == 0
    assert seen["health"]["status"] == "ok"
    assert seen["marker"]["mode"] == "window" and seen["marker"]["url"] == seen["url"]
    port = int(seen["url"].rsplit(":", 1)[1])
    assert not desktop.port_in_use(port), "server still running after the window closed"
    assert not (data / "running.json").exists()
    assert "browser" not in calls


def test_no_webview2_falls_back_to_the_browser(launch):
    run, calls, _ = launch
    assert run([], window_ok=(False, "Microsoft Edge WebView2 Runtime is not installed on this PC")) == 0
    url, reason = calls["browser"]
    assert url.startswith("http://127.0.0.1:") and "WebView2" in reason


def test_window_error_falls_back_to_the_browser(launch):
    run, calls, _ = launch

    def broken(*a, **k):
        raise RuntimeError("no GUI")

    assert run([], window=broken) == 0
    assert "could not open" in calls["browser"][1]


def test_browser_flag(launch):
    run, calls, _ = launch
    assert run(["--browser"]) == 0
    assert calls["browser"][1] == ""


def test_second_start_brings_the_window_forward(tmp_path, monkeypatch):
    port = desktop.free_port(18800)
    srv = desktop.ServerThread(_tiny_app(), port).start()
    try:
        assert srv.wait_ready(30)
        (tmp_path / "running.json").write_text(json.dumps(dict(url=srv.url, mode="window")))
        focused, opened = [], []
        monkeypatch.setattr(desktop, "focus_existing_window", lambda *a: focused.append(1) or True)
        monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
        monkeypatch.setattr(desktop, "run_window", lambda *a, **k: pytest.fail("a second window was opened"))
        assert desktop.main(["--data-dir", str(tmp_path)]) == 0
        assert focused == [1] and opened == []
    finally:
        srv.stop()


def test_self_test_reports_a_window_that_cannot_open(launch):
    run, calls, data = launch
    out = data / "selftest"

    def broken(*a, **k):
        raise FileNotFoundError("Cannot find win-arm64")

    code = run(["--self-test", str(out)], window=broken)
    assert code == 1
    res = json.loads((out / "result.json").read_text())
    assert res["passed"] is False and "win-arm64" in res["error"] and res["server_stopped"] is True
    assert "browser" not in calls


def test_unexpected_error_is_shown_not_raised(monkeypatch):
    shown = []
    monkeypatch.setattr(desktop, "main", lambda argv=None: 1 / 0)
    monkeypatch.setattr(desktop, "message", lambda title, text, warning=False: shown.append(text))
    assert desktop.safe_main([]) == 4
    assert "ZeroDivisionError" in shown[0]
    assert desktop.safe_main(["--self-test", "x"]) == 4 and len(shown) == 1


def test_page_answers_have_a_time_limit():
    class Slow:
        def evaluate_js(self, expr):
            time.sleep(5)

    class Fast:
        def evaluate_js(self, expr):
            return 42

    t0 = time.time()
    with pytest.raises(TimeoutError):
        desktop._js(Slow(), "1", timeout=0.5)
    assert time.time() - t0 < 3
    assert desktop._js(Fast(), "1") == 42
    diag = {}
    assert desktop._wait_js(Slow(), "1", 1.0, step=0.1, diag=diag, key="k") is None
    assert "TimeoutError" in diag["k"]
