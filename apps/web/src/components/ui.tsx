import {
  type ColumnDef,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  type SortingState,
  useReactTable,
} from "@tanstack/react-table";
import clsx from "clsx";
import { CheckIcon as Check, WarningIcon as AlertTriangle, CaretDownIcon as ChevronDown, CaretUpIcon as ChevronUp, CopyIcon as Copy, TrayIcon as Inbox, CircleNotchIcon as Loader2, XIcon as X } from "@phosphor-icons/react";
import { type ReactNode, type RefObject, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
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
        "inline-flex items-center justify-center gap-1.5 rounded-lg border font-medium whitespace-nowrap transition-[background-color,border-color,opacity,transform] duration-150 active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50",
        size === "sm" ? "h-7 px-2.5 text-xs" : "h-8 px-3 text-[13px]",
        variant === "primary" && "border-brand bg-brand text-brand-fg shadow-[var(--shadow-card)] hover:opacity-90",
        variant === "default" && "border-line bg-panel shadow-[var(--shadow-card)] hover:border-line-strong hover:bg-subtle",
        variant === "danger" && "border-fail/30 bg-panel text-fail hover:bg-fail/10",
        variant === "ghost" && "border-transparent text-muted hover:bg-subtle hover:text-fg",
        className,
      )}
      {...props}
    />
  );
}

const field = "w-full rounded-lg border border-line bg-panel px-2.5 py-1.5 text-[13px] shadow-[var(--shadow-card)] transition-colors placeholder:text-faint hover:border-line-strong focus:border-info focus:ring-3 focus:ring-info/15 focus:outline-none";

/**
 * Forms here are written as <div><Label/><Input/></div>. Link that sibling <label> to the
 * control (htmlFor) so clicking the label focuses it and screen readers announce its name.
 */
function useSiblingLabel(ref: RefObject<HTMLElement | null>, id: string, explicit?: string) {
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || explicit || el.getAttribute("aria-label")) return;
    const label = el.parentElement?.querySelector(":scope > label");
    if (label instanceof HTMLLabelElement && !label.htmlFor) label.htmlFor = id;
  }, [ref, id, explicit]);
}

export function Input(props: React.InputHTMLAttributes<HTMLInputElement>) {
  const ref = useRef<HTMLInputElement>(null);
  const auto = useId();
  useSiblingLabel(ref, props.id ?? auto, props.id);
  return <input id={auto} {...props} ref={ref} className={cx(field, "h-8", props.className)} />;
}

export function Select(props: React.SelectHTMLAttributes<HTMLSelectElement>) {
  const ref = useRef<HTMLSelectElement>(null);
  const auto = useId();
  useSiblingLabel(ref, props.id ?? auto, props.id);
  return <select id={auto} {...props} ref={ref} className={cx(field, "h-8 pr-6", props.className)} />;
}

export function Textarea(props: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const auto = useId();
  useSiblingLabel(ref, props.id ?? auto, props.id);
  return <textarea id={auto} spellCheck={false} {...props} ref={ref} className={cx(field, "mono leading-relaxed", props.className)} />;
}

export function Label({ children, hint }: { children: ReactNode; hint?: string }) {
  return (
    <label className="mb-1 block text-xs font-medium text-muted">
      {children}
      {hint && <span className="ml-1 font-normal text-faint">{hint}</span>}
    </label>
  );
}

export function Panel({ title, description, actions, children, className, pad = true }: { title?: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]", className)}>
      {(title || actions) && (
        <header className={cx("flex items-start justify-between gap-3 border-b border-line px-4", description ? "py-3" : "min-h-11 items-center py-2")}>
          <div className="min-w-0">
            <h2 className="text-[14px] font-semibold tracking-tight">{title}</h2>
            {description && <p className="mt-0.5 text-[12.5px] text-muted">{description}</p>}
          </div>
          <div className="flex shrink-0 items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-4" : ""}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions, crumbs }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; crumbs?: ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
      <div className="min-w-0">
        {crumbs && <div className="mb-1.5 text-xs text-faint [&_a:hover]:text-fg">{crumbs}</div>}
        <h1 className="truncate text-[21px] leading-7 font-semibold tracking-tight">{title}</h1>
        {subtitle && <div className="mt-1 max-w-3xl text-[13.5px] text-muted">{subtitle}</div>}
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>
    </div>
  );
}

