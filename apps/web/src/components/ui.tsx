import {
  type ColumnDef,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import clsx from "clsx";
import { AlertTriangle, ChevronDown, ChevronUp, Copy, Inbox, Loader2, X } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { ApiError } from "../lib/api";

export const cx = clsx;

// ------------------------------------------------------------------ primitives

export function Button({
  variant = "default",
  size = "md",
  className,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "danger" | "ghost"; size?: "sm" | "md" }) {
  return (
    <button
      className={cx(
        "inline-flex items-center gap-1.5 rounded-md border font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-7 px-2 text-xs" : "h-8 px-3 text-[13px]",
        variant === "primary" && "border-fg bg-fg text-bg hover:opacity-90",
        variant === "default" && "border-line bg-panel hover:bg-subtle",
        variant === "danger" && "border-fail/40 bg-panel text-fail hover:bg-fail/10",
        variant === "ghost" && "border-transparent hover:bg-subtle",
        className,
      )}
      {...props}
    />
  );
}

const field = "w-full rounded-md border border-line bg-panel px-2.5 py-1.5 text-[13px] placeholder:text-faint focus:border-info focus:outline-none";

export function Input(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return <input {...props} className={cx(field, "h-8", props.className)} />;
}

export function Select(props: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...props} className={cx(field, "h-8 pr-6", props.className)} />;
}

export function Textarea(props: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea spellCheck={false} {...props} className={cx(field, "mono leading-relaxed", props.className)} />;
}

export function Label({ children, hint }: { children: ReactNode; hint?: string }) {
  return (
    <label className="mb-1 block text-xs font-medium text-muted">
      {children}
      {hint && <span className="ml-1 font-normal text-faint">{hint}</span>}
    </label>
  );
}

