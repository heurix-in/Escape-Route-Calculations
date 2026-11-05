import { FolderOpen, Plus, Sparkles, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Button, Card, Field, Input, Modal, PageHeader } from "../components/ui";
import { api } from "../lib/api";
import { guard, useStore } from "../lib/store";
import type { ProjectInfo } from "../lib/types";

const EMPTY: ProjectInfo = { name: "", facility: "", client: "", location: "", project_number: "", engineer: "", description: "" };

export default function Projects() {
  const st = useStore();
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  const [info, setInfo] = useState<ProjectInfo>(EMPTY);
  const [edit, setEdit] = useState<ProjectInfo | null>(null);
  useEffect(() => { st.loadProjects(); }, []);
  useEffect(() => { setEdit(st.project ? { ...st.project.info } : null); }, [st.project?.id]);

  const create = async () => {
    const p = await guard(() => api.createProject(info), "Project created");
    if (p) { setOpen(false); setInfo(EMPTY); await st.loadProjects(); await st.openProject(p.id); nav("/drawings"); }
  };
  const fields: [keyof ProjectInfo, string][] = [["name", "Project name"], ["project_number", "Project number"], ["facility", "Facility"], ["location", "Location"], ["client", "Client"], ["engineer", "Responsible engineer"]];

  return (
    <div className="space-y-4 max-w-6xl">
      <PageHeader title="Projects" subtitle="Facilities and studies. Each project holds drawing revisions, calculation settings and results."
        actions={<>
          <Button icon={<Sparkles size={14} />} onClick={async () => { const r = await guard(() => api.demo(), "Demo project created"); if (r) { await st.loadProjects(); await st.openProject(r.project.id, r.drawings.A); } }}>Demo plant</Button>
          <Button variant="primary" icon={<Plus size={14} />} onClick={() => setOpen(true)}>New project</Button>
        </>} />
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-4">
        <Card title="All projects" className="lg:col-span-3" pad={false}>
          <table className="tbl">
            <thead><tr><th>Project</th><th>Facility</th><th>No.</th><th>Updated</th><th></th></tr></thead>
            <tbody>
              {st.projects.map((p) => (
                <tr key={p.id} className={p.id === st.projectId ? "[&>td]:bg-teal-50" : ""}>
                  <td className="font-medium text-navy">{p.info.name}{p.id === st.projectId && <Badge tone="teal" className="ml-2">active</Badge>}</td>
                  <td>{p.info.facility}</td>
                  <td className="font-mono text-[11px]">{p.info.project_number}</td>
                  <td>{new Date(p.updated_at).toLocaleString()}</td>
                  <td className="text-right whitespace-nowrap">
                    <Button size="sm" variant="ghost" icon={<FolderOpen size={13} />} onClick={() => st.openProject(p.id)}>Open</Button>
                    <Button size="sm" variant="ghost" icon={<Trash2 size={13} />} onClick={async () => {
                      if (!confirm(`Delete project "${p.info.name}" with all drawings and results?`)) return;
                      await guard(() => api.deleteProject(p.id), "Project deleted");
                      await st.loadProjects();
                      if (p.id === st.projectId) await st.openProject(undefined);
                    }} />
                  </td>
                </tr>
              ))}
              {st.projects.length === 0 && <tr><td colSpan={5} className="text-center text-slate-500 py-8">No projects yet</td></tr>}
            </tbody>
          </table>
        </Card>
        <Card title="Project & facility information" className="lg:col-span-2" actions={edit && st.project && (
          <Button size="sm" variant="primary" onClick={async () => { await guard(() => api.updateProject(st.project!.id, edit), "Project updated"); st.refreshProject(); st.loadProjects(); }}>Save</Button>)}>
          {edit ? (
            <div className="grid grid-cols-2 gap-3">
              {fields.map(([k, l]) => <Field key={k} label={l}><Input value={edit[k]} onChange={(e) => setEdit({ ...edit, [k]: e.target.value })} /></Field>)}
              <Field label="Description" className="col-span-2"><textarea className="w-full border border-slate-300 rounded-lg p-2 text-[13px]" rows={3} value={edit.description} onChange={(e) => setEdit({ ...edit, description: e.target.value })} /></Field>
            </div>
          ) : <p className="text-[13px] text-slate-500">Open a project to edit its information.</p>}
        </Card>
      </div>
      <Modal open={open} onClose={() => setOpen(false)} title="New project" footer={<><Button onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" disabled={!info.name} onClick={create}>Create project</Button></>}>
        <div className="grid grid-cols-2 gap-3">
          {fields.map(([k, l]) => <Field key={k} label={l}><Input value={info[k]} onChange={(e) => setInfo({ ...info, [k]: e.target.value })} /></Field>)}
        </div>
      </Modal>
    </div>
  );
}
