"""Measure how well EVAQ reads a plot plan, against a ground-truth JSON.

Runs entirely through the HTTP API (FastAPI TestClient) in a throw-away data
directory, the way an engineer would use the app:

1. upload the PDF
2. scale: confirm the suggested scale when it is right, otherwise enter it by hand (counted as a manual step)
3. read routes: ``auto`` (POST /interpret/auto when the server has it) or ``legacy``
   (green-routes, then walkable-area generation when no green routes are found)
4. place start points and muster points at the true positions (``--placement truth``) or accept the
   app's own suggestions (``--placement suggested``: counted as one bulk-confirm step)
5. calculate with proposed geometry allowed and compare distances with the truth

Metrics: route coverage (share of the true network that has a proposed segment within the
tolerance), spurious length (share of proposed segment length far from any true route),
segment count, start points routed, distance error per start point, manual steps.

Usage: python measure.py PLAN.pdf TRUTH.json [--mode auto|legacy] [--placement truth|suggested] [--out result.json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent.parent / "backend"
sys.path.insert(0, str(BACKEND))


def _client():
    os.environ.setdefault("EVAQ_DATA_DIR", tempfile.mkdtemp(prefix="evaq-measure-"))
    from fastapi.testclient import TestClient

    from evaq.main import app

    return TestClient(app)


def _seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def _sample(segs, step):
    out = []
    for a, b in segs:
        L = math.dist(a, b)
        n = max(1, int(L / step))
        for i in range(n + 1):
            f = i / n
            out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
    return out


def _near(p, segs, tol):
    return any(_seg_dist(p, a, b) <= tol for a, b in segs)


def model_segments(model: dict) -> list:
    nodes = {n["id"]: n for n in model["nodes"]}
    out = []
    for e in model["edges"]:
        if e.get("status") == "rejected" or e["a"] not in nodes or e["b"] not in nodes:
            continue
        pts = [[nodes[e["a"]]["x"], nodes[e["a"]]["y"]]] + (e.get("points") or []) + [[nodes[e["b"]]["x"], nodes[e["b"]]["y"]]]
        out += [(tuple(p), tuple(q)) for p, q in zip(pts, pts[1:])]
    return out


def measure(pdf: str, truth_path: str, mode: str = "auto", placement: str = "truth", client=None) -> dict:
    T = json.loads(Path(truth_path).read_text())
    c = client or _client()
    steps = []
    pid = c.post("/api/projects", json=dict(name="measure " + Path(pdf).stem)).json()["id"]
    with open(pdf, "rb") as fh:
        r = c.post(f"/api/projects/{pid}/drawings", files=dict(file=(Path(pdf).name, fh, "application/pdf")), data=dict(revision_label="A"))
    r.raise_for_status()
    d = r.json()["drawing"]
    did = d["id"]
    steps.append("upload")
    # --- scale
    cal = d["calibration"]
    true_mpu = T["metres_per_unit"]
    scale = dict(suggested_mpu=cal.get("metres_per_unit"), suggested_status=cal.get("status"), note=cal.get("note", ""))
    if cal.get("metres_per_unit") and abs(cal["metres_per_unit"] / true_mpu - 1) < 0.02:
        c.post(f"/api/projects/{pid}/drawings/{did}/calibration", json=dict(method="confirm_suggested")).raise_for_status()
        steps.append("confirm suggested scale")
        scale["result"] = "suggested scale correct"
    else:
        c.post(f"/api/projects/{pid}/drawings/{did}/calibration", json=dict(method="scale_ratio", ratio=T["scale_ratio"])).raise_for_status()
        steps.append("enter scale by hand")
        scale["result"] = "no correct scale suggested" if not cal.get("metres_per_unit") else "suggested scale wrong"
    mpu = c.get(f"/api/projects/{pid}/drawings/{did}").json()["drawing"]["calibration"]["metres_per_unit"]
    # --- routes
    have_auto = mode == "auto" and any(getattr(rt, "path", "").endswith("/interpret/auto") for rt in c.app.routes)
    interp = {}
    if have_auto:
        r = c.post(f"/api/projects/{pid}/drawings/{did}/interpret/auto", json=dict(apply=True))
        r.raise_for_status()
        interp = r.json().get("summary", {})
        steps.append("read drawing (one button)")
    else:
        r = c.post(f"/api/projects/{pid}/drawings/{did}/interpret/green-routes", json=dict(apply=True))
        r.raise_for_status()
        steps.append("detect green routes")
        interp["green"] = r.json()["result"].get("stats")
        m = c.get(f"/api/projects/{pid}/drawings/{did}/model").json()
        if len(m["model"]["edges"]) < 5 or not (interp["green"] or {}).get("directed_edges"):  # an engineer would fall back to the walkable-area generator
            r = c.post(f"/api/projects/{pid}/drawings/{did}/interpret/walkable", json=dict(apply=True))
            r.raise_for_status()
            steps.append("generate walkable network")
            interp["walkable"] = r.json()["result"].get("stats")
    mres = c.get(f"/api/projects/{pid}/drawings/{did}/model").json()
    model, version = mres["model"], mres.get("version")
    # --- start points and muster points
    sugg = dict(locations=[l for l in model.get("locations", []) if l.get("status") == "proposed"],
                destinations=[t for t in model.get("destinations", []) if t.get("status") == "proposed"])
    loc_match = {}
    if placement == "suggested" and (sugg["locations"] or sugg["destinations"]):
        # match each true start/muster to the nearest suggestion within 40 m
        tol_u = 40.0 / mpu
        for kind, truth_list, key in (("locations", T["starts"], "page"), ("destinations", T["musters"], "page")):
            for t in truth_list:
                best = min(sugg[kind], key=lambda s: math.dist((s["x"], s["y"]), t[key]), default=None)
                if best is not None and math.dist((best["x"], best["y"]), t[key]) <= tol_u:
                    loc_match[t["id"]] = best["id"]
        if not have_auto:
            for l in model["locations"] + model["destinations"]:
                if l.get("status") == "proposed":
                    l["status"] = "confirmed"
            steps.append("bulk-confirm suggested start and muster points")
        missing = [t for t in T["starts"] if t["id"] not in loc_match]
        missing_m = [t for t in T["musters"] if t["id"] not in loc_match]
        for t in missing:
            model["locations"].append(dict(id="T" + t["id"], name=t.get("name", t["id"]), x=t["page"][0], y=t["page"][1]))
            loc_match[t["id"]] = "T" + t["id"]
            steps.append(f"place start point {t['id']} by hand")
        for t in missing_m:
            model["destinations"].append(dict(id="T" + t["id"], name=t.get("name", t["id"]), x=t["page"][0], y=t["page"][1]))
            steps.append(f"place muster point {t['id']} by hand")
    else:
        model["locations"] = [dict(id="T" + t["id"], name=t.get("name", t["id"]), x=t["page"][0], y=t["page"][1]) for t in T["starts"]]
        model["destinations"] = [dict(id="T" + t["id"], name=t.get("name", t["id"]), x=t["page"][0], y=t["page"][1]) for t in T["musters"]]
        loc_match = {t["id"]: "T" + t["id"] for t in T["starts"]}
        steps.append(f"place {len(T['starts'])} start points and {len(T['musters'])} muster points by hand")
    c.put(f"/api/projects/{pid}/drawings/{did}/model", json=dict(model=model, version=version)).raise_for_status()
    hand_placed = any(st.startswith("place ") for st in steps)
    if have_auto and hand_placed:
        c.post(f"/api/projects/{pid}/drawings/{did}/interpret/connect", json={}).raise_for_status()
        steps.append("join start and muster points to the routes (one button)")
    check = None
    if have_auto and any(getattr(rt, "path", "").endswith("/verification/verify") for rt in c.app.routes):
        # --- drawing check: accept everything proposed in one action, look at the flagged items, sign off
        c.post(f"/api/projects/{pid}/drawings/{did}/verification/bulk", json=dict(action="accept")).raise_for_status()
        steps.append("accept all proposed items (one bulk action)")
        v = c.get(f"/api/projects/{pid}/drawings/{did}/verification").json()
        check = dict(issue_counts=v["issue_counts"], kinds=sorted({i["kind"] for i in v["issues"]}))
        r = c.post(f"/api/projects/{pid}/drawings/{did}/verification/verify",
                   json=dict(note="measurement run: flagged items looked at", acknowledge_review_items=True))
        r.raise_for_status()
        steps.append(f"look at {v['issue_counts']['review']} flagged item(s) and mark the drawing checked")
        settings = c.get(f"/api/projects/{pid}/settings").json()
    else:
        # --- calculate (proposed geometry allowed: results are provisional)
        settings = c.get(f"/api/projects/{pid}/settings").json()
        settings["include_proposed"] = True
    model = c.get(f"/api/projects/{pid}/drawings/{did}/model").json()["model"]
    run = c.post(f"/api/projects/{pid}/drawings/{did}/calculate", json=dict(settings=settings, save=False)).json()
    by_id = {r["location_id"]: r for r in run["results"]}
    rows = []
    for t in T["starts"]:
        r = by_id.get(loc_match.get(t["id"], ""), {})
        dist = r.get("distance_m") if r.get("total_time_s") is not None else None
        err = None if dist is None else (dist - t["true_distance_m"]) / t["true_distance_m"] * 100
        rows.append(dict(id=t["id"], true_m=t["true_distance_m"], evaq_m=dist, error_pct=None if err is None else round(err, 1),
                         status=r.get("status", "missing"), flags=r.get("flags", [])))
    # --- network quality
    segs = model_segments(model)
    truth_segs = [(tuple(a), tuple(b)) for a, b in T["network_page"]]
    tol_u = (T.get("road_width_m", 8) / 2 + 4.0) / mpu
    samp = _sample(truth_segs, 2.0 / mpu)
    covered = sum(1 for p in samp if _near(p, segs, tol_u)) / max(1, len(samp))
    seg_len = sum(math.dist(a, b) for a, b in segs) * mpu
    spur_samples = _sample(segs, 2.0 / mpu) if segs else []
    spurious = (sum(1 for p in spur_samples if not _near(p, truth_segs, tol_u)) / len(spur_samples)) if spur_samples else 0.0
    routed = sum(1 for x in rows if x["evaq_m"] is not None)
    within5 = sum(1 for x in rows if x["error_pct"] is not None and abs(x["error_pct"]) <= 5)
    errs = [abs(x["error_pct"]) for x in rows if x["error_pct"] is not None]
    return dict(
        plan=Path(pdf).name, mode="auto" if have_auto else "legacy", placement=placement,
        scale=scale, interpretation=interp,
        segments=sum(1 for e in model["edges"] if e.get("status") != "rejected"),
        network_length_m=round(seg_len, 1),
        route_coverage_pct=round(covered * 100, 1), spurious_length_pct=round(spurious * 100, 1),
        starts_routed=f"{routed}/{len(rows)}", within_5pct=f"{within5}/{len(rows)}",
        mean_abs_error_pct=round(sum(errs) / len(errs), 1) if errs else None,
        manual_steps=len(steps), steps=steps, results=rows,
        suggestions=dict(locations=len(sugg["locations"]), destinations=len(sugg["destinations"])),
        drawing_check=check, provisional_results=run["summary"].get("provisional"),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("truth")
    ap.add_argument("--mode", default="auto")
    ap.add_argument("--placement", default="truth")
    ap.add_argument("--out")
    a = ap.parse_args()
    res = measure(a.pdf, a.truth, a.mode, a.placement)
    s = json.dumps(res, indent=1)
    if a.out:
        Path(a.out).write_text(s)
    print(json.dumps({k: v for k, v in res.items() if k not in ("results",)}, indent=1))
    for r in res["results"]:
        print(r)


if __name__ == "__main__":
    main()
