import type { HazardScenario, BulkRequest, CalcRun, Verification, Drawing, DrawingModel, Heatmap, Project, ProjectInfo, RouteResult, RunListItem, Settings } from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) { super(message); }
}

async function req<T>(method: string, url: string, body?: unknown, isForm = false): Promise<T> {
  // X-EVAQ marks requests made by the EVAQ app itself (cross-site protection when sign-in is on)
  const init: RequestInit = { method, headers: { "X-EVAQ": "1" }, credentials: "same-origin" };
  if (body !== undefined) {
    if (isForm) init.body = body as FormData;
    else { init.body = JSON.stringify(body); (init.headers as Record<string, string>)["Content-Type"] = "application/json"; }
  }
  const r = await fetch(url, init);
  if (!r.ok) {
    let msg = r.statusText, code;
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); code = j.code; } catch { /* ignore */ }
    if (r.status === 401 && code === "auth_required") window.dispatchEvent(new Event("evaq:auth-required"));
    throw new ApiError(r.status, msg, code);
  }
  const ct = r.headers.get("content-type") || "";
  return (ct.includes("json") ? r.json() : (r.blob() as unknown)) as Promise<T>;
}

const P = (pid: string) => `/api/projects/${pid}`;
const D = (pid: string, did: string) => `${P(pid)}/drawings/${did}`;

