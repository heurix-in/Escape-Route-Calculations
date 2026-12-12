"""EVAQ REST API (FastAPI)."""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ENGINE_NAME, ENGINE_VERSION, calibration as calib
from .demo import MPU as DEMO_MPU, demo_escape_settings, demo_model, draw_plant
from .engine.congestion import simulate
from .engine.network import Overrides
from .engine.routing import calculate, heatmap, model_hash, route_from_point
from .interpret import feature_candidates, merge_detected
from . import verification
from .models import (Calibration, CoordinateMapping, Destination, Drawing, DrawingModel, HazardScenario, ImpairmentLimit,
                     Location, Project, ProjectInfo, ReportRevision, Settings)
from .pdf import ingest
from .cad import dxf_import
from .revision.compare import compare_results, network_diff, transform_points, visual_diff
from .storage import Store, new_id, now, verify_run

app = FastAPI(title="EVAQ – Escape Route & Evacuation Time Analysis", version=ENGINE_VERSION)
store = Store()

# ---------------------------------------------------------------------------
# Multi-user sign-in (Phase 5) – off unless EVAQ_AUTH=1
# ---------------------------------------------------------------------------
from . import auth as _auth  # noqa: E402
from .auth import rbac  # noqa: E402
from .auth.context import current_user  # noqa: E402

AUTH_ON = _auth.enabled()
auth_svc = None
if AUTH_ON:
    from .auth.service import AuthService
    from .db import get_engine
    auth_svc = AuthService(get_engine(data_dir=store.root))

SESSION_COOKIE = "evaq_session"
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _json_reply(status: int, detail: str, code: str = ""):
    import json as _j
    body = _j.dumps(dict(detail=detail, code=code) if code else dict(detail=detail)).encode()
    return status, [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())], body


