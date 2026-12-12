import { lazy, Suspense, useEffect } from "react";
import { Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { savedCtx, useStore } from "./lib/store";
import Calculations from "./pages/Calculations";
import Dashboard from "./pages/Dashboard";
import Destinations from "./pages/Destinations";
import DrawingManager from "./pages/DrawingManager";
import Editor from "./pages/Editor";
import HeatmapPage from "./pages/HeatmapPage";
import Interpreter from "./pages/Interpreter";
import Locations from "./pages/Locations";
import Projects from "./pages/Projects";
import Reports from "./pages/Reports";
import Scenarios from "./pages/Scenarios";
import Revisions from "./pages/Revisions";
import SettingsPage from "./pages/SettingsPage";
import Simulation from "./pages/Simulation";
import AgentSimulation from "./pages/AgentSimulation";
// three.js is loaded only when the 3D view is opened
const Plant3D = lazy(() => import("./pages/Plant3D"));
import Verification from "./pages/Verification";
import Login from "./pages/Login";
import Users from "./pages/Users";
import { useAuth } from "./lib/auth";

export default function App() {
  const { ready, enabled, user, refresh } = useAuth();
  useEffect(() => { refresh(); }, [refresh]);
  if (!ready) return null;
  if (enabled && !user) return <Login />;
  return <Workspace />;
}

function Workspace() {
  const { loadProjects, openProject } = useStore();
  useEffect(() => {
    (async () => {
      await loadProjects();
      const { pid, did } = savedCtx();
      const projects = useStore.getState().projects;
      const target = projects.find((p) => p.id === pid) ? pid : projects[0]?.id;
      if (target) await openProject(target, did).catch(() => undefined);
    })();
  }, [loadProjects, openProject]);
  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => { if (useStore.getState().dirty) { e.preventDefault(); e.returnValue = ""; } };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, []);
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/projects" element={<Projects />} />
        <Route path="/drawings" element={<DrawingManager />} />
        <Route path="/interpreter" element={<Interpreter />} />
        <Route path="/verification" element={<Verification />} />
        <Route path="/editor" element={<Editor />} />
        <Route path="/locations" element={<Locations />} />
        <Route path="/destinations" element={<Destinations />} />
        <Route path="/calculations" element={<Calculations />} />
        <Route path="/simulation" element={<Simulation />} />
        <Route path="/agents" element={<AgentSimulation />} />
        <Route path="/view3d" element={<Suspense fallback={<div className="p-6 text-sm text-slate-500">Loading the 3D view…</div>}><Plant3D /></Suspense>} />
        <Route path="/scenarios" element={<Scenarios />} />
        <Route path="/revisions" element={<Revisions />} />
        <Route path="/heatmap" element={<HeatmapPage />} />
        <Route path="/reports" element={<Reports />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/users" element={<Users />} />
      </Routes>
    </Layout>
  );
}