export const api = {
  health: () => req<any>("GET", "/api/health"),
  // sign-in, users, project roles, audit (Phase 5; only when the server runs with EVAQ_AUTH=1)
  authStatus: () => req<any>("GET", "/api/auth/status"),
  login: (username: string, password: string) => req<any>("POST", "/api/auth/login", { username, password }),
  logout: () => req<any>("POST", "/api/auth/logout"),
  changePassword: (old_password: string, new_password: string) => req<any>("POST", "/api/auth/password", { old_password, new_password }),
  users: () => req<any[]>("GET", "/api/auth/users"),
  createUser: (body: any) => req<any>("POST", "/api/auth/users", body),
  updateUser: (uid: string, body: any) => req<any>("PATCH", `/api/auth/users/${uid}`, body),
  resetPassword: (uid: string, new_password: string) => req<any>("POST", `/api/auth/users/${uid}/password`, { new_password }),
  authAudit: (q: { user_id?: string; project_id?: string; limit?: number } = {}) =>
    req<any[]>("GET", `/api/auth/audit?${new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)]))}`),
  members: (pid: string) => req<any[]>("GET", `/api/auth/projects/${pid}/members`),
  setMember: (pid: string, user_id: string, role: string | null) => req<any[]>("PUT", `/api/auth/projects/${pid}/members`, { user_id, role }),
  dashboard: () => req<any>("GET", "/api/dashboard"),
  demo: () => req<any>("POST", "/api/demo"),
  projects: () => req<Project[]>("GET", "/api/projects"),
  project: (pid: string) => req<Project>("GET", P(pid)),
  createProject: (info: Partial<ProjectInfo>) => req<Project>("POST", "/api/projects", info),
  updateProject: (pid: string, info: ProjectInfo) => req<Project>("PUT", P(pid), info),
  deleteProject: (pid: string) => req("DELETE", P(pid)),
  settings: (pid: string) => req<Settings>("GET", `${P(pid)}/settings`),
  saveSettings: (pid: string, s: Settings) => req<Settings>("PUT", `${P(pid)}/settings`, s),
  audit: (pid: string) => req<any[]>("GET", `${P(pid)}/audit`),

  upload: (pid: string, file: File, revision_label: string, clone_from?: string, notes = "") => {
    const f = new FormData();
    f.append("file", file); f.append("revision_label", revision_label); f.append("notes", notes);
    if (clone_from) f.append("clone_from", clone_from);
    return req<{ drawing: Drawing; alignment: any }>("POST", `${P(pid)}/drawings`, f, true);
  },
  drawing: (pid: string, did: string) => req<{ drawing: Drawing; analysis: any }>("GET", D(pid, did)),
  patchDrawing: (pid: string, did: string, body: any) => req<Drawing>("PATCH", D(pid, did), body),
  deleteDrawing: (pid: string, did: string) => req("DELETE", D(pid, did)),
  pdfUrl: (pid: string, did: string) => `${D(pid, did)}/pdf`,
  pngUrl: (pid: string, did: string, dpi = 100, page?: number) => `${D(pid, did)}/page.png?dpi=${dpi}${page !== undefined ? `&page=${page}` : ""}`,
  model: (pid: string, did: string) => req<{ model: DrawingModel; version: number }>("GET", `${D(pid, did)}/model`),
  saveModel: (pid: string, did: string, model: DrawingModel, version?: number, note = "") =>
    req<{ version: number }>("PUT", `${D(pid, did)}/model`, { model, version, note }),
  calibrate: (pid: string, did: string, body: any) => req<any>("POST", `${D(pid, did)}/calibration`, body),
  approve: (pid: string, did: string) => req<any>("POST", `${D(pid, did)}/approve`),

  detectGreen: (pid: string, did: string, body: any) => req<any>("POST", `${D(pid, did)}/interpret/green-routes`, body),
  generateWalkable: (pid: string, did: string, body: any) => req<any>("POST", `${D(pid, did)}/interpret/walkable`, body),
  features: (pid: string, did: string) => req<any>("POST", `${D(pid, did)}/interpret/features`),
  readPlotPlan: (pid: string, did: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/interpret/auto`, { apply: true, ...body }),
  connectPoints: (pid: string, did: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/interpret/connect`, body),
  verification: (pid: string, did: string) => req<Verification>("GET", `${D(pid, did)}/verification`),
  bulkReview: (pid: string, did: string, body: BulkRequest) => req<{ changed: any; version: number }>("POST", `${D(pid, did)}/verification/bulk`, body),
  verifyDrawing: (pid: string, did: string, body: { note: string; acknowledge_review_items: boolean; version?: number }) =>
    req<any>("POST", `${D(pid, did)}/verification/verify`, body),
  importLocations: (pid: string, did: string, file: File, coord_units: string, replace: boolean) => {
    const f = new FormData();
    f.append("file", file); f.append("coord_units", coord_units); f.append("replace", String(replace));
    return req<any>("POST", `${D(pid, did)}/locations/import`, f, true);
  },

  calculate: (pid: string, did: string, body: any = {}) => req<CalcRun>("POST", `${D(pid, did)}/calculate`, body),
  routeFromPoint: (pid: string, did: string, body: any) => req<RouteResult>("POST", `${D(pid, did)}/route-from-point`, body),
  heatmap: (pid: string, did: string, body: any = {}) => req<Heatmap>("POST", `${D(pid, did)}/heatmap`, body),
  simulate: (pid: string, did: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/simulate`, body),
  agentSimulate: (pid: string, did: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/agent-simulate`, body),
  runs: (pid: string, drawing_id?: string, kind?: string) =>
    req<RunListItem[]>("GET", `${P(pid)}/runs?${drawing_id ? `drawing_id=${drawing_id}&` : ""}${kind ? `kind=${kind}` : ""}`),
  run: (pid: string, rid: string) => req<any>("GET", `${P(pid)}/runs/${rid}`),
  // Phase 5: 3D plant scene (metres) and headless video of an agent run
  drawingScene3d: (pid: string, did: string, scenario_id?: string) =>
    req<any>("GET", `${D(pid, did)}/scene3d${scenario_id ? `?scenario_id=${encodeURIComponent(scenario_id)}` : ""}`),
  runScene3d: (pid: string, rid: string, scenario_id?: string) =>
    req<any>("GET", `${P(pid)}/runs/${rid}/scene3d${scenario_id ? `?scenario_id=${encodeURIComponent(scenario_id)}` : ""}`),
  runVideo: (pid: string, rid: string, q: { format: "mp4" | "webm"; speed?: number; scenario_id?: string }) =>
    req<Blob>("GET", `${P(pid)}/runs/${rid}/video?${new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)]))}`),

  scenarios: (pid: string, did: string) => req<HazardScenario[]>("GET", `${D(pid, did)}/scenarios`),
  createScenario: (pid: string, did: string, body: Partial<HazardScenario>) => req<HazardScenario>("POST", `${D(pid, did)}/scenarios`, body),
  saveScenario: (pid: string, did: string, sid: string, body: Partial<HazardScenario>) => req<HazardScenario>("PUT", `${D(pid, did)}/scenarios/${sid}`, body),
  deleteScenario: (pid: string, did: string, sid: string) => req("DELETE", `${D(pid, did)}/scenarios/${sid}`),
  importHazard: (pid: string, did: string, sid: string, file: File, options: any, replace: boolean) => {
    const f = new FormData();
    f.append("file", file); f.append("options", JSON.stringify(options)); f.append("replace", String(replace));
    return req<{ scenario: HazardScenario; imported: number; log: any[] }>("POST", `${D(pid, did)}/scenarios/${sid}/import`, f, true);
  },
  scenarioZones: (pid: string, did: string, sid: string) => req<any>("GET", `${D(pid, did)}/scenarios/${sid}/zones`),
  assessScenario: (pid: string, did: string, sid: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/scenarios/${sid}/assess`, body),
  uncertainty: (pid: string, did: string, body: any = {}) => req<any>("POST", `${D(pid, did)}/uncertainty`, body),

  compare: (pid: string, base_id: string, revised_id: string) => req<any>("POST", `${P(pid)}/compare`, { base_id, revised_id }),
  comparisons: (pid: string) => req<any[]>("GET", `${P(pid)}/comparisons`),
  comparison: (pid: string, cid: string) => req<any>("GET", `${P(pid)}/comparisons/${cid}`),
  overlayUrl: (pid: string, cid: string) => `${P(pid)}/comparisons/${cid}/overlay.png`,
  documentControl: (pid: string) => req<any>("GET", `${P(pid)}/document`),
  saveDocumentControl: (pid: string, body: any) => req<any>("PUT", `${P(pid)}/document`, body),
  uploadLogo: (pid: string, file: File) => { const f = new FormData(); f.append("file", file); return req<any>("POST", `${P(pid)}/document/logo`, f, true); },
  deleteLogo: (pid: string) => req<any>("DELETE", `${P(pid)}/document/logo`),
  logoUrl: (pid: string) => `${P(pid)}/document/logo`,
  createReportRevision: (pid: string, body: any) => req<any>("POST", `${P(pid)}/document/revisions`, body),
  signReportRevision: (pid: string, rev: string, body: { step: string; name: string; comment?: string }) =>
    req<any>("POST", `${P(pid)}/document/revisions/${encodeURIComponent(rev)}/sign`, body),
  findings: (pid: string, q: Record<string, string | undefined>) => {
    const qs = Object.entries(q).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v!)}`).join("&");
    return req<any[]>("GET", `${P(pid)}/document/findings${qs ? `?${qs}` : ""}`);
  },
  reportUrl: (pid: string, kind: "pdf" | "xlsx" | "csv" | "docx" | "plan.png", q: Record<string, string | undefined>) => {
    const qs = Object.entries(q).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v!)}`).join("&");
    return `${P(pid)}/reports/${kind}${qs ? `?${qs}` : ""}`;
  },
};