class AuthMiddleware:
    """Checks the session and the role for every /api request (pure ASGI, so the
    signed-in user is visible to the endpoint through ``current_user``)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or auth_svc is None:
            return await self.app(scope, receive, send)
        from anyio import to_thread
        method, path = scope["method"].upper(), scope["path"]
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        token, via_cookie = None, False
        authz = headers.get("authorization", "")
        if authz.lower().startswith("bearer "):
            token = authz[7:].strip()
        else:
            for part in headers.get("cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == SESSION_COOKIE and v:
                    token, via_cookie = v, True
        kind, need = rbac.rule(method, path)
        user = await to_thread.run_sync(auth_svc.resolve, token) if token else None
        denied = None
        role = None
        if kind != "public":
            if user is None:
                denied = _json_reply(401, "Sign in to use EVAQ", "auth_required")
            elif via_cookie and method in _UNSAFE and headers.get("x-evaq") is None:
                denied = _json_reply(403, "Request refused: missing X-EVAQ header (cross-site protection)", "csrf")
            elif kind == "admin" and not user["is_admin"]:
                denied = _json_reply(403, "Only an administrator can do this", "forbidden")
            elif kind == "role":
                role = await to_thread.run_sync(auth_svc.project_role, user, rbac.project_of(path))
                if not rbac.role_at_least(role, need):
                    denied = _json_reply(403, f"Your role here is {role}; this needs {need} or above", "forbidden")
        if denied:
            if user is not None:
                await to_thread.run_sync(lambda: auth_svc.event(
                    "api.denied", denied[2].decode()[:300], by=user, project_id=rbac.project_of(path),
                    method=method, path=path, status=denied[0]))
            st, hdrs, body = denied
            await send({"type": "http.response.start", "status": st, "headers": hdrs})
            await send({"type": "http.response.body", "body": body})
            return
        if user is not None:
            user = dict(user, project_role=role or user["role"])
        tok = current_user.set(user)
        status = {}

        async def _send(msg):
            if msg["type"] == "http.response.start":
                status["code"] = msg["status"]
            await send(msg)

        try:
            await self.app(scope, receive, _send)
        finally:
            current_user.reset(tok)
            if user is not None and method in _UNSAFE and path.startswith("/api/") and kind != "public" \
                    and not path.startswith("/api/auth/"):
                await to_thread.run_sync(lambda: auth_svc.event(
                    "api.change", "", by=user, project_id=rbac.project_of(path), method=method, path=path,
                    status=status.get("code")))


app.add_middleware(AuthMiddleware)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

MAX_UPLOAD = 150 * 1024 * 1024


def _404(fn, *a):
    try:
        return fn(*a)
    except KeyError:
        raise HTTPException(404, "Not found")


@app.exception_handler(calib.CalibrationError)
async def _cal_err(_req, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc), "code": "calibration_required"})


# ---------------------------------------------------------------------------
# Meta / dashboard
# ---------------------------------------------------------------------------


@app.get("/api/health")
def health():
    return dict(status="ok", engine=ENGINE_NAME, version=ENGINE_VERSION, ocr_available=ingest.ocr_available())


# ---------------------------------------------------------------------------
# Sign-in, users, project roles, audit log
# ---------------------------------------------------------------------------


def _svc():
    if auth_svc is None:
        raise HTTPException(404, "Sign-in is off (set EVAQ_AUTH=1 to turn it on)")
    return auth_svc


def _auth_call(fn, *a, **kw):
    from .auth.passwords import PasswordPolicyError
    from .auth.service import AuthError
    try:
        return fn(*a, **kw)
    except AuthError as e:
        raise HTTPException(e.status, str(e))
    except PasswordPolicyError as e:
        raise HTTPException(422, str(e))


class LoginRequest(BaseModel):
    username: str = Field(max_length=120)
    password: str = Field(max_length=500)


class PasswordChange(BaseModel):
    old_password: str = Field(max_length=500)
    new_password: str = Field(max_length=500)


class UserCreate(BaseModel):
    username: str
    name: str
    role: Literal["viewer", "engineer", "checker", "approver"]
    password: Optional[str] = None
    email: str = ""
    is_admin: bool = False
    auth_provider: str = "local"
    external_subject: Optional[str] = None


class UserPatch(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[Literal["viewer", "engineer", "checker", "approver"]] = None
    is_admin: Optional[bool] = None
    active: Optional[bool] = None


class PasswordReset(BaseModel):
    new_password: str = Field(max_length=500)


class MemberSet(BaseModel):
    user_id: str
    role: Optional[Literal["viewer", "engineer", "checker", "approver"]] = None  # None = use the global role


@app.get("/api/auth/status")
def auth_status():
    return dict(enabled=AUTH_ON, providers=["local"] if AUTH_ON else [], user=current_user.get(),
                roles=list(rbac.ROLES), records=store.records.kind)


@app.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request):
    token, user = _auth_call(_svc().login, "local", body.model_dump())
    r = JSONResponse(dict(token=token, user=user, expires_in_hours=_svc().session_hours))
    r.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https",
                 max_age=int(_svc().session_hours * 3600), path="/")
    return r


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    authz = request.headers.get("authorization", "")
    token = authz[7:].strip() if authz.lower().startswith("bearer ") else request.cookies.get(SESSION_COOKIE)
    _svc().logout(token, current_user.get())
    r = JSONResponse(dict(ok=True))
    r.delete_cookie(SESSION_COOKIE, path="/")
    return r


@app.get("/api/auth/me")
def auth_me():
    _svc()
    return current_user.get()


@app.post("/api/auth/password")
def auth_change_password(body: PasswordChange):
    u = current_user.get()
    _auth_call(_svc().set_password, u["id"], body.new_password, old=body.old_password, by=u)
    return dict(ok=True, detail="Password changed – sign in again")


@app.get("/api/auth/users")
def auth_users():
    return _svc().list_users()


@app.post("/api/auth/users")
def auth_create_user(body: UserCreate):
    return _auth_call(_svc().create_user, by=current_user.get(), **body.model_dump())


@app.patch("/api/auth/users/{uid}")
def auth_update_user(uid: str, body: UserPatch):
    return _auth_call(_svc().update_user, uid, by=current_user.get(), **body.model_dump())


@app.post("/api/auth/users/{uid}/password")
def auth_reset_password(uid: str, body: PasswordReset):
    _auth_call(_svc().set_password, uid, body.new_password, by=current_user.get())
    return dict(ok=True)


@app.get("/api/auth/audit")
def auth_audit(user_id: Optional[str] = None, project_id: Optional[str] = None, limit: int = Query(500, ge=1, le=5000)):
    return _svc().audit_log(user_id=user_id, project_id=project_id, limit=limit)


@app.get("/api/auth/projects/{pid}/members")
def auth_members(pid: str):
    _404(store.get_project, pid)
    return _svc().members(pid)


@app.put("/api/auth/projects/{pid}/members")
def auth_set_member(pid: str, body: MemberSet):
    _404(store.get_project, pid)
    _auth_call(_svc().set_member, pid, body.user_id, body.role, by=current_user.get())
    return _svc().members(pid)


@app.get("/api/dashboard")
def dashboard():
    projects = []
    alerts = []
    totals = dict(projects=0, drawings=0, locations=0, personnel=0, runs=0)
    revisions = []
    for p in store.list_projects():
        drawings = store.list_drawings(p.id)
        active = next((d for d in drawings if d.id == p.active_drawing_id), drawings[-1] if drawings else None)
        latest = store.latest_run(p.id, active.id) if active else None
        model = store.get_model(p.id, active.id) if active else DrawingModel()
        totals["projects"] += 1
        totals["drawings"] += len(drawings)
        totals["locations"] += len(model.locations)
        totals["personnel"] += sum(l.personnel for l in model.locations)
        totals["runs"] += len(store.list_runs(p.id))
        for d in drawings:
            revisions.append(dict(project_id=p.id, project=p.info.name, drawing_id=d.id, revision=d.revision_label,
                                  filename=d.filename, uploaded_at=d.uploaded_at, status=d.status,
                                  calibrated=d.calibration.status == "confirmed"))
            if d.calibration.status != "confirmed":
                alerts.append(dict(level="warning", project_id=p.id, project=p.info.name,
                                   message=f"Drawing Rev {d.revision_label} ({d.filename}) not calibrated – calculations blocked"))
        if latest:
            s = latest["summary"]
            if s["no_route"]:
                alerts.append(dict(level="critical", project_id=p.id, project=p.info.name,
                                   message=f"{s['no_route']} location(s) / {s['personnel_without_route']} personnel without a viable escape route"))
            if s["exceeding_criteria"]:
                alerts.append(dict(level="critical", project_id=p.id, project=p.info.name,
                                   message=f"{s['exceeding_criteria']} location(s) exceed the project travel-time/distance criteria"))
            if s["single_route_dependent"]:
                alerts.append(dict(level="warning", project_id=p.id, project=p.info.name,
                                   message=f"{s['single_route_dependent']} location(s) depend on a single escape route"))
            if s["provisional"]:
                alerts.append(dict(level="info", project_id=p.id, project=p.info.name,
                                   message=f"{s['provisional']} result(s) rely on unverified geometry (provisional)"))
        projects.append(dict(project=p.model_dump(include={"id", "info", "updated_at", "active_drawing_id"}),
                             drawings=len(drawings),
                             active_revision=active.revision_label if active else None,
                             active_drawing_id=active.id if active else None,
                             calibrated=bool(active and active.calibration.status == "confirmed"),
                             locations=len(model.locations), destinations=len(model.destinations),
                             latest_run=dict(id=latest["id"], created_at=latest["created_at"], summary=latest["summary"]) if latest else None))
    revisions.sort(key=lambda r: r["uploaded_at"], reverse=True)
    return dict(totals=totals, projects=projects, alerts=alerts, recent_revisions=revisions[:10])


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


@app.get("/api/projects")
def list_projects():
    return [p.model_dump() for p in store.list_projects()]


@app.post("/api/projects")
def create_project(info: ProjectInfo):
    p = Project(id=new_id("p"), info=info, created_at=now(), updated_at=now())
    store.save_project(p)
    store.audit(p.id, "project.create", info.name)
    return p.model_dump()


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    p = _404(store.get_project, pid)
    return dict(**p.model_dump(), drawings=[d.model_dump() for d in store.list_drawings(pid)])


@app.put("/api/projects/{pid}")
def update_project(pid: str, info: ProjectInfo):
    p = _404(store.get_project, pid)
    p.info = info
    store.save_project(p)
    store.audit(pid, "project.update", info.name)
    return p.model_dump()


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _404(store.get_project, pid)
    store.delete_project(pid)
    return dict(ok=True)


@app.get("/api/projects/{pid}/settings")
def get_settings(pid: str):
    return _404(store.get_project, pid).settings.model_dump()


@app.put("/api/projects/{pid}/settings")
def put_settings(pid: str, s: Settings):
    p = _404(store.get_project, pid)
    p.settings = s
    store.save_project(p)
    store.audit(pid, "settings.update", "Calculation settings updated")
    return s.model_dump()


@app.get("/api/projects/{pid}/audit")
def audit(pid: str):
    _404(store.get_project, pid)
    return store.read_audit(pid)


@app.post("/api/demo")
def create_demo():
    """Demo project: Rev A (approved, calibrated, verified network) and Rev B (revised layout)."""
    p = Project(id=new_id("p"), info=ProjectInfo(
        name="Demo Gas Processing Facility", facility="EVAQ Demo Plant", client="Demo Client",
        location="Onshore", project_number="EVQ-DEMO-001", engineer="Process Safety",
        description="Demonstration project with escape-route drawings Rev A and Rev B."), created_at=now(), updated_at=now())
    p.settings.criteria.max_travel_time_s = 150
    demo_escape_settings(p.settings)
    p.settings.delays.door_opening_s = 2.0
    store.save_project(p)
    store.audit(p.id, "project.create", "Demo project")
    ids = {}
    for rev in ("A", "B"):
        did = new_id("d")
        data = draw_plant(rev)
        path = store.save_pdf(p.id, did, data)
        info = ingest.ingest(path)
        d = Drawing(id=did, project_id=p.id, filename=f"DEMO-PP-001_Rev{rev}.pdf", revision_label=rev,
                    parent_id=ids.get("A"), uploaded_at=now(), page_index=info["default_page"], pages=info["pages"],
                    meta=info["meta"], calibration_candidates=info["calibration_candidates"])
        d.calibration = calib.from_scale_ratio(500)
        d.calibration.note = "Scale 1:500 @ A3 from title block, verified against 20 m scale bar."
        d.calibration.confidence = "high"
        d.model_version = 1
        if rev == "A":
            d.status, d.approved_at = "approved", now()
        store.save_drawing(d)
        store.save_model(p.id, did, demo_model(rev))
        store.save_analysis(p.id, did, _analysis_slim(info))
        store.audit(p.id, "drawing.upload", f"Rev {rev}", drawing_id=did)
        ids[rev] = did
    p.active_drawing_id = ids["A"]
    store.save_project(p)
    run = _run_calc(p.id, ids["A"], CalcRequest(label="Baseline Rev A"))
    return dict(project=p.model_dump(), drawings=ids, run_id=run["id"])


# ---------------------------------------------------------------------------
# Drawings
# ---------------------------------------------------------------------------


def _analysis_slim(info: dict) -> dict:
    return dict(meta=info["meta"].model_dump() if hasattr(info["meta"], "model_dump") else info["meta"],
                texts=info["texts"][:3000], annotations=info["annotations"], ocr_used=info["ocr_used"],
                ocr_available=info["ocr_available"], stats=info["stats"],
                calibration_candidates=info["calibration_candidates"])


@app.post("/api/projects/{pid}/drawings")
async def upload_drawing(
    pid: str,
    file: UploadFile = File(...),
    revision_label: str = Form("A"),
    clone_from: Optional[str] = Form(None),
    align: bool = Form(True),
    notes: str = Form(""),
):
    p = _404(store.get_project, pid)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large")
    kind = dxf_import.sniff(data)
    cad_info = None
    if kind == "dwg":
        raise HTTPException(400, dxf_import.DWG_MESSAGE)
    if kind == "dxf":
        try:
            pdf_bytes, cad_info = dxf_import.dxf_to_pdf(data)
        except dxf_import.DxfError as e:
            raise HTTPException(400, str(e))
    elif kind != "pdf":
        raise HTTPException(400, "File is not a PDF or DXF")
    did = new_id("d")
    if cad_info is not None:
        store.save_source(pid, did, data, "source.dxf")
        data = pdf_bytes
    path = store.save_pdf(pid, did, data)
    try:
        info = ingest.ingest(path)
    except Exception as e:  # corrupt PDF
        store.delete_drawing(pid, did)
        raise HTTPException(400, f"Could not read PDF: {e}")
    d = Drawing(id=did, project_id=pid, filename=file.filename or "drawing.pdf", revision_label=revision_label,
                parent_id=clone_from, uploaded_at=now(), page_index=info["default_page"], pages=info["pages"],
                meta=info["meta"], calibration=info["calibration"], calibration_candidates=info["calibration_candidates"],
                notes=notes)
    if cad_info is not None:
        d.source_format = "dxf"
        d.cad_import = cad_info
        d.calibration = dxf_import.calibration_from_import(cad_info)
        d.calibration_candidates = []
    model = DrawingModel()
    clone_note = None
    if clone_from:
        parent = _404(store.get_drawing, pid, clone_from)
        model = store.get_model(pid, clone_from).model_copy(deep=True)
        if parent.calibration.status == "confirmed" and d.calibration.status != "confirmed":
            d.calibration = parent.calibration.model_copy()
            d.calibration.note = f"Inherited from Rev {parent.revision_label} – verify scale of the revised sheet. " + parent.calibration.note
            d.calibration.status = "suggested"
        if align:
            clone_note = _align_model(pid, parent, d, model)
    store.save_drawing(d)
    store.save_model(pid, did, model)
    store.save_analysis(pid, did, _analysis_slim(info))
    store.audit(pid, "drawing.upload", f"{d.filename} Rev {revision_label}", drawing_id=did, cloned_from=clone_from)
    if not p.active_drawing_id:
        p.active_drawing_id = did
        store.save_project(p)
    return dict(drawing=d.model_dump(), alignment=clone_note)


def _align_model(pid: str, parent: Drawing, d: Drawing, model: DrawingModel) -> dict:
    """Transform cloned geometry onto the revised sheet when the sheets are offset/scaled."""
    import cv2

    da = ingest.open_pdf(store.pdf_path(pid, parent.id))
    db = ingest.open_pdf(store.pdf_path(pid, d.id))
    ia, za = ingest.render_page(da[parent.page_index], 72)
    ib, zb = ingest.render_page(db[d.page_index], 72)
    da.close()
    db.close()
    from .revision.compare import register

    # homography rev→base; we need base→rev for the cloned model
    H, info = register(cv2.cvtColor(ia, cv2.COLOR_BGR2GRAY), cv2.cvtColor(ib, cv2.COLOR_BGR2GRAY))
    import numpy as np

    Hm = np.array(H)
    if np.allclose(Hm, np.eye(3), atol=1e-3) or info.get("quality") == "low":
        return dict(applied=False, registration=info)
    Hinv = np.linalg.inv(Hm).tolist()

    def tf(pts):
        return transform_points(Hinv, za, zb, pts)

    for n in model.nodes:
        n.x, n.y = tf([[n.x, n.y]])[0]
    for e in model.edges:
        if e.points:
            e.points = tf(e.points)
    for z in model.zones:
        z.points = tf(z.points)
    for l in model.locations:
        l.x, l.y = tf([[l.x, l.y]])[0]
    for t in model.destinations:
        t.x, t.y = tf([[t.x, t.y]])[0]
    return dict(applied=True, registration=info)


@app.get("/api/projects/{pid}/drawings/{did}")
def get_drawing(pid: str, did: str):
    d = _404(store.get_drawing, pid, did)
    return dict(drawing=d.model_dump(), analysis=store.get_analysis(pid, did))


class DrawingPatch(BaseModel):
    revision_label: Optional[str] = None
    page_index: Optional[int] = None
    notes: Optional[str] = None


@app.patch("/api/projects/{pid}/drawings/{did}")
def patch_drawing(pid: str, did: str, body: DrawingPatch):
    d = _404(store.get_drawing, pid, did)
    if body.revision_label is not None:
        d.revision_label = body.revision_label
    if body.notes is not None:
        d.notes = body.notes
    if body.page_index is not None and body.page_index != d.page_index:
        if not 0 <= body.page_index < len(d.pages):
            raise HTTPException(400, "Invalid page index")
        d.page_index = body.page_index
        doc = ingest.open_pdf(store.pdf_path(pid, did))
        a = ingest.analyse_page(doc, body.page_index)
        d.meta = a["meta"]
        d.calibration = a["calibration"]
        d.calibration_candidates = a["calibration_candidates"]
        store.save_analysis(pid, did, _analysis_slim(a))
        store.audit(pid, "drawing.sheet", f"Sheet {body.page_index + 1} selected – calibration reset", drawing_id=did)
    store.save_drawing(d)
    return d.model_dump()


@app.delete("/api/projects/{pid}/drawings/{did}")
def delete_drawing(pid: str, did: str):
    _404(store.get_drawing, pid, did)
    store.delete_drawing(pid, did)
    p = store.get_project(pid)
    if p.active_drawing_id == did:
        rest = store.list_drawings(pid)
        p.active_drawing_id = rest[-1].id if rest else None
        store.save_project(p)
    store.audit(pid, "drawing.delete", did)
    return dict(ok=True)


@app.get("/api/projects/{pid}/drawings/{did}/pdf")
def get_pdf(pid: str, did: str):
    _404(store.get_drawing, pid, did)
    return FileResponse(store.pdf_path(pid, did), media_type="application/pdf")


@app.get("/api/projects/{pid}/drawings/{did}/page.png")
def page_png(pid: str, did: str, page: Optional[int] = None, dpi: float = Query(100, ge=20, le=300)):
    d = _404(store.get_drawing, pid, did)
    png = ingest.page_png(store.pdf_path(pid, did), d.page_index if page is None else page, dpi, max_px=6000)
    return Response(png, media_type="image/png")


@app.get("/api/projects/{pid}/drawings/{did}/model")
def get_model(pid: str, did: str):
    d = _404(store.get_drawing, pid, did)
    return dict(model=store.get_model(pid, did).model_dump(), version=d.model_version)


class ModelPut(BaseModel):
    model: DrawingModel
    version: Optional[int] = None
    note: str = ""


@app.put("/api/projects/{pid}/drawings/{did}/model")
def put_model(pid: str, did: str, body: ModelPut):
    d = _404(store.get_drawing, pid, did)
    if body.version is not None and body.version != d.model_version:
        raise HTTPException(409, f"Model was modified elsewhere (server version {d.model_version}). Reload before saving.")
    ids = [n.id for n in body.model.nodes]
    if len(ids) != len(set(ids)):
        raise HTTPException(400, "Duplicate node IDs")
    store.save_model(pid, did, body.model)
    d.model_version += 1
    store.save_drawing(d)
    m = body.model
    store.audit(pid, "model.save", body.note or f"{len(m.nodes)} nodes, {len(m.edges)} segments, "
                f"{sum(1 for e in m.edges if e.status == 'confirmed')} confirmed", drawing_id=did, version=d.model_version)
    return dict(version=d.model_version)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


class CalibrationReq(BaseModel):
    method: Literal["two_point", "scale_ratio", "confirm_suggested", "candidate", "reset"]
    p1: Optional[list[float]] = None
    p2: Optional[list[float]] = None
    known_distance_m: Optional[float] = None
    ratio: Optional[float] = None
    paper: Optional[str] = None
    candidate_index: Optional[int] = None


@app.post("/api/projects/{pid}/drawings/{did}/calibration")
def set_calibration(pid: str, did: str, req: CalibrationReq):
    d = _404(store.get_drawing, pid, did)
    page = d.pages[d.page_index]
    try:
        if req.method == "two_point":
            if not req.p1 or not req.p2:
                raise calib.CalibrationError("Two points are required")
            cal = calib.two_point(req.p1, req.p2, req.known_distance_m)
        elif req.method == "scale_ratio":
            cal = calib.from_scale_ratio(req.ratio, (page.width, page.height), req.paper)
        elif req.method == "candidate":
            c = d.calibration_candidates[req.candidate_index or 0]
            cal = Calibration(status="confirmed", metres_per_unit=c["metres_per_unit"], method=c["method"],
                              scale_ratio=c["ratio"], confidence=c["confidence"], note="Engineer confirmed: " + c["label"],
                              confirmed_at=now())
        elif req.method == "confirm_suggested":
            if not d.calibration.metres_per_unit:
                raise calib.CalibrationError("No suggested calibration to confirm")
            cal = d.calibration.model_copy()
            cal.status = "confirmed"
            cal.confirmed_at = now()
            cal.note = "Engineer confirmed. " + cal.note
        else:
            cal = Calibration()
    except (calib.CalibrationError, IndexError) as e:
        raise HTTPException(400, str(e))
    d.calibration = cal
    store.save_drawing(d)
    store.audit(pid, "calibration.set", f"{cal.method or 'reset'}: {cal.metres_per_unit or 0:.6f} m/unit ({cal.confidence})",
                drawing_id=did)
    return cal.model_dump()


# ---------------------------------------------------------------------------
# Interpretation
# ---------------------------------------------------------------------------


class InterpretReq(BaseModel):
    apply: bool = False
    replace_previous: bool = True
    method: Literal["auto", "vector", "raster"] = "auto"
    dpi: float = 150
    level: str = "L0"
    clearance_m: float = 0.5
    mode: Literal["skeleton", "hybrid", "visibility"] = "hybrid"
    ink_threshold: int = 110
    max_obstacle_m2: float = 2500.0
    hsv: Optional[dict] = None


def _page(pid, did):
    d = _404(store.get_drawing, pid, did)
    doc = ingest.open_pdf(store.pdf_path(pid, did))
    return d, doc, doc[d.page_index]


@app.post("/api/projects/{pid}/drawings/{did}/interpret/green-routes")
def interpret_green(pid: str, did: str, req: InterpretReq):
    from .vision import green_routes

    d, doc, page = _page(pid, did)
    res = green_routes.detect(page, prefer=req.method, dpi=req.dpi, hsv=req.hsv)
    res["source"] = "detected_arrow"
    for n in res["nodes"]:
        n["level"] = req.level
    for e in res["edges"]:
        e["kind"] = "exit_route"
    merged = None
    if req.apply:
        m = store.get_model(pid, did)
        merged = merge_detected(m, res, token=f"{new_id()[:4]}", level=req.level,
                                replace_sources={"detected_arrow"} if req.replace_previous else None)
        store.save_model(pid, did, m)
        d.model_version += 1
        store.save_drawing(d)
        store.audit(pid, "interpret.green_routes", f"{res['stats']} – added as PROPOSED", drawing_id=did)
    doc.close()
    return dict(result=res, merged=merged, version=d.model_version)


@app.post("/api/projects/{pid}/drawings/{did}/interpret/walkable")
def interpret_walkable(pid: str, did: str, req: InterpretReq):
    from .vision import walkable

    d, doc, page = _page(pid, did)
    m = store.get_model(pid, did)
    mpu = d.calibration.metres_per_unit if d.calibration.status in ("confirmed", "suggested") else None
    res = walkable.generate(page, m, mpu, clearance_m=req.clearance_m, mode=req.mode, level=req.level,
                            ink_threshold=req.ink_threshold, max_obstacle_m2=req.max_obstacle_m2)
    res["source"] = "generated_skeleton"
    merged = None
    if req.apply:
        merged = merge_detected(m, res, token=f"{new_id()[:4]}", level=req.level,
                                replace_sources={"generated_skeleton", "generated_visibility", "generated"} if req.replace_previous else None)
        store.save_model(pid, did, m)
        d.model_version += 1
        store.save_drawing(d)
        store.audit(pid, "interpret.walkable", f"{res['stats']} – added as PROPOSED", drawing_id=did)
    doc.close()
    return dict(result=res, merged=merged, version=d.model_version)


@app.post("/api/projects/{pid}/drawings/{did}/interpret/features")
def interpret_features(pid: str, did: str):
    d, doc, page = _page(pid, did)
    ex = ingest.extract_page(page)
    texts = ex["texts"]
    if not texts and d.pages[d.page_index].is_raster and ingest.ocr_available():
        img, z = ingest.render_page(page, 200)
        texts = ingest.ocr_page(img, z)
    res = feature_candidates(texts, ex["paths"])
    res["ocr_available"] = ingest.ocr_available()
    doc.close()
    return res


class AutoReq(BaseModel):
    apply: bool = True
    replace_previous: bool = True
    dpi: float = 150
    level: str = "L0"
    connect: bool = Field(True, description="Join start / muster points to the network with access legs")


DRAWING_SOURCES = {"detected_arrow", "detected_road", "detected_road_scan", "generated_access"}


def _texts_for(pid, did, d, page):
    try:
        texts = store.get_analysis(pid, did).get("texts") or []
    except Exception:
        texts = []
    if not texts:
        texts = ingest.extract_page(page)["texts"]
    return texts


def _mpu_for_reading(d: Drawing) -> float:
    if d.calibration.status in ("confirmed", "suggested") and d.calibration.metres_per_unit:
        return d.calibration.metres_per_unit
    raise HTTPException(409, "Set or confirm the drawing scale first – road widths, clearances and joins are judged in metres.")


@app.post("/api/projects/{pid}/drawings/{did}/interpret/auto")
def interpret_auto(pid: str, did: str, req: AutoReq):
    """One pass from plot plan to a reviewable proposal: routes or roads, obstacles, suggested start
    and muster points, access legs and a scale cross-check. Everything is added as PROPOSED."""
    from .models import Destination, Zone  # noqa: F401
    from .vision import plotplan

    d, doc, page = _page(pid, did)
    mpu = _mpu_for_reading(d)
    texts = _texts_for(pid, did, d, page)
    is_raster = d.pages[d.page_index].is_raster
    res = plotplan.read_plot_plan(page, texts, mpu, is_raster, dpi=req.dpi,
                                  candidates=[c if isinstance(c, dict) else c.model_dump() for c in d.calibration_candidates],
                                  confirmed_mpu=d.calibration.metres_per_unit if d.calibration.status == "confirmed" else None)
    doc.close()
    for n in res["nodes"]:
        n["level"] = req.level
    merged = connect = None
    if req.apply:
        m = store.get_model(pid, did)
        token = f"{new_id()[:4]}"
        if req.replace_previous:
            m.zones = [z for z in m.zones if not (z.source.startswith("detected_") and z.status == "proposed")]
            m.locations = [x for x in m.locations if not (x.source == "drawing" and x.status == "proposed")]
            m.destinations = [x for x in m.destinations if not (x.source == "drawing" and x.status == "proposed")]
        merged = merge_detected(m, res, token=token, level=req.level,
                                replace_sources=DRAWING_SOURCES if req.replace_previous else None)
        for i, l in enumerate(res["locations"]):
            m.locations.append(Location(id=f"{token}L{i + 1}", name=l["name"][:60] or f"Suggested start {i + 1}", x=l["x"],
                                        y=l["y"], level=req.level, status="proposed", source="drawing",
                                        confidence=l["confidence"], reason=l["reason"],
                                        review_flags=l.get("review_flags", [])))
        for i, t in enumerate(res["destinations"]):
            m.destinations.append(Destination(id=f"{token}D{i + 1}", name=t["name"][:60] or f"Suggested muster {i + 1}",
                                              x=t["x"], y=t["y"], level=req.level, status="proposed", source="drawing",
                                              confidence=t["confidence"], reason=t["reason"],
                                              review_flags=t.get("review_flags", [])))
        if req.connect:
            connect = plotplan.connect_points(m, mpu, token=token + "x", level=req.level)
        store.save_model(pid, did, m)
        d.model_version += 1
        d.verified_model_version = None
        d.drawing_read = dict(at=now(), summary=res["summary"], scale=res["scale"])
        store.save_drawing(d)
        store.audit(pid, "interpret.auto", f"{res['summary']} – added as PROPOSED", drawing_id=did)
    res["summary"]["access_legs"] = connect["legs"] if connect else 0
    return dict(summary=res["summary"], scale=res["scale"], areas=res["areas"], merged=merged, connect=connect,
                locations=res["locations"], destinations=res["destinations"], version=d.model_version)


class ConnectReq(BaseModel):
    level: str = "L0"
    which: Literal["all", "locations", "destinations"] = "all"
    max_leg_m: float = 300.0


@app.post("/api/projects/{pid}/drawings/{did}/interpret/connect")
def interpret_connect(pid: str, did: str, req: ConnectReq):
    """(Re)build the access legs from start and muster points to the nearest one or two routes."""
    from .vision import plotplan

    d = _404(store.get_drawing, pid, did)
    mpu = _mpu_for_reading(d)
    m = store.get_model(pid, did)
    res = plotplan.connect_points(m, mpu, token=f"{new_id()[:4]}x", level=req.level, which=req.which, max_leg_m=req.max_leg_m)
    store.save_model(pid, did, m)
    d.model_version += 1
    d.verified_model_version = None
    store.save_drawing(d)
    store.audit(pid, "interpret.connect", f"{res['legs']} access legs – PROPOSED", drawing_id=did)
    return dict(result=res, version=d.model_version)


class PreprocessReq(BaseModel):
    dpi: float = 150


# ---------------------------------------------------------------------------
# Drawing check (Phase 2)
# ---------------------------------------------------------------------------


@app.get("/api/projects/{pid}/drawings/{did}/verification")
def get_verification(pid: str, did: str):
    p = _404(store.get_project, pid)
    d = _404(store.get_drawing, pid, did)
    res = verification.check(store.get_model(pid, did), d, p.settings)
    res["version"] = d.model_version
    return res


class BulkReq(BaseModel):
    action: Literal["accept", "reject", "reset"]
    kinds: list[Literal["edges", "zones", "locations", "destinations"]] = ["edges", "zones", "locations", "destinations"]
    min_confidence: Optional[float] = Field(None, ge=0, le=1)
    max_confidence: Optional[float] = Field(None, ge=0, le=1)
    rect: Optional[list[float]] = Field(None, min_length=4, max_length=4, description="x0, y0, x1, y1 in page units")
    ids: Optional[list[str]] = None
    only_proposed: bool = True
    version: Optional[int] = None


@app.post("/api/projects/{pid}/drawings/{did}/verification/bulk")
def bulk_review(pid: str, did: str, req: BulkReq):
    d = _404(store.get_drawing, pid, did)
    if req.version is not None and req.version != d.model_version:
        raise HTTPException(409, f"Model was modified elsewhere (server version {d.model_version}). Reload first.")
    m = store.get_model(pid, did)
    changed = verification.bulk(m, req.action, req.kinds, req.min_confidence, req.max_confidence, req.rect, req.ids,
                                req.only_proposed)
    if changed["total"]:
        store.save_model(pid, did, m)
        d.model_version += 1
        store.save_drawing(d)
        filt = ", ".join(x for x in (
            f"confidence >= {req.min_confidence}" if req.min_confidence is not None else "",
            f"confidence < {req.max_confidence}" if req.max_confidence is not None else "",
            "in selected area" if req.rect else "", f"{len(req.ids)} chosen" if req.ids else "") if x) or "all"
        store.audit(pid, f"review.bulk_{req.action}", f"{changed['total']} item(s) ({filt}; {', '.join(req.kinds)})",
                    drawing_id=did, version=d.model_version)
    return dict(changed=changed, version=d.model_version)


class VerifyReq(BaseModel):
    note: str = ""
    acknowledge_review_items: bool = False
    version: Optional[int] = None


@app.post("/api/projects/{pid}/drawings/{did}/verification/verify")
def verify_drawing(pid: str, did: str, req: VerifyReq):
    p = _404(store.get_project, pid)
    d = _404(store.get_drawing, pid, did)
    if req.version is not None and req.version != d.model_version:
        raise HTTPException(409, f"Model was modified elsewhere (server version {d.model_version}). Reload first.")
    res = verification.check(store.get_model(pid, did), d, p.settings)
    if not res["can_verify"]:
        raise HTTPException(409, "Cannot mark the drawing as checked: " +
                            "; ".join(i["message"] for i in res["issues"] if i["severity"] == "blocker"))
    if res["needs_acknowledgement"] and not (req.acknowledge_review_items and req.note.strip()):
        raise HTTPException(409, f"{res['issue_counts']['review']} item(s) to review. Look at them, then confirm "
                                 "with a note that they are acceptable.")
    verification.mark_verified(d, req.note.strip())
    store.save_drawing(d)
    store.audit(pid, "drawing.verify", f"Drawing check completed for model version {d.model_version}"
                + (f" – {req.note.strip()}" if req.note.strip() else ""), drawing_id=did, version=d.model_version)
    return dict(drawing_check=verification.gate(d, store.get_model(pid, did)))


@app.post("/api/projects/{pid}/drawings/{did}/interpret/preprocess")
def preprocess(pid: str, did: str, req: PreprocessReq):
    """Scanned-drawing enhancement preview (deskew, denoise, contrast)."""
    import cv2

    d, doc, page = _page(pid, did)
    img, _ = ingest.render_page(page, req.dpi)
    out, info = ingest.preprocess_scan(img)
    ok, png = cv2.imencode(".png", out)
    doc.close()
    return Response(png.tobytes(), media_type="image/png", headers={"X-EVAQ-Preprocess": str(info)})


# ---------------------------------------------------------------------------
# Locations import
# ---------------------------------------------------------------------------


@app.post("/api/projects/{pid}/drawings/{did}/locations/import")
async def import_locations(pid: str, did: str, file: UploadFile = File(...),
                           coord_units: Literal["page", "metres"] = Form("page"), replace: bool = Form(False)):
    d = _404(store.get_drawing, pid, did)
    raw = await file.read()
    rows: list[dict] = []
    name = (file.filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        header = [str(h or "").strip().lower() for h in next(it)]
        for r in it:
            if any(v is not None for v in r):
                rows.append({header[i]: r[i] for i in range(min(len(header), len(r)))})
    else:
        text = raw.decode("utf-8-sig", errors="replace")
        rows = [{(k or "").strip().lower(): v for k, v in r.items()} for r in csv.DictReader(io.StringIO(text))]
    if coord_units == "metres":
        mpu = calib.require_confirmed(d.calibration)
    m = store.get_model(pid, did)
    if replace:
        m.locations = []
    existing = {l.id for l in m.locations}
    created, unplaced, errors = [], [], []
    for i, r in enumerate(rows, 2):
        nm = str(r.get("name") or r.get("location") or r.get("location name") or "").strip()
        if not nm:
            errors.append(f"Row {i}: missing name")
            continue
        lid = str(r.get("id") or r.get("location id") or f"LOC-{len(m.locations) + len(created) + 1:02d}").strip()
        while lid in existing:
            lid = lid + "-1"
        try:
            pers = int(float(r.get("personnel") or r.get("occupancy") or r.get("persons") or 1))
        except ValueError:
            errors.append(f"Row {i}: invalid personnel count")
            continue
        base = dict(id=lid, name=nm, personnel=pers, level=str(r.get("level") or r.get("floor") or "L0"),
                    category=str(r.get("category") or "normal"),
                    assigned_destination=(str(r.get("assigned_destination") or r.get("destination") or "") or None),
                    start_delay_s=float(r.get("start_delay_s") or 0))
        x, y = r.get("x"), r.get("y")
        if x in (None, "") or y in (None, ""):
            unplaced.append(base)
            continue
        try:
            x, y = float(x), float(y)
        except ValueError:
            errors.append(f"Row {i}: invalid coordinates")
            continue
        if coord_units == "metres":
            x, y = x / mpu, y / mpu
        loc = Location(x=x, y=y, **base)
        m.locations.append(loc)
        existing.add(lid)
        created.append(loc.model_dump())
    store.save_model(pid, did, m)
    d.model_version += 1
    store.save_drawing(d)
    store.audit(pid, "locations.import", f"{len(created)} placed, {len(unplaced)} awaiting placement", drawing_id=did)
    return dict(created=created, unplaced=unplaced, errors=errors, version=d.model_version)


# ---------------------------------------------------------------------------
# Calculations
# ---------------------------------------------------------------------------


class CalcRequest(BaseModel):
    closed_edges: list[str] = []
    closed_nodes: list[str] = []
    unavailable_destinations: list[str] = []
    location_ids: Optional[list[str]] = None
    label: str = ""
    save: bool = True
    settings: Optional[Settings] = None


def _ctx(pid, did, settings_override=None):
    p = _404(store.get_project, pid)
    d = _404(store.get_drawing, pid, did)
    m = store.get_model(pid, did)
    s = settings_override or p.settings
    ref = dict(id=d.id, revision_label=d.revision_label, filename=d.filename, page_index=d.page_index,
               model_version=d.model_version, title=d.meta.title, drawing_number=d.meta.drawing_number)
    return p, d, m, s, ref


def _ov(req) -> Overrides:
    return Overrides(set(req.closed_edges), set(req.closed_nodes), set(req.unavailable_destinations))


def _run_calc(pid, did, req: CalcRequest) -> dict:
    p, d, m, s, ref = _ctx(pid, did, req.settings)
    run = calculate(m, d.calibration, s, _ov(req), ref, req.location_ids)
    verification.apply_gate_to_run(run, verification.gate(d, m))
    run["kind"] = "calculation"
    # immutable snapshot of exactly what was calculated (Phase 1: reports are rebuilt from this, never from the live model)
    run["model_snapshot"] = m.model_dump()
    run["label"] = req.label or ("Closure scenario" if (req.closed_edges or req.closed_nodes or req.unavailable_destinations) else "")
    if req.save:
        store.save_run(pid, run)
        store.audit(pid, "calculation.run", f"Rev {d.revision_label}: {run['summary']['valid_routes']}/{run['summary']['total_locations']} routes, "
                    f"max {run['summary']['max_time_s']} s", drawing_id=did, run_id=run["id"])
    return run


@app.post("/api/projects/{pid}/drawings/{did}/calculate")
def run_calculation(pid: str, did: str, req: CalcRequest):
    return _run_calc(pid, did, req)


class PointReq(BaseModel):
    x: float
    y: float
    level: str = "L0"
    category: str = "normal"
    closed_edges: list[str] = []
    unavailable_destinations: list[str] = []


@app.post("/api/projects/{pid}/drawings/{did}/route-from-point")
def point_route(pid: str, did: str, req: PointReq):
    p, d, m, s, _ = _ctx(pid, did)
    return route_from_point(m, d.calibration, s, req.x, req.y, req.level, req.category,
                            Overrides(set(req.closed_edges), set(), set(req.unavailable_destinations)))


class HeatReq(BaseModel):
    category: str = "normal"
    include_pre_movement: bool = False
    closed_edges: list[str] = []
    unavailable_destinations: list[str] = []


@app.post("/api/projects/{pid}/drawings/{did}/heatmap")
def run_heatmap(pid: str, did: str, req: HeatReq):
    p, d, m, s, _ = _ctx(pid, did)
    return heatmap(m, d.calibration, s, Overrides(set(req.closed_edges), set(), set(req.unavailable_destinations)),
                   req.category, req.include_pre_movement)


@app.post("/api/projects/{pid}/drawings/{did}/simulate")
def run_simulation(pid: str, did: str, req: CalcRequest):
    p, d, m, s, ref = _ctx(pid, did, req.settings)
    res = simulate(m, d.calibration, s, _ov(req))
    g = verification.gate(d, m)
    if g["required"] and not g["verified"]:
        res["provisional"] = True
        res.setdefault("warnings", []).insert(0, f"PROVISIONAL – the drawing check has not been completed for model version "
                                                 f"{g['model_version']}.")
    res["drawing_check"] = g
    res.update(kind="simulation", created_at=now(), drawing=ref, label=req.label,
               engine=dict(name=ENGINE_NAME, version=ENGINE_VERSION),
               model_hash=model_hash(m), model_snapshot=m.model_dump(),
               calibration=d.calibration.model_dump(), settings=s.model_dump(),
               summary=dict(population=res["population"], evacuated=res["evacuated"],
                            stranded=res["stranded_persons"], complete=res["complete"],
                            provisional=res["provisional"], status=res["status"],
                            clearance_time_s=res["clearance_time_s"],
                            evacuated_clearance_time_s=res["evacuated_clearance_time_s"],
                            free_flow_max_s=res["free_flow_max_s"]),
               overrides=dict(closed_edges=req.closed_edges, unavailable_destinations=req.unavailable_destinations))
    if req.save:
        store.save_run(pid, res)
        store.audit(pid, "simulation.run", f"Rev {d.revision_label}: {res['status']}, clearance "
                    f"{res['clearance_time_s'] if res['complete'] else 'not given (incomplete)'} s, "
                    f"{res['evacuated']} of {res['population']} persons evacuated",
                    drawing_id=did, run_id=res["id"])
    return res


# ---------------------------------------------------------------------------
# Phase 4: hazard scenarios, ASET/RSET and uncertainty
# ---------------------------------------------------------------------------
class ScenarioInfo(BaseModel):
    name: str = "Scenario"
    description: str = ""
    release_time_s: float = 0.0
    weather: str = ""
    wind_from_deg: Optional[float] = None
    wind_label: str = ""
    drawing_north_deg: float = 0.0
    time_dependent: bool = True
    destination_rule: Literal["any_time", "on_arrival"] = "any_time"
    limits: Optional[list[ImpairmentLimit]] = None
    mapping: Optional[CoordinateMapping] = None


def _scenario(pid, did, sid) -> HazardScenario:
    _404(store.get_drawing, pid, did)
    return _404(store.get_scenario, pid, did, sid)


@app.get("/api/projects/{pid}/drawings/{did}/scenarios")
def list_scenarios(pid: str, did: str):
    _404(store.get_drawing, pid, did)
    return store.list_scenarios(pid, did)


@app.post("/api/projects/{pid}/drawings/{did}/scenarios")
def create_scenario(pid: str, did: str, info: ScenarioInfo):
    _404(store.get_drawing, pid, did)
    data = info.model_dump(exclude_none=True)
    sc = HazardScenario(id=new_id("hs"), **data)
    store.save_scenario(pid, did, sc)
    store.audit(pid, "scenario.create", f"Scenario '{sc.name}'", drawing_id=did, scenario_id=sc.id)
    return sc


@app.get("/api/projects/{pid}/drawings/{did}/scenarios/{sid}")
def get_scenario(pid: str, did: str, sid: str):
    return _scenario(pid, did, sid)


@app.put("/api/projects/{pid}/drawings/{did}/scenarios/{sid}")
def update_scenario(pid: str, did: str, sid: str, info: ScenarioInfo):
    sc = _scenario(pid, did, sid)
    upd = sc.model_copy(update=info.model_dump(exclude_unset=True, exclude_none=True))
    upd = HazardScenario.model_validate(upd.model_dump())
    store.save_scenario(pid, did, upd)
    store.audit(pid, "scenario.update", f"Scenario '{upd.name}' settings changed", drawing_id=did, scenario_id=sid)
    return upd


@app.delete("/api/projects/{pid}/drawings/{did}/scenarios/{sid}")
def delete_scenario(pid: str, did: str, sid: str):
    sc = _scenario(pid, did, sid)
    store.delete_scenario(pid, did, sid)
    store.audit(pid, "scenario.delete", f"Scenario '{sc.name}'", drawing_id=did, scenario_id=sid)
    return {"ok": True}


@app.post("/api/projects/{pid}/drawings/{did}/scenarios/{sid}/import")
async def import_scenario_file(pid: str, did: str, sid: str, file: UploadFile = File(...),
                               options: str = Form("{}"), replace: bool = Form(False)):
    import json as _json

    from .hazard_import import ImportError_, ImportOptions, import_file

    sc = _scenario(pid, did, sid)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large")
    try:
        opts = ImportOptions.model_validate(_json.loads(options or "{}"))
        fps, log = import_file(file.filename or "upload", data, opts)
    except (ImportError_, ValueError) as e:
        raise HTTPException(422, str(e))
    if replace:
        sc.footprints = []
        sc.source_files = []
    sc.footprints += fps
    sc.source_files.append(file.filename or "upload")
    sc.import_log.append(dict(at=now(), file=file.filename, footprints=len(fps), messages=log))
    store.save_scenario(pid, did, sc)
    store.audit(pid, "scenario.import", f"Scenario '{sc.name}': {len(fps)} footprint(s) from {file.filename}",
                drawing_id=did, scenario_id=sid)
    return dict(scenario=sc, imported=len(fps), log=log)


class TwoPointReq(BaseModel):
    file_points: list[list[float]] = Field(..., min_length=2, max_length=2)
    page_points: list[list[float]] = Field(..., min_length=2, max_length=2)
    y_up: bool = True


@app.post("/api/projects/{pid}/drawings/{did}/scenarios/{sid}/mapping/two-point")
def scenario_two_point(pid: str, did: str, sid: str, req: TwoPointReq):
    from .engine.hazard import solve_two_point

    sc = _scenario(pid, did, sid)
    d = store.get_drawing(pid, did)
    mpu = calib.require_confirmed(d.calibration)
    try:
        sc.mapping = solve_two_point(req.file_points, req.page_points, mpu, req.y_up)
    except ValueError as e:
        raise HTTPException(422, str(e))
    store.save_scenario(pid, did, sc)
    store.audit(pid, "scenario.mapping", f"Scenario '{sc.name}': two-point mapping, rotation "
                f"{sc.mapping.rotation_deg:.2f}°, scale {sc.mapping.scale:.4f}", drawing_id=did, scenario_id=sid)
    return sc


@app.get("/api/projects/{pid}/drawings/{did}/scenarios/{sid}/zones")
def scenario_zones(pid: str, did: str, sid: str):
    from .engine.hazard import HazardField

    sc = _scenario(pid, did, sid)
    d = store.get_drawing(pid, did)
    mpu = calib.require_confirmed(d.calibration)
    m = store.get_model(pid, did)
    levels = {n.level for n in m.nodes} | {l.level for l in m.locations}
    return HazardField(sc, mpu, levels).summary()


def _gate_record(rec: dict, d, m, rows_key: str) -> None:
    g = verification.gate(d, m)
    rec["drawing_check"] = g
    prov = any("provisional" in (r.get("flags") or []) for r in rec.get(rows_key) or [])
    if g["required"] and not g["verified"]:
        prov = True
        rec.setdefault("warnings", []).insert(0, f"PROVISIONAL – the drawing check has not been completed for model "
                                                 f"version {g['model_version']}.")
        for r in rec.get(rows_key) or []:
            for f in ("provisional", "drawing_not_checked"):
                if f not in r.setdefault("flags", []):
                    r["flags"].append(f)
    elif prov:
        rec.setdefault("warnings", []).insert(0, "PROVISIONAL – some routes rely on unverified geometry; not a final "
                                                 "engineering result.")
    rec["provisional"] = prov
    if "summary" in rec:
        rec["summary"]["provisional"] = prov


class ScenarioRunReq(CalcRequest):
    include_congestion: bool = True


@app.post("/api/projects/{pid}/drawings/{did}/scenarios/{sid}/assess")
def assess_scenario(pid: str, did: str, sid: str, req: ScenarioRunReq):
    from .engine.scenario import assess

    sc = _scenario(pid, did, sid)
    p, d, m, s, ref = _ctx(pid, did, req.settings)
    run = assess(m, d.calibration, s, sc, _ov(req), req.include_congestion, ref)
    _gate_record(run, d, m, "locations")
    run.update(kind="scenario", label=req.label or f"Scenario: {sc.name}", model_snapshot=m.model_dump())
    if req.save:
        store.save_run(pid, run)
        sm = run["summary"]
        store.audit(pid, "scenario.assess", f"Rev {d.revision_label}, scenario '{sc.name}': {sm['unaffected']} "
                    f"unaffected, {sm['rerouted']} rerouted, {sm['no_viable_route']} without a viable route",
                    drawing_id=did, run_id=run["id"], scenario_id=sid)
    return run


class UncertaintyReq(CalcRequest):
    scenario_id: Optional[str] = None
    include_sensitivity: bool = True


@app.post("/api/projects/{pid}/drawings/{did}/uncertainty")
def run_uncertainty(pid: str, did: str, req: UncertaintyReq):
    from .engine.uncertainty import run as run_unc

    p, d, m, s, ref = _ctx(pid, did, req.settings)
    sc = _scenario(pid, did, req.scenario_id) if req.scenario_id else None
    rec = run_unc(m, d.calibration, s, sc, _ov(req), ref, req.include_sensitivity)
    _gate_record(rec, d, m, "individual")
    rec.update(kind="uncertainty", label=req.label or ("Uncertainty" + (f" – {sc.name}" if sc else "")),
               model_snapshot=m.model_dump())
    if req.save:
        store.save_run(pid, rec)
        c = rec["clearance"]
        store.audit(pid, "uncertainty.run", f"Rev {d.revision_label}: {rec['inputs']['iterations']} runs, clearance "
                    f"P90 {c.get('p90')} s", drawing_id=did, run_id=rec["id"])
    return rec


class AgentSimReq(CalcRequest):
    monte_carlo: bool = False
    iterations: Optional[int] = None
    seed: Optional[int] = None
    compare_with_hydraulic: bool = True


@app.post("/api/projects/{pid}/drawings/{did}/agent-simulate")
def run_agent_simulation(pid: str, did: str, req: AgentSimReq):
    """Agent-based simulation (Phase 5) beside the hydraulic model, optionally repeated (Monte Carlo)."""
    from .engine.agents import run_monte_carlo, simulate_agents

    p, d, m, s, ref = _ctx(pid, did, req.settings)
    if req.seed is not None:
        s = s.model_copy(deep=True)
        s.agents.seed = req.seed
    if req.iterations is not None:
        s = s.model_copy(deep=True)
        s.agents.iterations = max(1, min(500, req.iterations))
    if req.monte_carlo:
        mc = run_monte_carlo(m, d.calibration, s, _ov(req))
        rec = mc.pop("representative")
        rec["monte_carlo"] = mc
    else:
        rec = simulate_agents(m, d.calibration, s, _ov(req))
    if req.compare_with_hydraulic:
        h = simulate(m, d.calibration, s, _ov(req))
        rec["hydraulic"] = dict(clearance_time_s=h["clearance_time_s"], mean_arrival_s=h["mean_arrival_s"],
                                evacuated=h["evacuated"], complete=h["complete"],
                                locations={x["location_id"]: x.get("congested_max_s") for x in h["locations"]})
        if h["clearance_time_s"] and rec["clearance_time_s"]:
            rec["hydraulic"]["difference_s"] = round(rec["clearance_time_s"] - h["clearance_time_s"], 1)
    g = verification.gate(d, m)
    rec["drawing_check"] = g
    if g["required"] and not g["verified"]:
        rec["provisional"] = True
        rec["warnings"].insert(0, f"PROVISIONAL – the drawing check has not been completed for model version "
                                  f"{g['model_version']}.")
        rec["status"] = rec["status"] if rec["status"].startswith("PROVISIONAL") else "PROVISIONAL · " + rec["status"]
    mc = rec.get("monte_carlo")
    rec.update(kind="agent_simulation", created_at=now(), drawing=ref,
               label=req.label or ("Agent-based simulation" + (f" ({mc['iterations']} runs)" if mc else "")),
               engine=dict(name=ENGINE_NAME, version=ENGINE_VERSION),
               model_hash=model_hash(m), model_snapshot=m.model_dump(),
               calibration=d.calibration.model_dump(), settings=s.model_dump(),
               summary=dict(population=rec["population"], evacuated=rec["evacuated"],
                            stranded=rec["stranded_persons"], complete=rec["complete"],
                            provisional=rec["provisional"], status=rec["status"],
                            clearance_time_s=rec["clearance_time_s"],
                            evacuated_clearance_time_s=rec["evacuated_clearance_time_s"],
                            p50_s=mc["clearance"]["p50"] if mc else None,
                            p90_s=mc["clearance"]["p90"] if mc else None,
                            p95_s=mc["clearance"]["p95"] if mc else None),
               overrides=dict(closed_edges=req.closed_edges, unavailable_destinations=req.unavailable_destinations))
    if req.save:
        store.save_run(pid, rec)
        store.audit(pid, "agent_simulation.run", f"Rev {d.revision_label}: {rec['status']}, clearance "
                    f"{rec['clearance_time_s'] if rec['complete'] else 'not given (incomplete)'} s"
                    + (f", P90 {mc['clearance']['p90']} s over {mc['iterations']} runs" if mc else ""),
                    drawing_id=did, run_id=rec["id"])
    return rec


@app.get("/api/projects/{pid}/runs")
def list_runs(pid: str, drawing_id: Optional[str] = None, kind: Optional[str] = None):
    _404(store.get_project, pid)
    return store.list_runs(pid, drawing_id, kind)


@app.get("/api/projects/{pid}/runs/{rid}")
def get_run(pid: str, rid: str):
    return _404(store.get_run, pid, rid)


# ---------------------------------------------------------------------------
# Phase 5: 3D plant view and video export
# ---------------------------------------------------------------------------
def _scene_for(pid: str, did: str, m: DrawingModel, cal: Calibration, scenario_id: Optional[str]) -> dict:
    from .engine import video
    from .engine.scene3d import build_scene

    mpu = calib.require_confirmed(cal)
    sc = _scenario(pid, did, scenario_id) if scenario_id else None
    scene = build_scene(m, mpu, sc)
    scene["video_export_available"] = video.ffmpeg_path() is not None
    return scene


@app.get("/api/projects/{pid}/drawings/{did}/scene3d")
def drawing_scene3d(pid: str, did: str, scenario_id: Optional[str] = None):
    """3D scene of the current drawing model (metres), optionally with a hazard scenario's zones."""
    d = _404(store.get_drawing, pid, did)
    return _scene_for(pid, did, store.get_model(pid, did), d.calibration, scenario_id)


