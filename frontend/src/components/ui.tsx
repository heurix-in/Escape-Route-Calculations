import clsx from "clsx";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useStore } from "../lib/store";

export function Card({ title, actions, children, className, pad = true, sub }: {
  title?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string; pad?: boolean; sub?: ReactNode;
}) {
  return (
    <section className={clsx("bg-white rounded-xl shadow-panel border border-slate-200/70 flex flex-col min-w-0", className)}>
      {(title || actions) && (
        <header className="flex items-center gap-2 px-4 py-2.5 border-b border-slate-100">
          <div className="min-w-0">
            <h3 className="text-[13px] font-semibold text-navy truncate">{title}</h3>
            {sub && <p className="text-[11px] text-slate-500 truncate">{sub}</p>}
          </div>
          <div className="ml-auto flex items-center gap-1.5">{actions}</div>
        </header>
      )}
      <div className={clsx(pad && "p-4", "min-h-0 flex-1")}>{children}</div>
    </section>
  );
}

type BtnProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" | "outline" | "danger" | "teal"; size?: "sm" | "md"; icon?: ReactNode };
export function Button({ variant = "outline", size = "md", icon, className, children, ...rest }: BtnProps) {
  return (
    <button
      {...rest}
      className={clsx(
        "inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap",
        size === "sm" ? "text-xs px-2.5 py-1.5" : "text-[13px] px-3.5 py-2",
        variant === "primary" && "bg-deep text-white hover:bg-navy",
        variant === "teal" && "bg-teal text-white hover:bg-teal-600",
        variant === "outline" && "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50",
        variant === "ghost" && "text-slate-600 hover:bg-slate-100",
        variant === "danger" && "bg-bad text-white hover:bg-red-700",
        className,
      )}
    >
      {icon}
      {children}
    </button>
  );
}

export function Badge({ tone = "slate", children, className }: { tone?: "slate" | "ok" | "warn" | "bad" | "teal" | "blue" | "purple"; children: ReactNode; className?: string }) {
  return (
    <span className={clsx("inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap", {
      "bg-slate-100 text-slate-700": tone === "slate",
      "bg-green-50 text-green-700 ring-1 ring-green-200": tone === "ok",
      "bg-amber-50 text-amber-700 ring-1 ring-amber-200": tone === "warn",
      "bg-red-50 text-red-700 ring-1 ring-red-200": tone === "bad",
      "bg-teal-50 text-teal-600 ring-1 ring-teal/30": tone === "teal",
      "bg-blue-50 text-blue-700 ring-1 ring-blue-200": tone === "blue",
      "bg-purple-50 text-purple-700 ring-1 ring-purple-200": tone === "purple",
    }, className)}>{children}</span>
  );
}

export function Stat({ label, value, unit, tone, icon, hint }: { label: string; value: ReactNode; unit?: string; tone?: "ok" | "warn" | "bad" | "teal"; icon?: ReactNode; hint?: ReactNode }) {
  return (
    <div className="bg-white rounded-xl shadow-panel border border-slate-200/70 px-4 py-3 min-w-0">
      <div className="flex items-center gap-2 text-[11px] uppercase tracking-wide text-slate-500 font-medium">
        {icon && <span className={clsx("grid place-items-center w-6 h-6 rounded-md", {
          "bg-green-50 text-ok": tone === "ok", "bg-amber-50 text-warn": tone === "warn", "bg-red-50 text-bad": tone === "bad",
          "bg-teal-50 text-teal": tone === "teal" || !tone,
        })}>{icon}</span>}
        <span className="truncate">{label}</span>
      </div>
      <div className="mt-1.5 flex items-baseline gap-1">
        <span className={clsx("text-2xl font-semibold tabular-nums", tone === "bad" ? "text-bad" : tone === "warn" ? "text-amber-600" : "text-navy")}>{value}</span>
        {unit && <span className="text-xs text-slate-500">{unit}</span>}
      </div>
      {hint && <div className="text-[11px] text-slate-500 mt-0.5 truncate">{hint}</div>}
    </div>
  );
}

export function Field({ label, children, hint, className }: { label: string; children: ReactNode; hint?: ReactNode; className?: string }) {
  return (
    <label className={clsx("block", className)}>
      <span className="block text-[11px] font-medium text-slate-600 mb-1">{label}</span>
      {children}
      {hint && <span className="block text-[10px] text-slate-500 mt-0.5">{hint}</span>}
    </label>
  );
}

export const inputCls = "w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-[13px] text-slate-800 focus:outline-none focus:ring-2 focus:ring-teal/40 focus:border-teal";

export function Input(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return <input {...props} className={clsx(inputCls, props.className)} />;
}

