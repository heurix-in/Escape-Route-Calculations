import clsx from "clsx";
import { ArrowDownUp, Download, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "../lib/api";
import { fmt, useStore } from "../lib/store";
import type { CalcRun, RouteResult } from "../lib/types";
import { Badge, Button, Select, StatusBadge } from "./ui";

type Key = "location_id" | "name" | "personnel" | "destination_name" | "distance_m" | "walk_time_s" | "vertical_time_s" | "additional_delay_s" | "total_time_s" | "verdict" | "common_path_m" | "dead_end_m";

const VERDICT_TONE = { pass: "ok", fail: "bad", review: "warn", not_assessed: "slate" } as const;
export function VerdictBadge({ v }: { v?: string }) {
  if (!v) return <Badge>–</Badge>;
  return <Badge tone={(VERDICT_TONE as any)[v] || "slate"}>{v.replace("_", " ").toUpperCase()}</Badge>;
}
const VERDICT_ORDER: Record<string, number> = { fail: 0, review: 1, pass: 2, not_assessed: 3 };

export default function ResultsTable({ run, impacts, compact }: { run: CalcRun; impacts?: Record<string, { label: string; tone: "ok" | "warn" | "bad" | "slate" }>; compact?: boolean }) {
  const { highlight, setHighlight, projectId } = useStore();
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("all");
  const [sort, setSort] = useState<{ k: Key; asc: boolean }>({ k: "total_time_s", asc: false });

  const rows = useMemo(() => {
    let r = run.results.filter((x) => (x.name + x.location_id + (x.destination_name || "")).toLowerCase().includes(q.toLowerCase()));
    if (filter === "valid") r = r.filter((x) => x.total_time_s !== undefined);
    if (filter === "no_route") r = r.filter((x) => x.total_time_s === undefined);
    if (filter === "exceeds") r = r.filter((x) => x.flags.includes("exceeds_criteria"));
    if (filter === "single") r = r.filter((x) => x.single_route_dependent);
    if (filter === "provisional") r = r.filter((x) => x.flags.includes("provisional"));
    if (filter === "fail") r = r.filter((x) => x.assessment?.verdict === "fail");
    if (filter === "review") r = r.filter((x) => x.assessment?.verdict === "review");
    const get = (x: RouteResult) => sort.k === "verdict" ? VERDICT_ORDER[x.assessment?.verdict || "not_assessed"]
      : sort.k === "common_path_m" || sort.k === "dead_end_m" ? (x.escape as any)?.[sort.k] : (x as any)[sort.k];
    const v = (x: RouteResult) => get(x) ?? (sort.asc ? Infinity : -Infinity);
    return [...r].sort((a, b) => (v(a) < v(b) ? -1 : v(a) > v(b) ? 1 : 0) * (sort.asc ? 1 : -1));
  }, [run, q, filter, sort]);

  const H = ({ k, children, num }: { k?: Key; children: React.ReactNode; num?: boolean }) => (
    <th className={clsx(num && "text-right", k && "cursor-pointer hover:text-navy")} onClick={() => k && setSort((s) => ({ k, asc: s.k === k ? !s.asc : false }))}>
      <span className="inline-flex items-center gap-1">{children}{k && sort.k === k && <ArrowDownUp size={11} />}</span>
    </th>
  );
  const alt = (r: RouteResult) => r.independent_routes >= 2 ? <Badge tone="ok">Yes</Badge> : r.alternatives.length ? <Badge tone="warn">Shared seg.</Badge> : r.total_time_s === undefined ? <Badge>–</Badge> : <Badge tone="bad">No</Badge>;

  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-2.5 text-slate-400" />
          <input className="pl-8 pr-3 py-1.5 text-[13px] border border-slate-300 rounded-lg w-56" placeholder="Search location / destination" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <Select className="!w-48" value={filter} onChange={setFilter} options={[
          { value: "all", label: "All locations" }, { value: "valid", label: "Valid routes" }, { value: "no_route", label: "No viable route" },
          { value: "exceeds", label: "Exceeding criteria" }, { value: "single", label: "Single-route dependent" }, { value: "provisional", label: "Provisional" },
          { value: "fail", label: "Verdict: fail" }, { value: "review", label: "Verdict: review" },
        ]} />
        <span className="text-xs text-slate-500">{rows.length} of {run.results.length}</span>
        {projectId && (
          <div className="ml-auto flex gap-1.5">
            <a href={api.reportUrl(projectId, "xlsx", { drawing_id: run.drawing?.id, run_id: run.id })}><Button size="sm" icon={<Download size={13} />}>Excel</Button></a>
            <a href={api.reportUrl(projectId, "csv", { drawing_id: run.drawing?.id, run_id: run.id })}><Button size="sm" icon={<Download size={13} />}>CSV</Button></a>
          </div>
        )}
      </div>
      <div className="overflow-auto min-h-0 flex-1 border border-slate-200 rounded-lg">
        <table className="tbl">
          <thead>
            <tr>
              <H k="location_id">ID</H><H k="name">Location</H><H k="personnel" num>Pers.</H><H k="destination_name">Destination</H>
              <H k="distance_m" num>Distance m</H>
              {!compact && <><H k="walk_time_s" num>Horiz. s</H><H k="vertical_time_s" num>Vert. s</H><H k="additional_delay_s" num>Delay s</H></>}
              <H k="total_time_s" num>Total s</H><H>Alt. route (no shared segment)</H><H>Status</H>
              <H k="verdict">Verdict</H>{!compact && <><H k="common_path_m" num>Common path m</H><H k="dead_end_m" num>Dead end m</H><H num>Indep. routes</H><H>Reason</H></>}
              {impacts && <H>Revision impact</H>}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.location_id} onClick={() => setHighlight(highlight === r.location_id ? undefined : r.location_id)}
                className={clsx("cursor-pointer", highlight === r.location_id && "[&>td]:!bg-teal-50")}>
                <td className="font-mono text-[11px]">{r.location_id}</td>
                <td className="font-medium text-navy">{r.name}</td>
                <td className="num">{r.personnel}</td>
                <td>{r.destination_name || "–"}</td>
                <td className="num">{fmt(r.distance_m)}</td>
                {!compact && <><td className="num">{fmt(r.walk_time_s)}</td><td className="num">{fmt(r.vertical_time_s)}</td><td className="num">{fmt(r.additional_delay_s)}</td></>}
                <td className={clsx("num font-semibold", r.flags.includes("exceeds_criteria") ? "text-bad" : "text-navy")}>{fmt(r.total_time_s)}</td>
                <td>{alt(r)}</td>
                <td><StatusBadge status={r.status} flags={r.flags} /></td>
                <td><VerdictBadge v={r.assessment?.verdict} /></td>
                {!compact && <>
                  <td className="num">{fmt(r.escape?.common_path_m ?? undefined)}</td>
                  <td className="num">{fmt(r.escape?.dead_end_m ?? undefined)}</td>
                  <td className="num">{r.escape ? r.escape.node_independent_routes : "–"}</td>
                  <td className="text-[11px] max-w-[360px] truncate" title={(r.assessment?.reasons || []).join("\n")}>{r.assessment?.verdict === "pass" || r.assessment?.verdict === "not_assessed" ? "" : (r.assessment?.reasons || [])[0]}</td>
                </>}
                {impacts && <td>{impacts[r.location_id] ? <Badge tone={impacts[r.location_id].tone}>{impacts[r.location_id].label}</Badge> : "–"}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