def _agent_run(pid: str, rid: str) -> dict:
    rec = _404(store.get_run, pid, rid)
    if rec.get("kind") != "agent_simulation":
        raise HTTPException(400, "3D playback needs an agent-based simulation run")
    if not rec.get("model_snapshot") or not rec.get("calibration"):
        raise HTTPException(400, "This run has no model snapshot to draw")
    return rec


@app.get("/api/projects/{pid}/runs/{rid}/scene3d")
def run_scene3d(pid: str, rid: str, scenario_id: Optional[str] = None):
    """3D scene of the model exactly as it was when the agent run was made (the run's own snapshot)."""
    rec = _agent_run(pid, rid)
    m = DrawingModel.model_validate(rec["model_snapshot"])
    cal = Calibration.model_validate(rec["calibration"])
    scene = _scene_for(pid, rec["drawing"]["id"], m, cal, scenario_id)
    scene["run_id"] = rid
    return scene


@app.get("/api/projects/{pid}/runs/{rid}/video")
def run_video(pid: str, rid: str, format: str = "mp4", speed: Optional[float] = None,
              scenario_id: Optional[str] = None, fps: int = 20, width: int = 1280, height: int = 720):
    """Headless video (MP4 or WebM) of an agent run's playback, drawn on the server with ffmpeg."""
    from .engine import video

    rec = _agent_run(pid, rid)
    if format not in ("mp4", "webm"):
        raise HTTPException(400, "format must be mp4 or webm")
    fps = max(5, min(30, fps))
    width, height = max(320, min(1920, width)), max(240, min(1080, height))
    m = DrawingModel.model_validate(rec["model_snapshot"])
    cal = Calibration.model_validate(rec["calibration"])
    scene = _scene_for(pid, rec["drawing"]["id"], m, cal, scenario_id)
    title = f"Rev {rec['drawing'].get('revision_label', '')} · {rec.get('label', '')}"
    try:
        data = video.render_video(scene, rec, format, speed, fps, width, height, title=title)
    except video.VideoUnavailable as exc:
        raise HTTPException(501, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    store.audit(pid, "agent_simulation.video", f"{format.upper()} export of run {rid}"
                + (f" with scenario {scenario_id}" if scenario_id else ""), drawing_id=rec["drawing"]["id"], run_id=rid)
    fn = f"evaq-run-{rid}.{format}"
    return Response(data, media_type="video/mp4" if format == "mp4" else "video/webm",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"'})


# ---------------------------------------------------------------------------
# Revisions
# ---------------------------------------------------------------------------


class CompareReq(BaseModel):
    base_id: str
    revised_id: str


def _compare(pid: str, base_id: str, rev_id: str) -> dict:
    p = _404(store.get_project, pid)
    b = _404(store.get_drawing, pid, base_id)
    r = _404(store.get_drawing, pid, rev_id)
    mb, mr = store.get_model(pid, base_id), store.get_model(pid, rev_id)
    da, db = ingest.open_pdf(store.pdf_path(pid, base_id)), ingest.open_pdf(store.pdf_path(pid, rev_id))
    ia, za = ingest.render_page(da[b.page_index], 100)
    ib, _ = ingest.render_page(db[r.page_index], 100)
    da.close()
    db.close()
    vis = visual_diff(ia, ib, p.settings.diff_colors, za)
    mpu = b.calibration.metres_per_unit or r.calibration.metres_per_unit or 1.0
    nd = network_diff(mb, mr, tol=max(0.5 / mpu, 1.0))
    run_b = _run_calc(pid, base_id, CalcRequest(label=f"Comparison baseline Rev {b.revision_label}"))
    run_r = _run_calc(pid, rev_id, CalcRequest(label=f"Comparison revised Rev {r.revision_label}"))
    res = compare_results(run_b, run_r, mb, mr, nd)
    cmp = dict(
        id=new_id("c"), created_at=now(),
        base=dict(id=b.id, revision_label=b.revision_label, filename=b.filename, run_id=run_b["id"], summary=run_b["summary"]),
        revised=dict(id=r.id, revision_label=r.revision_label, filename=r.filename, run_id=run_r["id"], summary=run_r["summary"]),
        visual=dict(registration=vis["registration"], stats=vis["stats"], regions=vis["regions"], zoom=za,
                    width=ia.shape[1], height=ia.shape[0]),
        network=nd, results=res, colors=p.settings.diff_colors.model_dump(),
    )
    store.save_comparison(pid, cmp, vis["overlay_png"])
    store.audit(pid, "revision.compare", f"Rev {b.revision_label} → Rev {r.revision_label}: {res['summary']}", comparison_id=cmp["id"])
    return cmp


@app.post("/api/projects/{pid}/compare")
def compare(pid: str, req: CompareReq):
    return _compare(pid, req.base_id, req.revised_id)


@app.get("/api/projects/{pid}/comparisons")
def list_comparisons(pid: str):
    _404(store.get_project, pid)
    return store.list_comparisons(pid)


@app.get("/api/projects/{pid}/comparisons/{cid}")
def get_comparison(pid: str, cid: str):
    return _404(store.get_comparison, pid, cid)


@app.get("/api/projects/{pid}/comparisons/{cid}/overlay.png")
def comparison_overlay(pid: str, cid: str):
    f = _404(store.comparison_png, pid, cid)
    if not f.exists():
        raise HTTPException(404, "No overlay")
    return FileResponse(f, media_type="image/png")


@app.post("/api/projects/{pid}/drawings/{did}/approve")
def approve(pid: str, did: str):
    p = _404(store.get_project, pid)
    d = _404(store.get_drawing, pid, did)
    calib.require_confirmed(d.calibration)
    g = verification.gate(d, store.get_model(pid, did))
    if g["required"] and not g["verified"]:
        raise HTTPException(409, "This revision was read automatically from the drawing. Complete the drawing check "
                                 "for the current model version before approving it.")
    for o in store.list_drawings(pid):
        if o.id != did and o.status == "approved":
            o.status = "superseded"
            store.save_drawing(o)
    d.status, d.approved_at = "approved", now()
    store.save_drawing(d)
    p.active_drawing_id = did
    store.save_project(p)
    store.audit(pid, "revision.approve", f"Rev {d.revision_label} approved – navigation graph rebuilt", drawing_id=did)
    run = _run_calc(pid, did, CalcRequest(label=f"Approved Rev {d.revision_label}"))
    cmp = None
    if d.parent_id:
        try:
            cmp = _compare(pid, d.parent_id, did)
        except (HTTPException, calib.CalibrationError):
            cmp = None
    return dict(drawing=d.model_dump(), run_id=run["id"], comparison_id=cmp["id"] if cmp else None)


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def _check_record(rec: dict, what: str) -> None:
    if rec.get("content_hash") and not verify_run(rec):
        raise HTTPException(409, f"{what} {rec.get('id')} has been altered since it was saved – it cannot be reported")


def _report_ctx(pid, drawing_id, run_id, comparison_id, simulation_id, pin: Optional[ReportRevision] = None):
    """Assemble a report strictly from one calculation run and the records that belong to it.

    * A report for drawing X may only use a calculation run of drawing X
      (run_id alone selects the run's own drawing).
    * A simulation is only included when it belongs to the same drawing and was
      made from the same model (same model hash) as the run.
    * Drawings, network images and the heatmap are rebuilt from the run's own
      model snapshot, settings and calibration – never from the live model – so
      a report on a stored run always shows what was calculated.
    """
    p = _404(store.get_project, pid)
    if pin is not None:  # an issued report revision fixes every record it was raised on
        drawing_id, run_id, comparison_id, simulation_id = pin.drawing_id, pin.run_id, pin.comparison_id, pin.simulation_id
    run = _404(store.get_run, pid, run_id) if run_id else None
    if run is not None and run.get("kind", "calculation") != "calculation":
        raise HTTPException(409, f"Run {run_id} is a {run.get('kind')} record, not a calculation run")
    did = drawing_id or (run["drawing"].get("id") if run else None) or p.active_drawing_id
    if not did:
        raise HTTPException(400, "No drawing")
    d = _404(store.get_drawing, pid, did)
    if run is not None and run["drawing"].get("id") != did:
        raise HTTPException(
            409,
            f"Calculation run {run['id']} belongs to drawing Rev {run['drawing'].get('revision_label')} "
            f"({run['drawing'].get('id')}), not Rev {d.revision_label} ({did}). A report must use a run of its own revision.",
        )
    current_hash = model_hash(store.get_model(pid, did))
    if run is None:
        run = store.latest_run(pid, did)
        if run is not None and run.get("model_hash") != current_hash:
            run = None  # latest run is stale – the model changed after it was calculated
        if run is None:
            run = _run_calc(pid, did, CalcRequest(label="Report"))
    _check_record(run, "Calculation run")
    if run.get("model_snapshot") is not None:
        m = DrawingModel.model_validate(run["model_snapshot"])
    elif run.get("model_hash") == current_hash:
        m = store.get_model(pid, did)
    else:
        raise HTTPException(409, f"Run {run['id']} has no stored model snapshot and the drawing model has changed since "
                                 "it was calculated – re-run the calculation to report it")
    notes: list[str] = []
    if simulation_id:
        sim = _404(store.get_run, pid, simulation_id)
        if sim.get("kind") != "simulation":
            raise HTTPException(409, f"Record {simulation_id} is not a simulation")
        if sim["drawing"].get("id") != did:
            raise HTTPException(409, f"Simulation {sim['id']} belongs to drawing Rev {sim['drawing'].get('revision_label')}, "
                                     f"not Rev {d.revision_label} – it cannot be included in this report")
        if sim.get("model_hash") and sim["model_hash"] != run["model_hash"]:
            raise HTTPException(409, f"Simulation {sim['id']} was made from a different model version than calculation run "
                                     f"{run['id']} – re-run the simulation for this run")
    elif pin is not None:
        sim = None
    else:
        sim = store.latest_run(pid, did, "simulation")
        if sim is not None and sim.get("model_hash") != run["model_hash"]:
            notes.append("The latest simulation for this drawing was made from a different model version and is not included.")
            sim = None
    if sim is not None:
        _check_record(sim, "Simulation")
    cmp = _404(store.get_comparison, pid, comparison_id) if comparison_id else None
    if cmp is not None and did not in (cmp["revised"]["id"], cmp["base"]["id"]):
        raise HTTPException(409, f"Comparison {comparison_id} does not involve drawing Rev {d.revision_label}")
    if cmp is None and pin is None:
        for c in store.list_comparisons(pid):
            if c["revised"]["id"] == did or c["base"]["id"] == did:
                cmp = store.get_comparison(pid, c["id"])
                break
    # Phase 4: latest scenario assessment per scenario and latest uncertainty run, only when made from the
    # same drawing and the same model version as the calculation run.
    scenario_runs, seen = [], set()
    scenario_metas = ([{"id": i} for i in pin.scenario_run_ids] if pin is not None
                      else store.list_runs(pid, did, "scenario"))
    for meta in scenario_metas:
        rec = _404(store.get_run, pid, meta["id"])
        sid = (rec.get("scenario") or {}).get("id")
        if sid in seen:
            continue
        seen.add(sid)
        if rec.get("model_hash") != run["model_hash"]:
            notes.append(f"Scenario run {rec['id']} was made from a different model version and is not included.")
            continue
        _check_record(rec, "Scenario run")
        scenario_runs.append(rec)
    unc = None
    unc_metas = (([{"id": pin.uncertainty_run_id}] if pin.uncertainty_run_id else []) if pin is not None
                 else store.list_runs(pid, did, "uncertainty"))
    for meta in unc_metas:
        rec = _404(store.get_run, pid, meta["id"])
        if rec.get("model_hash") != run["model_hash"]:
            notes.append(f"Uncertainty run {rec['id']} was made from a different model version and is not included.")
            break
        _check_record(rec, "Uncertainty run")
        unc = rec
        break
    hm = None
    try:
        hm = heatmap(m, Calibration.model_validate(run["calibration"]), Settings.model_validate(run["settings"]))
    except calib.CalibrationError:
        pass
    cbase = None
    if cmp:
        try:
            cbase = store.get_drawing(pid, cmp["base"]["id"])
        except KeyError:
            cbase = None
    basis = dict(
        drawing_id=did, revision_label=run["drawing"].get("revision_label", d.revision_label),
        run_id=run["id"], run_content_hash=run.get("content_hash"), model_hash=run["model_hash"],
        simulation_id=sim["id"] if sim else None, simulation_content_hash=sim.get("content_hash") if sim else None,
        model_snapshot="stored with run" if run.get("model_snapshot") is not None else "live model (hash verified)",
        scenario_run_ids=[r["id"] for r in scenario_runs], uncertainty_run_id=unc["id"] if unc else None,
        notes=notes,
    )
    if pin is not None:
        if any(r.get("model_hash") != run["model_hash"] for r in scenario_runs + ([unc] if unc else [])) or \
                len(scenario_runs) != len(pin.scenario_run_ids) or bool(unc) != bool(pin.uncertainty_run_id):
            raise HTTPException(409, f"Report revision {pin.revision}: a pinned record no longer matches the calculation run")
    return dict(project=p, drawing=d, model=m, run=run, simulation=sim, comparison=cmp, heatmap=hm,
                scenario_runs=scenario_runs, uncertainty=unc,
                pdf_path=store.pdf_path(pid, did), audit=store.read_audit(pid, 60), report_basis=basis,
                comparison_png=str(store.comparison_png(pid, cmp["id"])) if cmp else None,
                comparison_base_pdf=store.pdf_path(pid, cbase.id) if cbase else None,
                comparison_base_page=cbase.page_index if cbase else 0)


def _report_name(ctx, ext: str) -> str:
    rev = ctx["report_basis"]["revision_label"]
    rr = ctx.get("report_revision")
    if rr is not None and ctx["document_control"].document_number:
        return f"{_safe_name(ctx['document_control'].document_number)}_Rev{_safe_name(rr.revision)}.{ext}"
    return f"EVAQ_{ctx['project'].info.project_number or ctx['project'].id}_Rev{rev}_{ctx['run']['id']}.{ext}"


def _safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in s)[:80] or "report"


# ---------------------------------------------------------------------------
# Phase 5: document control – branding, report revisions, prepared/checked/approved, registers
# ---------------------------------------------------------------------------

from .models import ActionItem, Branding, DocumentControl, ReferenceItem, Signoff  # noqa: E402
from .reports import content as report_content  # noqa: E402


def _find_rev(dc: DocumentControl, rev: str) -> ReportRevision:
    for r in dc.revisions:
        if r.revision == rev:
            return r
    raise HTTPException(404, f"Report revision {rev} not found")


def _doc_ctx(pid, drawing_id=None, run_id=None, comparison_id=None, simulation_id=None, revision: Optional[str] = None,
             check_snapshot: bool = True):
    _404(store.get_project, pid)
    dc = store.get_document_control(pid)
    pin = _find_rev(dc, revision) if revision else None
    ctx = _report_ctx(pid, drawing_id, run_id, comparison_id, simulation_id, pin)
    ctx["document_control"] = dc
    ctx["report_revision"] = pin
    lp = store.logo_path(pid, dc.branding.logo_file) if dc.branding.logo_file else None
    ctx["logo_path"] = str(lp) if lp and lp.exists() else None
    if pin is not None and check_snapshot:
        now_hash = report_content.snapshot_hash(report_content.snapshot_of(ctx))
        if now_hash != pin.snapshot_hash:
            raise HTTPException(409, f"Report revision {pin.revision} no longer matches the records it was raised on "
                                     "(a record has changed) – raise a new revision")
    return ctx


class DocumentControlUpdate(BaseModel):
    document_number: Optional[str] = None
    document_title: Optional[str] = None
    company_name: Optional[str] = None
    primary_color: Optional[str] = None
    accent_color: Optional[str] = None
    footer_text: Optional[str] = None
    actions: Optional[list[ActionItem]] = None
    references: Optional[list[ReferenceItem]] = None
    assumptions: Optional[list[str]] = None


@app.get("/api/projects/{pid}/document")
def get_document_control(pid: str):
    _404(store.get_project, pid)
    return store.get_document_control(pid)


@app.put("/api/projects/{pid}/document")
def put_document_control(pid: str, body: DocumentControlUpdate):
    _404(store.get_project, pid)
    dc = store.get_document_control(pid)
    upd = body.model_dump(exclude_unset=True)
    b = dc.branding.model_dump()
    for k in ("company_name", "primary_color", "accent_color", "footer_text"):
        if k in upd:
            b[k] = upd.pop(k)
    try:
        dc.branding = Branding.model_validate(b)
    except Exception as e:
        raise HTTPException(422, f"Branding: {e}")
    if "actions" in upd:
        ids = [a["id"] for a in upd["actions"]]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, "Action IDs must be unique")
    data = dc.model_dump()
    data.update(upd)
    dc = DocumentControl.model_validate(data)
    store.save_document_control(pid, dc)
    store.audit(pid, "document.update", ", ".join(sorted(body.model_dump(exclude_unset=True))))
    return dc