export function Panel({ title, actions, children, className, pad = true }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={cx("rounded-lg border border-line bg-panel", className)}>
      {(title || actions) && (
        <header className="flex h-10 items-center justify-between border-b border-line px-3">
          <h3 className="text-[13px] font-semibold">{title}</h3>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-3" : ""}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions, crumbs }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; crumbs?: ReactNode }) {
  return (
    <div className="mb-4 flex items-end justify-between gap-4">
      <div className="min-w-0">
        {crumbs && <div className="mb-1 text-xs text-faint">{crumbs}</div>}
        <h1 className="truncate text-lg font-semibold tracking-tight">{title}</h1>
        {subtitle && <div className="mt-0.5 text-muted">{subtitle}</div>}
      </div>
      <div className="flex shrink-0 items-center gap-2">{actions}</div>
    </div>
  );
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "pass" | "fail" | "warn" }) {
  return (
    <div className="rounded-lg border border-line bg-panel px-3 py-2.5">
      <div className="text-xs text-muted">{label}</div>
      <div className={cx("mt-0.5 text-xl font-semibold tabular-nums", tone === "pass" && "text-pass", tone === "fail" && "text-fail", tone === "warn" && "text-warn")}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-faint">{hint}</div>}
    </div>
  );
}

export function KV({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,max-content)_1fr] gap-x-4 gap-y-1.5">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 break-words">{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Mono({ children, copy, className }: { children: ReactNode; copy?: string; className?: string }) {
  return (
    <span className={cx("mono inline-flex items-center gap-1 text-muted", className)}>
      {children}
      {copy && (
        <button title="Copy" className="text-faint hover:text-fg" onClick={() => navigator.clipboard.writeText(copy)}>
          <Copy size={11} />
        </button>
      )}
    </span>
  );
}

export function Json({ value, className, maxHeight = 360 }: { value: unknown; className?: string; maxHeight?: number }) {
  return (
    <pre className={cx("mono overflow-auto rounded-md border border-line bg-subtle p-2.5 text-[11.5px] leading-relaxed", className)} style={{ maxHeight }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

// ------------------------------------------------------------------ status

const TONES: Record<string, string> = {
  pass: "bg-pass/10 text-pass border-pass/25",
  fail: "bg-fail/10 text-fail border-fail/25",
  warn: "bg-warn/10 text-warn border-warn/25",
  info: "bg-info/10 text-info border-info/25",
  neutral: "bg-subtle text-muted border-line",
};

const STATUS_TONE: Record<string, keyof typeof TONES> = {
  PASS: "pass", passed: "pass", completed: "pass", ok: "pass", succeeded: "pass", approve: "pass",
  FAIL: "fail", failed: "fail", BLOCK: "fail", error: "fail", ERROR: "fail", reject: "fail", critical: "fail",
  INCONCLUSIVE: "warn", inconclusive: "warn", REVIEW: "warn", MISSING_EVIDENCE: "warn", cancelling: "warn", high: "warn", SKIPPED: "neutral",
  running: "info", queued: "neutral", cancelled: "neutral", NOT_APPLICABLE: "neutral", medium: "info", low: "neutral",
  PENDING_REVIEW: "warn", unset: "neutral",
  // deployments (§28)
  HEALTHY: "pass", healthy: "pass", DEPLOYED: "info", APPROVED: "info", DEPLOYING: "info", EVALUATING: "info",
  CREATED: "neutral", BLOCKED: "fail", REVIEW_REQUIRED: "warn", FAILED: "fail", UNHEALTHY: "fail", unhealthy: "fail",
  ROLLING_BACK: "warn", ROLLED_BACK: "neutral", SUPERSEDED: "neutral", not_observable: "neutral", unknown: "neutral",
};
const SPIN = new Set(["running", "DEPLOYING", "ROLLING_BACK", "EVALUATING"]);

export function Badge({ children, tone = "neutral", className }: { children: ReactNode; tone?: keyof typeof TONES; className?: string }) {
  return <span className={cx("inline-flex h-5 items-center gap-1 rounded border px-1.5 text-[11px] font-medium whitespace-nowrap", TONES[tone], className)}>{children}</span>;
}

export function Status({ value, className }: { value: string | null | undefined; className?: string }) {
  if (!value) return <span className="text-faint">—</span>;
  const tone = STATUS_TONE[value] ?? "neutral";
  return (
    <Badge tone={tone} className={className}>
      {SPIN.has(value) && <Loader2 size={10} className="animate-spin" />}
      {value}
    </Badge>
  );
}

export function Progress({ counts, total }: { counts: Record<string, number>; total: number }) {
  const order: [string, string][] = [["passed", "bg-pass"], ["failed", "bg-fail"], ["error", "bg-fail/60"], ["inconclusive", "bg-warn"], ["cancelled", "bg-faint"], ["running", "bg-info"]];
  return (
    <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-subtle">
      {total > 0 && order.map(([k, c]) => (counts[k] ? <div key={k} className={c} style={{ width: `${(counts[k]! / total) * 100}%` }} title={`${k}: ${counts[k]}`} /> : null))}
    </div>
  );
}

// ------------------------------------------------------------------ states

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 p-6 text-muted">
      <Loader2 size={14} className="animate-spin" /> {label}…
    </div>
  );
}

export function ErrorState({ error }: { error: unknown }) {
  const e = error as ApiError;
  return (
    <div className="flex items-start gap-2 rounded-md border border-fail/30 bg-fail/5 p-3 text-fail">
      <AlertTriangle size={14} className="mt-0.5 shrink-0" />
      <div>
        <div className="font-medium">{e?.message ?? "Something went wrong"}</div>
        {e?.status === 401 && <div className="mt-1 text-xs">Check the API key in Settings.</div>}
        {e?.details != null && <Json value={e.details} className="mt-2 text-fg" maxHeight={200} />}
      </div>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1 p-8 text-center text-muted">
      <Inbox size={18} className="text-faint" />
      <div className="font-medium text-fg">{title}</div>
      {children && <div className="max-w-md text-xs">{children}</div>}
    </div>
  );
}

export function Query<T>({ q, children, empty }: { q: { data?: T; isLoading: boolean; error: unknown }; children: (d: T) => ReactNode; empty?: (d: T) => ReactNode | null }) {
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorState error={q.error} />;
  if (q.data === undefined) return null;
  const e = empty?.(q.data);
  return <>{e ?? children(q.data)}</>;
}

// ------------------------------------------------------------------ tabs, dialog

export function Tabs({ tabs, value, onChange }: { tabs: { id: string; label: ReactNode }[]; value: string; onChange: (id: string) => void }) {
  return (
    <div className="mb-3 flex gap-1 border-b border-line">
      {tabs.map((t) => (
        <button
          key={t.id}
          onClick={() => onChange(t.id)}
          className={cx("-mb-px border-b-2 px-2.5 py-1.5 text-[13px]", value === t.id ? "border-fg font-medium text-fg" : "border-transparent text-muted hover:text-fg")}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Dialog({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/40 p-4 pt-[10vh]" onMouseDown={onClose}>
      <div className={cx("w-full rounded-lg border border-line bg-panel shadow-xl", wide ? "max-w-3xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <header className="flex h-11 items-center justify-between border-b border-line px-4">
          <h2 className="font-semibold">{title}</h2>
          <button onClick={onClose} className="text-muted hover:text-fg" aria-label="Close">
            <X size={15} />
          </button>
        </header>
        <div className="p-4">{children}</div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ table

export function DataTable<T>({ data, columns, onRowClick, selected, empty = "No rows", dense }: { data: T[]; columns: ColumnDef<T, any>[]; onRowClick?: (row: T) => void; selected?: (row: T) => boolean; empty?: string; dense?: boolean }) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const table = useReactTable({ data, columns, state: { sorting }, onSortingChange: setSorting, getCoreRowModel: getCoreRowModel(), getSortedRowModel: getSortedRowModel() });
  if (!data.length) return <Empty title={empty} />;
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left">
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id} className="border-b border-line">
              {hg.headers.map((h) => (
                <th key={h.id} className="h-8 px-3 text-xs font-medium whitespace-nowrap text-muted">
                  {h.column.getCanSort() ? (
                    <button className="inline-flex items-center gap-1 hover:text-fg" onClick={h.column.getToggleSortingHandler()}>
                      {flexRender(h.column.columnDef.header, h.getContext())}
                      {h.column.getIsSorted() === "asc" ? <ChevronUp size={11} /> : h.column.getIsSorted() === "desc" ? <ChevronDown size={11} /> : null}
                    </button>
                  ) : (
                    flexRender(h.column.columnDef.header, h.getContext())
                  )}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((r) => (
            <tr
              key={r.id}
              onClick={onRowClick ? () => onRowClick(r.original) : undefined}
              className={cx("border-b border-line last:border-0", onRowClick && "cursor-pointer hover:bg-subtle", selected?.(r.original) && "bg-subtle")}
            >
              {r.getVisibleCells().map((c) => (
                <td key={c.id} className={cx("px-3 align-middle", dense ? "py-1" : "py-2")}>
                  {flexRender(c.column.columnDef.cell, c.getContext())}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