export function NumInput({ value, onChange, step = "any", min, max, placeholder, className, nullable }: {
  value: number | null | undefined; onChange: (v: number | null) => void; step?: string | number; min?: number; max?: number; placeholder?: string; className?: string; nullable?: boolean;
}) {
  return (
    <input
      type="number" step={step} min={min} max={max} placeholder={placeholder}
      className={clsx(inputCls, "tabular-nums", className)}
      value={value ?? ""}
      onChange={(e) => {
        const v = e.target.value;
        if (v === "") onChange(nullable ? null : 0);
        else if (!Number.isNaN(Number(v))) onChange(Number(v));
      }}
    />
  );
}

export function Select({ value, onChange, options, className }: { value: string; onChange: (v: string) => void; options: { value: string; label: string }[] | string[]; className?: string }) {
  return (
    <select className={clsx(inputCls, "pr-7", className)} value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map((o) => typeof o === "string" ? <option key={o} value={o}>{o}</option> : <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

export function Toggle({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label?: ReactNode }) {
  return (
    <label className="inline-flex items-center gap-2 cursor-pointer select-none text-[13px] text-slate-700">
      <button type="button" onClick={() => onChange(!checked)}
        className={clsx("relative w-8 h-[18px] rounded-full transition-colors", checked ? "bg-teal" : "bg-slate-300")}>
        <span className={clsx("absolute top-[2px] w-[14px] h-[14px] rounded-full bg-white shadow transition-all", checked ? "left-[16px]" : "left-[2px]")} />
      </button>
      {label}
    </label>
  );
}

export function Modal({ open, onClose, title, children, footer, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-navy/40 backdrop-blur-[2px] p-4" onMouseDown={onClose}>
      <div className={clsx("bg-white rounded-2xl shadow-2xl w-full max-h-[90vh] flex flex-col", wide ? "max-w-3xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()}>
        <div className="flex items-center px-5 py-3 border-b">
          <h3 className="font-semibold text-navy">{title}</h3>
          <button className="ml-auto p-1 rounded hover:bg-slate-100" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="p-5 overflow-auto">{children}</div>
        {footer && <div className="px-5 py-3 border-t flex justify-end gap-2">{footer}</div>}
      </div>
    </div>
  );
}

export function Empty({ icon, title, children, action }: { icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center text-center py-12 px-6">
      {icon && <div className="w-12 h-12 rounded-2xl bg-teal-50 text-teal grid place-items-center mb-3">{icon}</div>}
      <h4 className="font-semibold text-navy">{title}</h4>
      {children && <p className="text-[13px] text-slate-500 mt-1 max-w-md">{children}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function NeedDrawing({ children }: { children: ReactNode }) {
  const { project, drawing } = useStore();
  if (!project) return <Empty title="No project selected" action={<Link to="/projects"><Button variant="primary">Open or create a project</Button></Link>}>Select a project to begin.</Empty>;
  if (!drawing) return <Empty title="No drawing in this project" action={<Link to="/drawings"><Button variant="primary">Upload a drawing</Button></Link>}>Upload a plant layout PDF in the Drawing Manager.</Empty>;
  return <>{children}</>;
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end gap-3 mb-4">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold text-navy">{title}</h1>
        {subtitle && <p className="text-[13px] text-slate-500 mt-0.5">{subtitle}</p>}
      </div>
      <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>
    </div>
  );
}

export function StatusBadge({ status, flags = [] }: { status: string; flags?: string[] }) {
  const prov = flags.includes("provisional");
  const map: Record<string, [string, "ok" | "warn" | "bad" | "slate"]> = {
    ok: ["Valid route", "ok"], exceeds_criteria: ["Exceeds criteria", "bad"], no_route: ["No viable route", "bad"],
    not_connected: ["Not connected", "bad"], invalid_start: ["Invalid start", "bad"],
  };
  const [label, tone] = map[status] || [status, "slate"];
  return (
    <span className="inline-flex gap-1 flex-wrap">
      <Badge tone={tone}>{label}</Badge>
      {prov && <Badge tone="warn">Provisional</Badge>}
      {flags.includes("connection_check_required") && <Badge tone="warn">Check connection</Badge>}
      {flags.includes("single_route_dependency") && <Badge tone="purple">Single route</Badge>}
    </span>
  );
}

export function CalStatus({ status }: { status?: string }) {
  if (status === "confirmed") return <Badge tone="ok">Calibrated</Badge>;
  if (status === "suggested") return <Badge tone="warn">Scale suggested – confirm</Badge>;
  return <Badge tone="bad">Not calibrated</Badge>;
}