@app.post("/api/projects/{pid}/document/logo")
async def upload_logo(pid: str, file: UploadFile = File(...)):
    _404(store.get_project, pid)
    data = await file.read()
    if len(data) > 2 * 1024 * 1024:
        raise HTTPException(413, "Logo larger than 2 MB")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    elif data[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    else:
        raise HTTPException(400, "Logo must be a PNG or JPEG image")
    dc = store.get_document_control(pid)
    dc.branding.logo_file = store.save_logo(pid, data, ext)
    store.save_document_control(pid, dc)
    store.audit(pid, "document.logo", f"{file.filename} ({len(data)} bytes)")
    return dc


@app.get("/api/projects/{pid}/document/logo")
def get_logo(pid: str):
    dc = store.get_document_control(pid)
    if not dc.branding.logo_file:
        raise HTTPException(404, "No logo")
    f = store.logo_path(pid, dc.branding.logo_file)
    return FileResponse(f)


@app.delete("/api/projects/{pid}/document/logo")
def delete_logo(pid: str):
    dc = store.get_document_control(pid)
    dc.branding.logo_file = None
    store.save_document_control(pid, dc)
    store.audit(pid, "document.logo", "removed")
    return dc


class RevisionRequest(BaseModel):
    revision: str
    purpose: str = "Issued for review"
    drawing_id: Optional[str] = None
    run_id: Optional[str] = None
    simulation_id: Optional[str] = None
    comparison_id: Optional[str] = None


@app.post("/api/projects/{pid}/document/revisions")
def create_report_revision(pid: str, body: RevisionRequest):
    _404(store.get_project, pid)
    dc = store.get_document_control(pid)
    label = body.revision.strip()
    if not label or len(label) > 8:
        raise HTTPException(422, "Revision label must be 1 to 8 characters")
    if any(r.revision == label for r in dc.revisions):
        raise HTTPException(409, f"Report revision {label} already exists – use a new revision label")
    open_ = [r.revision for r in dc.revisions if r.status not in ("approved", "superseded")]
    if open_:
        raise HTTPException(409, f"Report revision {open_[0]} is still in review – approve it before raising another")
    ctx = _report_ctx(pid, body.drawing_id, body.run_id, body.comparison_id, body.simulation_id)
    snap = report_content.snapshot_of(ctx)
    rr = ReportRevision(
        revision=label, purpose=body.purpose, drawing_id=ctx["drawing"].id, run_id=ctx["run"]["id"],
        simulation_id=ctx["simulation"]["id"] if ctx.get("simulation") else None,
        comparison_id=ctx["comparison"]["id"] if ctx.get("comparison") else None,
        scenario_run_ids=[r["id"] for r in ctx.get("scenario_runs") or []],
        uncertainty_run_id=ctx["uncertainty"]["id"] if ctx.get("uncertainty") else None,
        snapshot=snap, snapshot_hash=report_content.snapshot_hash(snap), created_at=now())
    dc.revisions.append(rr)
    store.save_document_control(pid, dc)
    store.audit(pid, "document.revision", f"Report Rev {label} raised on run {rr.run_id} (snapshot {rr.snapshot_hash[:12]})")
    return rr


class SignRequest(BaseModel):
    step: Literal["prepare", "check", "approve", "return"]
    name: str = ""
    comment: str = ""


SIGN_ORDER = {"prepare": ("draft", "prepared"), "check": ("prepared", "checked"), "approve": ("checked", "approved")}


def _sign_revision(pid: str, rev: str, body: SignRequest, user=None) -> ReportRevision:
    dc = store.get_document_control(pid)
    rr = _find_rev(dc, rev)
    name = (user["name"] if user is not None else body.name).strip()
    if not name:
        raise HTTPException(422, "A name is required to sign")
    if rr.status in ("approved", "superseded"):
        raise HTTPException(409, f"Report revision {rev} is {rr.status} and cannot be changed – raise a new revision")
    _doc_ctx(pid, revision=rev)  # the pinned records must be unchanged before anyone signs
    so = Signoff(name=name, at=now(), comment=body.comment, user_id=(user or {}).get("id"))
    if body.step == "return":
        if rr.status == "draft":
            raise HTTPException(409, "Nothing to return – the revision has not been prepared")
        rr.returned.append(so)
        rr.prepared = rr.checked = None
        rr.status = "draft"
    else:
        need, to = SIGN_ORDER[body.step]
        if rr.status != need:
            raise HTTPException(409, f"Cannot {body.step}: revision {rev} is {rr.status}, it must be {need} first")
        key = lambda s: (s.user_id or s.name.strip().lower()) if s else None  # noqa: E731
        me = so.user_id or name.lower()
        if body.step == "check" and key(rr.prepared) == me:
            raise HTTPException(409, "The checker must be a different person from the preparer")
        if body.step == "approve" and key(rr.prepared) == me:
            raise HTTPException(409, "The approver must be a different person from the preparer")
        setattr(rr, {"prepare": "prepared", "check": "checked", "approve": "approved"}[body.step], so)
        rr.status = to
        if to == "approved":
            for o in dc.revisions:
                if o is not rr and o.status == "approved":
                    o.status = "superseded"
    store.save_document_control(pid, dc)
    store.audit(pid, f"document.{body.step}", f"Report Rev {rev}: {name}" + (f" – {body.comment}" if body.comment else ""))
    return rr


@app.post("/api/projects/{pid}/document/revisions/{rev}/sign")
def sign_report_revision(pid: str, rev: str, body: SignRequest):
    user = current_user.get()
    if user is not None:
        need = rbac.SIGN_STEP_ROLE[body.step]
        if not rbac.role_at_least(user["project_role"], need):
            raise HTTPException(403, f"Your role here is {user['project_role']}; to {body.step} a revision you need "
                                     f"{need} or above")
    return _sign_revision(pid, rev, body, user)


@app.get("/api/projects/{pid}/document/findings")
def document_findings(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None,
                      revision: Optional[str] = None):
    ctx = _doc_ctx(pid, drawing_id, run_id, revision=revision)
    return report_content.findings(ctx)


@app.get("/api/projects/{pid}/reports/pdf")
def report_pdf(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None,
               comparison_id: Optional[str] = None, simulation_id: Optional[str] = None, revision: Optional[str] = None):
    from .reports.pdf_report import build_pdf

    ctx = _doc_ctx(pid, drawing_id, run_id, comparison_id, simulation_id, revision)
    data = build_pdf(ctx)
    store.audit(pid, "report.pdf", f"Rev {ctx['report_basis']['revision_label']}, run {ctx['run']['id']}"
                + (f", simulation {ctx['simulation']['id']}" if ctx["simulation"] else "")
                + (f", report Rev {revision}" if revision else ""))
    fn = _report_name(ctx, "pdf")
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.get("/api/projects/{pid}/reports/xlsx")
def report_xlsx(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None,
                comparison_id: Optional[str] = None, simulation_id: Optional[str] = None, revision: Optional[str] = None):
    from .reports.tables import build_xlsx

    ctx = _doc_ctx(pid, drawing_id, run_id, comparison_id, simulation_id, revision)
    data = build_xlsx(ctx)
    store.audit(pid, "report.xlsx", f"Rev {ctx['report_basis']['revision_label']}, run {ctx['run']['id']}"
                + (f", report Rev {revision}" if revision else ""))
    fn = _report_name(ctx, "xlsx")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@app.get("/api/projects/{pid}/reports/docx")
def report_docx(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None,
                comparison_id: Optional[str] = None, simulation_id: Optional[str] = None, revision: Optional[str] = None):
    from .reports.docx_report import build_docx

    ctx = _doc_ctx(pid, drawing_id, run_id, comparison_id, simulation_id, revision)
    data = build_docx(ctx)
    store.audit(pid, "report.docx", f"Rev {ctx['report_basis']['revision_label']}, run {ctx['run']['id']}"
                + (f", report Rev {revision}" if revision else ""))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="{_report_name(ctx, "docx")}"'})


@app.get("/api/projects/{pid}/reports/plan.png")
def report_plan_png(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None,
                    revision: Optional[str] = None, dpi: float = 200):
    if not 72 <= dpi <= 400:
        raise HTTPException(422, "dpi must be between 72 and 400")
    ctx = _doc_ctx(pid, drawing_id, run_id, None, None, revision)
    return Response(report_content.plan_png(ctx, dpi), media_type="image/png",
                    headers={"Content-Disposition": f'attachment; filename="{_report_name(ctx, "png")}"'})


@app.get("/api/projects/{pid}/reports/csv")
def report_csv(pid: str, drawing_id: Optional[str] = None, run_id: Optional[str] = None):
    from .reports.tables import build_csv

    ctx = _report_ctx(pid, drawing_id, run_id, None, None)
    fn = f"EVAQ_results_Rev{ctx['report_basis']['revision_label']}_{ctx['run']['id']}.csv"
    return Response(build_csv(ctx["run"]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{fn}"'})


# ---------------------------------------------------------------------------
# Static frontend (production build)
# ---------------------------------------------------------------------------

_dist = Path(os.environ.get("EVAQ_FRONTEND_DIST", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        f = _dist / full_path
        if full_path and f.is_file() and _dist in f.resolve().parents:
            return FileResponse(f)
        return FileResponse(_dist / "index.html")
