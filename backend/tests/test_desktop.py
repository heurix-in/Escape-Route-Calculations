"""Desktop launcher (evaq.desktop) helpers used by the Windows .exe."""
import json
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