const TONE_TEXT = { pass: "text-pass", fail: "text-fail", warn: "text-warn", info: "text-info" } as const;
const TONE_BG = { pass: "bg-pass", fail: "bg-fail", warn: "bg-warn", info: "bg-info" } as const;

/** Small bar series: each bar is a real recorded value (0..1), oldest first. */
export function MiniBars({ values, tone, className }: { values: (number | null)[]; tone?: keyof typeof TONE_BG; className?: string }) {
  if (!values.length) return null;
  return (
    <div className={cx("flex h-8 items-end gap-[3px]", className)} aria-hidden>
      {values.map((v, i) => (
        <span
          key={i}
          className={cx("bar-grow w-full min-w-[4px] rounded-[2px]", v == null ? "bg-subtle" : i === values.length - 1 ? (tone ? TONE_BG[tone] : "bg-fg") : "bg-faint/45")}
          style={{ height: `${Math.max(8, (v ?? 0.15) * 100)}%`, animationDelay: `${i * 18}ms` }}
        />
      ))}
    </div>
  );
}

export function Stat({ label, value, hint, tone, icon: Icon, bars, foot }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "pass" | "fail" | "warn" | "info"; icon?: React.ComponentType<{ size?: number; className?: string }>; bars?: (number | null)[]; foot?: [string, ReactNode][] }) {
  return (
    <div className="flex min-w-0 flex-col rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
      <div className="flex-1 px-4 pt-3.5 pb-3">
        <div className="flex items-center gap-1.5 text-[12.5px] text-muted">
          {Icon && <Icon size={14} className={tone ? TONE_TEXT[tone] : "text-faint"} />}
          {label}
        </div>
        <div className="mt-2 flex items-end justify-between gap-3">
          <div className={cx("text-[26px] leading-none font-semibold tracking-tight tabular-nums", tone && TONE_TEXT[tone])}>{value}</div>
          {bars && <MiniBars values={bars} tone={tone} className="w-28" />}
        </div>
        {hint && <div className="mt-2 text-xs text-muted">{hint}</div>}
      </div>
      {foot && (
        <dl className="space-y-1 border-t border-line px-4 py-2.5 text-xs">
          {foot.map(([k, v]) => (
            <div key={k} className="flex justify-between gap-2"><dt className="text-muted">{k}</dt><dd className="font-medium tabular-nums">{v}</dd></div>
          ))}
        </dl>
      )}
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
  const [copied, setCopied] = useState(false);
  return (
    <span className={cx("mono inline-flex items-center gap-1 text-muted", className)}>
      {children}
      {copy && (
        <button
          title={copied ? "Copied" : "Copy"}
          aria-label={copied ? "Copied" : `Copy ${copy}`}
          className={cx("grid h-5 w-5 place-items-center rounded transition-colors hover:bg-subtle", copied ? "text-pass" : "text-faint hover:text-fg")}
          onClick={(e) => {
            e.stopPropagation();
            navigator.clipboard.writeText(copy).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1200); });
          }}
        >
          {copied ? <Check size={11} weight="bold" /> : <Copy size={11} />}
        </button>
      )}
    </span>
  );
}

