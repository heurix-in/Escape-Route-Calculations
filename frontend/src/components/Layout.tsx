import clsx from "clsx";
import {
  Activity, Box, Footprints, BarChart3, Building2, Calculator, CheckCircle2, ChevronDown, Compass, FileStack, Flag, FolderKanban,
  GitCompareArrows, LayoutDashboard, Loader2, LogOut, Save, UserCog, ScanSearch, Settings, ShieldCheck, Spline, Users, XCircle, Info, Flame, Siren,
} from "lucide-react";
import type { ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { useAuth } from "../lib/auth";
import { useStore } from "../lib/store";
import { CalStatus } from "./ui";

const NAV: { to: string; label: string; icon: ReactNode }[] = [
  { to: "/", label: "Dashboard", icon: <LayoutDashboard size={17} /> },
  { to: "/projects", label: "Projects", icon: <FolderKanban size={17} /> },
  { to: "/drawings", label: "Drawing Manager", icon: <FileStack size={17} /> },
  { to: "/interpreter", label: "Layout Interpreter", icon: <ScanSearch size={17} /> },
  { to: "/verification", label: "Drawing Check", icon: <ShieldCheck size={17} /> },
  { to: "/editor", label: "Escape Route Editor", icon: <Spline size={17} /> },
  { to: "/locations", label: "Personnel Locations", icon: <Users size={17} /> },
  { to: "/destinations", label: "Safe Destinations", icon: <Flag size={17} /> },
  { to: "/calculations", label: "Route Calculations", icon: <Calculator size={17} /> },
  { to: "/simulation", label: "Evacuation Simulation", icon: <Activity size={17} /> },
  { to: "/agents", label: "Agent-Based Simulation", icon: <Footprints size={17} /> },
  { to: "/view3d", label: "3D Plant View", icon: <Box size={17} /> },
  { to: "/scenarios", label: "Hazard Scenarios", icon: <Siren size={17} /> },
  { to: "/revisions", label: "Revision Comparison", icon: <GitCompareArrows size={17} /> },
  { to: "/heatmap", label: "Heatmap Analysis", icon: <Flame size={17} /> },
  { to: "/reports", label: "Engineering Reports", icon: <BarChart3 size={17} /> },
  { to: "/settings", label: "Settings", icon: <Settings size={17} /> },
];

export default function Layout({ children }: { children: ReactNode }) {
  const st = useStore();
  const { project, drawings, drawing, dirty, busy, toasts } = st;
  const auth = useAuth();
  const nav = auth.enabled ? [...NAV, { to: "/users", label: "Users & Audit", icon: <UserCog size={17} /> }] : NAV;
  return (
    <div className="h-screen flex bg-canvas text-slate-800">
      <aside className="w-60 shrink-0 bg-navy text-slate-300 flex flex-col">
        <div className="px-5 py-4 flex items-center gap-2.5 border-b border-white/5">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-teal to-deep grid place-items-center shadow-lg">
            <Compass size={20} className="text-white" />
          </div>
          <div>
            <div className="text-white font-bold tracking-wide leading-none">EVAQ</div>
            <div className="text-[10px] text-slate-400 mt-1 leading-tight">Escape Route &amp; Evacuation<br />Time Analysis</div>
          </div>
        </div>
        <nav className="flex-1 overflow-y-auto py-3 px-2.5 space-y-0.5">
          {nav.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}
              className={({ isActive }) => clsx("flex items-center gap-2.5 px-3 py-2 rounded-lg text-[13px] transition-colors",
                isActive ? "bg-white/10 text-white font-medium shadow-inner" : "hover:bg-white/5 hover:text-white")}>
              {({ isActive }) => <><span className={isActive ? "text-teal" : ""}>{n.icon}</span>{n.label}</>}
            </NavLink>
          ))}
        </nav>
        <div className="p-3 text-[10px] text-slate-500 border-t border-white/5">evaq-engine 1.0.0 · results are engineering estimates – verify inputs</div>
      </aside>
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="h-14 shrink-0 bg-white border-b border-slate-200 flex items-center gap-3 px-5">
          <Building2 size={17} className="text-deep" />
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-navy truncate">{project ? project.info.name : "No project selected"}</div>
            <div className="text-[11px] text-slate-500 truncate">{project?.info.facility}</div>
          </div>
          {project && (
            <div className="relative ml-4">
              <select className="appearance-none text-[13px] border border-slate-300 rounded-lg pl-3 pr-8 py-1.5 bg-white"
                value={drawing?.id || ""} onChange={async (e) => {
                  if (dirty && !confirm("Discard unsaved drawing annotations?")) return;
                  await st.openDrawing(e.target.value);
                }}>
                {drawings.length === 0 && <option value="">No drawings</option>}
                {drawings.map((d) => (
                  <option key={d.id} value={d.id}>Rev {d.revision_label} · {d.filename}{d.status === "approved" ? " ✓" : d.status === "superseded" ? " (superseded)" : ""}</option>
                ))}
              </select>
              <ChevronDown size={14} className="absolute right-2.5 top-2.5 pointer-events-none text-slate-500" />
            </div>
          )}
          {drawing && <CalStatus status={drawing.calibration.status} />}
          <div className="ml-auto flex items-center gap-3">
            {busy && <span className="flex items-center gap-1.5 text-xs text-slate-500"><Loader2 size={14} className="animate-spin" />Working…</span>}
            {auth.enabled && auth.user && (
              <span className="flex items-center gap-2 text-[12px] text-slate-600">
                <span title={auth.user.username}>{auth.user.name} · {auth.user.role}</span>
                <button title="Sign out" className="text-slate-400 hover:text-navy" onClick={() => { if (!dirty || confirm("Discard unsaved drawing annotations?")) auth.logout(); }}><LogOut size={15} /></button>
              </span>
            )}
            {drawing && (
              <button onClick={() => st.saveModel()} disabled={!dirty}
                className={clsx("flex items-center gap-1.5 text-[13px] px-3 py-1.5 rounded-lg", dirty ? "bg-teal text-white hover:bg-teal-600" : "text-slate-400")}>
                <Save size={14} />{dirty ? "Save changes" : "Saved"}
              </button>
            )}
          </div>
        </header>
        <main className="flex-1 min-h-0 overflow-auto p-5">{children}</main>
      </div>
      <div className="fixed bottom-4 right-4 z-[60] space-y-2 w-96">
        {toasts.map((t) => (
          <div key={t.id} onClick={() => st.dismiss(t.id)}
            className={clsx("flex items-start gap-2 rounded-xl shadow-xl px-4 py-3 text-[13px] cursor-pointer border",
              t.kind === "error" ? "bg-red-50 border-red-200 text-red-800" : t.kind === "ok" ? "bg-white border-green-200 text-slate-800" : "bg-white border-slate-200")}>
            {t.kind === "error" ? <XCircle size={16} className="text-bad shrink-0 mt-0.5" /> : t.kind === "ok" ? <CheckCircle2 size={16} className="text-ok shrink-0 mt-0.5" /> : <Info size={16} className="text-deep shrink-0 mt-0.5" />}
            <span>{t.text}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
