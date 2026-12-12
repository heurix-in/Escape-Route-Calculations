"""Smoke test for a packaged EVAQ build (standard library only).

Starts the built program with --no-browser on a spare port and a throw-away data folder, then checks
that the main parts of the bundle work: the server answers, the screens are served, the demo project
reads its PDF drawings and calculates (pypdfium2/PDFium, OpenCV, NumPy/SciPy), the flow simulation runs, the
PDF / Word / Excel reports build (ReportLab, python-docx, openpyxl), a DXF drawing imports (ezdxf),
and the program stops again.

    python packaging/windows/smoke_test.py dist/EVAQ/EVAQ.exe
    python packaging/windows/smoke_test.py dist/EVAQ/EVAQ.exe --window   # EVAQ's own window (needs a desktop)

--window starts the program in its window self-test: the window opens (Edge WebView2), the screens draw,
the page can call EVAQ, WebGL and video recording are available, the PDF / Word / Excel reports and a
blob file download through the window, the 3D view draws, a screenshot is taken, and closing the window
stops the server. The results go to <temp>/evaq-window-*/result.json and are printed.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid


def spare_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base, method, path, body=None, timeout=180, raw=False, headers=None):
    data = None
    hdrs = dict(headers or {})
    if body is not None and not isinstance(body, bytes):
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    elif isinstance(body, bytes):
        data = body
    req = urllib.request.Request(base + path, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = r.read()
        return payload if raw else json.loads(payload.decode("utf-8"))


def multipart(fields: dict, file_field: str, filename: str, content: bytes):
    boundary = uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + content + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def tiny_dxf() -> bytes:
    """A 40 m x 30 m R12 drawing in metres: a boundary and one walkway."""
    ent = []

    def line(x1, y1, x2, y2, layer):
        ent.extend(["0", "LINE", "8", layer, "10", str(x1), "20", str(y1), "30", "0", "11", str(x2), "21", str(y2), "31", "0"])

    for a, b in [((0, 0), (40, 0)), ((40, 0), (40, 30)), ((40, 30), (0, 30)), ((0, 30), (0, 0))]:
        line(*a, *b, "BOUNDARY")
    line(2, 15, 38, 15, "ESCAPE_ROUTE")
    return "\n".join(["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "6", "0", "ENDSEC",
                      "0", "SECTION", "2", "ENTITIES", *ent, "0", "ENDSEC", "0", "EOF", ""]).encode()


def window_test(exe: str) -> int:
    port = spare_port()
    out = tempfile.mkdtemp(prefix="evaq-window-")
    t0 = time.time()
    log = open(os.path.join(out, "console.log"), "w")
    proc = subprocess.Popen([exe, "--self-test", out, "--new-instance", "--port", str(port), "--data-dir", out],
                            stdout=log, stderr=subprocess.STDOUT)
    try:
        code = proc.wait(timeout=900)
    except subprocess.TimeoutExpired:
        proc.kill()
        code = "timeout"
    log.close()
    res_file = os.path.join(out, "result.json")
    res = json.load(open(res_file, encoding="utf-8")) if os.path.isfile(res_file) else {}
    print(json.dumps(res, indent=2))
    print(f"self-test folder: {out}")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"window_dir={out}\n")
    if code != 0 or not res.get("passed") or not res.get("server_stopped"):
        print("---- EVAQ log ----")
        for name in ("evaq.log", "console.log"):
            fp = os.path.join(out, name)
            if os.path.isfile(fp):
                print(open(fp, encoding="utf-8", errors="replace").read()[-6000:])
        raise SystemExit(f"window self-test failed (exit code {code})")
    print(f"[ok] window self-test passed in {time.time() - t0:.1f} s")
    return 0


def main() -> int:
    exe = os.path.abspath(sys.argv[1])
    if "--window" in sys.argv[2:]:
        return window_test(exe)
    port = spare_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = tempfile.mkdtemp(prefix="evaq-smoke-")
    log = open(os.path.join(data_dir, "smoke-console.log"), "w")
    t0 = time.time()
    proc = subprocess.Popen([exe, "--no-browser", "--new-instance", "--port", str(port), "--data-dir", data_dir],
                            stdout=log, stderr=subprocess.STDOUT)
    ok = False
    try:
        for _ in range(240):
            if proc.poll() is not None:
                raise SystemExit(f"EVAQ exited early with code {proc.returncode}")
            try:
                h = call(base, "GET", "/api/health", timeout=2)
                if h.get("status") == "ok":
                    break
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            time.sleep(0.5)
        else:
            raise SystemExit("EVAQ did not answer within 120 s")
        print(f"[ok] health after {time.time() - t0:.1f} s: {h}")

        html = call(base, "GET", "/", raw=True).decode("utf-8", "replace")
        assert "<div id=\"root\"" in html or "id=\"root\"" in html, "index.html not served"
        print("[ok] screens served")

        demo = call(base, "POST", "/api/demo")
        pid, run_id = demo["project"]["id"], demo["run_id"]
        did = demo["drawings"]["A"]
        run = call(base, "GET", f"/api/projects/{pid}/runs/{run_id}")
        n = len(run.get("results", []))
        assert n > 0, "demo calculation returned no results"
        print(f"[ok] demo project + calculation ({n} results)")

        png = call(base, "GET", f"/api/projects/{pid}/drawings/{did}/page.png", raw=True)
        assert png[:4] == b"\x89PNG", "drawing page did not render"
        print(f"[ok] PDF page rendered ({len(png)} bytes)")

        sim = call(base, "POST", f"/api/projects/{pid}/drawings/{did}/simulate", {"label": "smoke"})
        print(f"[ok] flow simulation (status {sim.get('status')})")

        agents = call(base, "POST", f"/api/projects/{pid}/drawings/{did}/agent-simulate", {"label": "smoke agents"})
        arun = agents.get("id") or agents.get("run_id") or agents.get("run", {}).get("id")
        print(f"[ok] agent simulation ({arun})")
        call(base, "GET", f"/api/projects/{pid}/drawings/{did}/scene3d", raw=True)
        print("[ok] 3D scene")
        if arun:
            try:
                vid = call(base, "GET", f"/api/projects/{pid}/runs/{arun}/video?format=webm&width=320&height=240&fps=5",
                           raw=True, timeout=300)
                print(f"[ok] server video export ({len(vid)} bytes)")
            except urllib.error.HTTPError as e:
                if e.code != 501:
                    raise
                print(f"[ok] server video export off without ffmpeg, as expected: {e.read()[:120]!r}")

        for kind, magic in (("pdf", b"%PDF"), ("docx", b"PK"), ("xlsx", b"PK")):
            blob = call(base, "GET", f"/api/projects/{pid}/reports/{kind}?run_id={run_id}", raw=True)
            assert blob[:len(magic)] == magic, f"{kind} report is not a {kind} file"
            print(f"[ok] {kind} report ({len(blob)} bytes)")

        body, hdrs = multipart({"revision_label": "A"}, "file", "smoke.dxf", tiny_dxf())
        proj = call(base, "POST", "/api/projects", {"name": "Smoke DXF"})
        pid2 = proj.get("id") or proj.get("project", {}).get("id")
        d2 = call(base, "POST", f"/api/projects/{pid2}/drawings", body, headers=hdrs)
        print(f"[ok] DXF drawing imported ({(d2.get('drawing') or d2).get('id', '?')})")
        ok = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        if not ok:
            print("---- EVAQ console output ----")
            print(open(os.path.join(data_dir, "smoke-console.log"), encoding="utf-8", errors="replace").read()[-6000:])
    print(f"[ok] stopped; smoke test passed in {time.time() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