export function Json({ value, className, maxHeight = 360 }: { value: unknown; className?: string; maxHeight?: number }) {
  return (
    <pre className={cx("mono overflow-auto rounded-lg border border-line bg-subtle/60 p-3 text-[11.5px] leading-relaxed", className)} style={{ maxHeight }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

// ------------------------------------------------------------------ status

const TONES: Record<string, string> = {
  pass: "bg-pass/10 text-pass border-pass/20",
  fail: "bg-fail/10 text-fail border-fail/20",
  warn: "bg-warn/12 text-warn border-warn/25",
  info: "bg-info/10 text-info border-info/20",
  neutral: "bg-subtle text-muted border-line",
};
const DOT: Record<string, string> = { pass: "bg-pass", fail: "bg-fail", warn: "bg-warn", info: "bg-info", neutral: "bg-faint" };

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
  return <span className={cx("inline-flex h-5 items-center gap-1 rounded-md border px-1.5 text-[11px] font-medium whitespace-nowrap", TONES[tone], className)}>{children}</span>;
}

export function Status({ value, className }: { value: string | null | undefined; className?: string }) {
  if (!value) return <span className="text-faint">—</span>;
  const tone = STATUS_TONE[value] ?? "neutral";
  return (
    <Badge tone={tone} className={cx("pl-1.5", className)}>
      {SPIN.has(value) ? <Loader2 size={10} className="animate-spin" /> : <span className={cx("h-1.5 w-1.5 rounded-full", DOT[tone])} />}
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
    <div className="flex items-center gap-2 p-6 text-muted" role="status">
      <Loader2 size={14} className="animate-spin text-faint" /> {label}…
    </div>
  );
}

export function ErrorState({ error }: { error: unknown }) {
  const e = error as ApiError;
  return (
    <div className="flex items-start gap-2.5 rounded-xl border border-fail/25 bg-fail/5 p-3.5 text-fail" role="alert">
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
    <div className="flex flex-col items-center justify-center gap-1.5 px-6 py-10 text-center text-muted">
      <span className="mb-1 grid h-9 w-9 place-items-center rounded-lg border border-line bg-subtle"><Inbox size={16} className="text-faint" /></span>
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
    <div className="mb-4 inline-flex max-w-full gap-0.5 overflow-x-auto rounded-lg border border-line bg-subtle/70 p-0.5" role="tablist">
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          aria-selected={value === t.id}
          onClick={() => onChange(t.id)}
          className={cx(
            "inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[13px] whitespace-nowrap transition-colors",
            value === t.id ? "bg-panel font-medium text-fg shadow-[0_1px_2px_oklch(0.2_0.02_240/0.08)] ring-1 ring-line" : "text-muted hover:text-fg",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Dialog({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  // Move focus into the dialog on open, keep Tab inside it, and give it back on close.
  useEffect(() => {
    if (!open) return;
    const before = document.activeElement as HTMLElement | null;
    const sel = 'input:not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])';
    const items = () => Array.from(box.current?.querySelectorAll<HTMLElement>(sel) ?? []);
    const first = items().find((el) => el.getAttribute("aria-label") !== "Close") ?? items()[0];
    first?.focus();
    const trap = (e: KeyboardEvent) => {
      if (e.key !== "Tab") return;
      const list = items();
      if (!list.length) return;
      const [a, z] = [list[0]!, list[list.length - 1]!];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); z.focus(); }
      else if (!e.shiftKey && document.activeElement === z) { e.preventDefault(); a.focus(); }
    };
    document.addEventListener("keydown", trap);
    return () => { document.removeEventListener("keydown", trap); before?.focus?.(); };
  }, [open]);
  if (!open) return null;
  return (
    <div className="animate-fade fixed inset-0 z-50 flex items-start justify-center bg-[oklch(0.15_0.01_240/0.45)] p-4 pt-[10vh] backdrop-blur-[2px]" onMouseDown={onClose}>
      <div ref={box} className={cx("animate-dialog max-h-[80vh] w-full overflow-y-auto rounded-xl border border-line bg-panel shadow-[0_24px_60px_-12px_oklch(0.15_0.02_240/0.35)]", wide ? "max-w-3xl" : "max-w-lg")} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-modal="true" aria-label={title}>
        <header className="sticky top-0 z-10 flex h-12 items-center justify-between border-b border-line bg-panel px-4">
          <h2 className="text-[14px] font-semibold tracking-tight">{title}</h2>
          <button onClick={onClose} className="grid h-7 w-7 place-items-center rounded-md text-muted hover:bg-subtle hover:text-fg" aria-label="Close">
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
            <tr key={hg.id} className="border-b border-line bg-subtle/40">
              {hg.headers.map((h) => (
                <th key={h.id} className="h-9 px-4 text-[12px] font-medium whitespace-nowrap text-muted">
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
              onKeyDown={onRowClick ? (e) => { if (e.key === "Enter" && e.target === e.currentTarget) onRowClick(r.original); } : undefined}
              tabIndex={onRowClick ? 0 : undefined}
              className={cx("border-b border-line transition-colors last:border-0", onRowClick && "cursor-pointer hover:bg-subtle/60 focus-visible:bg-subtle/60 focus-visible:outline-offset-[-2px]", selected?.(r.original) && "bg-info/5 shadow-[inset_2px_0_0_var(--info)]")}
            >
              {r.getVisibleCells().map((c) => (
                <td key={c.id} className={cx("px-4 align-middle", dense ? "py-1.5" : "py-2.5")}>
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
