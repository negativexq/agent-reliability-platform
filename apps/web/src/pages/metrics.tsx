import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { CalendarBlankIcon, CaretRightIcon, ChartLineIcon, CaretDownIcon as Down, CaretUpIcon as Up, XIcon } from "@phosphor-icons/react";
import { addDays, format as fmtDate, startOfDay, subDays } from "date-fns";
import { useState } from "react";
import type { DateRange } from "@daypicker/react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { MetricChart, type MetricSeries } from "../components/MetricChart";
import { Sparkline } from "../components/Sparkline";
import { Calendar } from "../components/vendor/calendar";
import { ChartLegendRow, type ChartConfig } from "../components/vendor/chart";
import { ContributionGraph, ContributionGraphBlock, ContributionGraphCalendar, ContributionGraphLegend, type Activity } from "../components/vendor/contribution-graph";
import { Popover, PopoverClose, PopoverPopup, PopoverTrigger } from "../components/vendor/popover";
import { cx, DataTable, Empty, FilterChips, PageHeader, Panel, Query, Select } from "../components/ui";
import { api } from "../lib/api";
import { LOCALE, ms, pct, tokens, usd } from "../lib/format";

const WINDOWS = ["24h", "7d", "30d"] as const;
type Window = (typeof WINDOWS)[number];
const WINDOW_LABEL: Record<Window, string> = { "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" };

/** The time range lives in the URL (?window=7d, or ?start=…&end=…), so a zoomed view can be shared. */
const SOURCES = ["", "ingest", "evaluation"];


/** An ISO time cut to whole seconds (rounded up for a range end, so no record falls outside), for shorter links. */
function wholeSecond(iso: string, up = false) {
  const t = new Date(iso).getTime();
  return new Date((up ? Math.ceil(t / 1000) : Math.floor(t / 1000)) * 1000).toISOString().replace(".000Z", "Z");
}
function useRange() {
  const [params, setParams] = useSearchParams();
  const start = params.get("start"), end = params.get("end");
  const custom = start && end ? { start, end } : null;
  const win = (WINDOWS as readonly string[]).includes(params.get("window") ?? "") ? (params.get("window") as Window) : "24h";
  const set = (next: { window: Window } | { start: string; end: string }) => {
    const p = new URLSearchParams(params);
    // A custom range keeps the preset window in the address, so clearing it goes back to that window.
    ["start", "end", ...("window" in next ? ["window"] : [])].forEach((k) => p.delete(k));
    Object.entries(next).forEach(([k, v]) => p.set(k, v));
    setParams(p, { replace: false });
  };
  // the source lives in the address too, so Back and a shared link keep it
  const source = SOURCES.includes(params.get("source") ?? "") ? params.get("source")! : "";
  const setSource = (v: string) => {
    const p = new URLSearchParams(params);
    if (v) p.set("source", v);
    else p.delete("source");
    setParams(p, { replace: false });
  };
  return { custom, win, set, source, setSource };
}

function rangeText(start: string, end: string) {
  const a = new Date(start), b = new Date(end);
  const sameDay = a.toDateString() === new Date(b.getTime() - 1).toDateString();
  const day = (d: Date) => d.toLocaleDateString(LOCALE, { month: "short", day: "numeric" });
  const time = (d: Date) => d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const utcMidnight = (d: Date) => d.getUTCHours() === 0 && d.getUTCMinutes() === 0;
  if (utcMidnight(a) && utcMidnight(b) && a.getHours() !== 0) {
    const utcDay = (d: Date) => d.toLocaleDateString(LOCALE, { month: "short", day: "numeric", timeZone: "UTC" });
    const last = new Date(b.getTime() - 1);
    return utcDay(a) === utcDay(last) ? `${utcDay(a)} UTC` : `${utcDay(a)} – ${utcDay(last)} UTC`;
  }
  const wholeDays = a.getHours() === 0 && a.getMinutes() === 0 && b.getHours() === 0 && b.getMinutes() === 0;
  if (wholeDays) return sameDay ? day(a) : `${day(a)} – ${day(new Date(b.getTime() - 1))}`;
  return sameDay ? `${day(a)} ${time(a)} – ${time(b)}` : `${day(a)} ${time(a)} – ${day(b)} ${time(b)}`;
}

/** Custom range: two months of calendar, applied as whole local days. */
function RangePicker({ active, onApply, onClear }: { active: { start: string; end: string } | null; onApply: (start: string, end: string) => void; onClear: () => void }) {
  const [sel, setSel] = useState<DateRange | undefined>(active ? { from: new Date(active.start), to: new Date(new Date(active.end).getTime() - 1) } : undefined);
  const today = new Date();
  const tooLong = !!(sel?.from && sel?.to && (sel.to.getTime() - sel.from.getTime()) / 86400000 > 179);
  return (
    <Popover>
      {/* fixed width, so picking a range never reflows the header */}
      <div className="relative w-52">
        <PopoverTrigger
          title={active ? rangeText(active.start, active.end) : undefined}
          className={cx(
            "inline-flex h-8 w-full items-center gap-1.5 rounded-lg border px-2.5 pointer-coarse:h-10 text-left text-[12.5px] transition-colors",
            active ? "border-brand bg-brand pr-8 text-brand-fg pointer-coarse:pr-10" : "border-line bg-panel text-muted hover:text-fg",
          )}
        >
          <CalendarBlankIcon size={14} className="shrink-0" aria-hidden />
          <span className="min-w-0 truncate tabular-nums">{active ? rangeText(active.start, active.end) : "Custom range"}</span>
        </PopoverTrigger>
        {active && (
          <button
            type="button"
            onClick={onClear}
            aria-label="Clear the custom range"
            title="Back to the preset range"
            className="absolute top-1/2 right-1 flex size-6 -translate-y-1/2 pointer-coarse:size-8 items-center justify-center rounded-md text-brand-fg/80 hover:bg-white/15 hover:text-brand-fg"
          >
            <XIcon size={13} weight="bold" aria-hidden />
          </button>
        )}
      </div>
      <PopoverPopup className="p-3">
        <Calendar mode="range" numberOfMonths={2} selected={sel} onSelect={setSel} defaultMonth={subDays(today, 30)} disabled={{ after: today }} weekStartsOn={1} />
        <div className="mt-2 flex items-center justify-between gap-3 border-t border-line pt-3 text-xs">
          <span className={tooLong ? "text-fail" : "text-muted"}>
            {tooLong ? "Pick at most 180 days" : sel?.from ? `${fmtDate(sel.from, "d MMM")}${sel.to ? ` – ${fmtDate(sel.to, "d MMM")}` : ""}` : "Pick a start and an end day"}
          </span>
          <PopoverClose
            disabled={!sel?.from || tooLong}
            onClick={() => sel?.from && onApply(startOfDay(sel.from).toISOString(), addDays(startOfDay(sel.to ?? sel.from), 1).toISOString())}
            className="inline-flex h-7 items-center rounded-md bg-brand px-2.5 font-medium text-brand-fg disabled:opacity-40"
          >
            Apply
          </PopoverClose>
        </div>
      </PopoverPopup>
    </Popover>
  );
}

/** Daily traces over the last 52 weeks; a day opens that day in the charts. */
function ActivityPanel({ source, onPick }: { source: string; onPick: (start: string, end: string) => void }) {
  const q = useQuery({
    queryKey: ["metrics-activity", source],
    queryFn: () => api(`/metrics/activity?${new URLSearchParams({ days: "364", ...(source && { source }) })}`),
    placeholderData: keepPreviousData,
  });
  const [hover, setHover] = useState<{ date: string; traces: number; errors: number } | null>(null);
  const days: { date: string; traces: number; errors: number }[] = q.data?.days ?? [];
  const nonzero = days.map((d) => d.traces).filter(Boolean).sort((a, b) => a - b);
  const cut = (f: number) => nonzero[Math.min(nonzero.length - 1, Math.floor(f * nonzero.length))] ?? 0;
  const [c1, c2, c3] = [cut(0.25), cut(0.5), cut(0.75)];
  const level = (n: number) => (n === 0 ? 0 : n <= c1 ? 1 : n <= c2 ? 2 : n <= c3 ? 3 : 4);
  const data: Activity[] = days.map((d) => ({ date: d.date, count: d.traces, level: level(d.traces) }));
  const byDate = new Map(days.map((d) => [d.date, d]));
  const total = days.reduce((a, d) => a + d.traces, 0);
  const pick = (date: string) => onPick(new Date(`${date}T00:00:00Z`).toISOString(), new Date(`${date}T00:00:00Z`).getTime() + 86400000 > Date.now() ? new Date().toISOString() : new Date(new Date(`${date}T00:00:00Z`).getTime() + 86400000).toISOString());
  return (
    <section className="min-w-0 rounded-xl border border-line bg-panel px-4 pt-3.5 pb-3 shadow-[var(--shadow-card)]">
      <header className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-[13px] font-medium">Activity</h2>
          <div className="mt-0.5 text-xs text-muted" aria-live="polite">
            {hover
              ? `${new Date(`${hover.date}T00:00:00Z`).toLocaleDateString(LOCALE, { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" })}: ${count(hover.traces)} traces${hover.errors ? `, ${count(hover.errors)} failed` : ""}`
              : q.isLoading || q.error || !days.length
                ? "Traces per day over the last 52 weeks (UTC)."
                : total === 0
                  ? `No ${source === "evaluation" ? "evaluation " : source === "ingest" ? "production " : ""}traces in the last 52 weeks yet. Each day fills in as your agent reports traces.`
                  : `${count(total)} traces in the last 52 weeks, per day (UTC). Pick a day to open it.`}
          </div>
        </div>
      </header>
      {q.isLoading ? (
        <span className="skeleton block h-[124px] w-full rounded" />
      ) : q.error || !days.length ? (
        <div className="flex h-[124px] items-center justify-center rounded-lg border border-dashed border-line text-xs text-muted">
          {q.error ? "The activity calendar could not be loaded. Reload the page to try again." : "No activity to show."}
        </div>
      ) : (
        <ContributionGraph data={data} blockSize={13} blockMargin={4} className="w-full">
          <ContributionGraphCalendar title="Traces per day">
            {({ activity, dayIndex, weekIndex }) => {
              const d = byDate.get(activity.date);
              const label = `${activity.date}: ${activity.count} traces${d?.errors ? `, ${d.errors} failed` : ""}`;
              return (
                <ContributionGraphBlock
                  activity={activity}
                  dayIndex={dayIndex}
                  weekIndex={weekIndex}
                  role="button"
                  tabIndex={activity.count ? 0 : -1}
                  aria-label={label}
                  className={cx("outline-none", activity.count ? "cursor-pointer hover:stroke-fg focus-visible:stroke-info" : "")}
                  strokeWidth={1.5}
                  onMouseEnter={() => d && setHover(d)}
                  onMouseLeave={() => setHover(null)}
                  onFocus={() => d && setHover(d)}
                  onBlur={() => setHover(null)}
                  onClick={() => activity.count && pick(activity.date)}
                  onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && activity.count && (e.preventDefault(), pick(activity.date))}
                />
              );
            }}
          </ContributionGraphCalendar>
          <ContributionGraphLegend className="self-end text-[11px]" />
        </ContributionGraph>
      )}
    </section>
  );
}

const count = (v: number | null | undefined) => (v == null ? "—" : v >= 10_000 ? tokens(v) : v.toLocaleString(LOCALE));

/** The value, re-keyed so a change cross-fades in place instead of snapping. */
function Num({ children }: { children: string }) {
  return <span key={children} className="num-swap">{children}</span>;
}

/**
 * Change against the previous window of the same length. `better` says which direction is
 * good; without it the change is shown in neutral ink (more traffic is neither).
 */
function Delta({ now, before, better, kind = "rel" }: { now: number | null; before: number | null; better?: "up" | "down"; kind?: "rel" | "pts" }) {
  if (now == null || before == null || (kind === "rel" && before === 0)) return <span className="text-faint">no earlier data</span>;
  const diff = kind === "pts" ? (now - before) * 100 : ((now - before) / before) * 100;
  if (Math.abs(diff) < 0.05) return <span className="text-muted">no change</span>;
  const up = diff > 0;
  const good = better && (better === "up") === up;
  const Icon = up ? Up : Down;
  return (
    <span className={cx("inline-flex items-center gap-0.5 rounded-md px-1 py-px font-medium tabular-nums", !better ? "bg-subtle text-muted" : good ? "bg-pass/10 text-pass" : "bg-fail/10 text-fail")}>
      <Icon size={11} weight="bold" aria-hidden />
      {kind === "rel" && diff >= 900 ? `${(now / before).toFixed(0)}×` : `${Math.abs(diff).toFixed(Math.abs(diff) < 10 ? 1 : 0)}${kind === "pts" ? " pts" : "%"}`}
      <span className="sr-only">{up ? "up" : "down"}{better ? (good ? ", better" : ", worse") : ""}</span>
    </span>
  );
}

/** A stat card. With `to` the whole card opens that page (a stretched link), and links in `foot` stay their own. */
function Kpi({ label, value, delta, spark, color, foot, to, toLabel, hint }: { label: string; value: string; delta: React.ReactNode; spark?: (number | null)[]; color?: string; foot?: React.ReactNode; to?: string; toLabel?: string; hint?: string }) {
  return (
    <div className={cx("relative flex min-w-0 flex-col rounded-xl border border-line bg-panel px-4 pt-3.5 pb-3 shadow-[var(--shadow-card)]", to && "transition-colors hover:border-line-strong has-[a:focus-visible]:ring-2 has-[a:focus-visible]:ring-info/50")}>
      {to ? (
        <Link to={to} aria-label={toLabel} title={hint} className="group flex items-center justify-between gap-2 text-[12.5px] text-muted outline-none after:absolute after:inset-0 after:rounded-xl">
          <span className="truncate">{label}</span>
          {/* always visible, so the card reads as a link without hovering (and on touch) */}
          <CaretRightIcon size={12} weight="bold" className="shrink-0 text-faint transition-colors group-hover:text-info" aria-hidden />
        </Link>
      ) : <div className="text-[12.5px] text-muted" title={hint}>{label}</div>}
      <div className="mt-2 flex h-8 items-end justify-between gap-2">
        <div className="text-[26px] leading-none font-semibold tracking-tight tabular-nums"><Num>{value}</Num></div>
        {spark && spark.some((v) => v) && <Sparkline values={spark} color={color} className="hidden h-8 w-20 min-w-0 shrink xl:block" />}
      </div>
      {/* one line where the card is wide, two fixed lines on phones, so neither part is cut off */}
      <div className="mt-2.5 flex h-5 min-w-0 items-center gap-x-2 overflow-hidden text-xs whitespace-nowrap text-muted max-md:h-9 max-md:flex-col max-md:items-start max-md:justify-between">
        <span className="shrink-0">{delta}</span>
        {foot && <span className="relative z-[1] min-w-0 truncate">{foot}</span>}
      </div>
    </div>
  );
}

function ChartPanel({ title, total, config, children, className }: { title: string; total?: React.ReactNode; config: ChartConfig; children: React.ReactNode; className?: string }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]", className)}>
      <header className="flex flex-wrap items-start justify-between gap-2 px-4 pt-3.5">
        <div>
          <h2 className="text-[13px] font-medium">{title}</h2>
          {total && <div className="mt-0.5 text-xs text-muted">{total}</div>}
        </div>
        {Object.keys(config).length > 1 && <ChartLegendRow config={config} />}
      </header>
      <div className="px-2 pt-2 pb-1">{children}</div>
    </section>
  );
}

/** In place of a chart with nothing to draw: what is missing and how to report it, at the chart's height. */
function ChartEmpty({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex h-[190px] flex-col items-center justify-center gap-1 px-6 text-center">
      <div className="text-[13px] font-medium text-fg">{title}</div>
      <p className="max-w-sm text-xs text-muted">{children}</p>
    </div>
  );
}

/** Share of the largest row, as a thin meter behind the number. */
function Meter({ value, max, tone = "bg-info/70", children }: { value: number; max: number; tone?: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 items-center gap-2">
      <span className="w-12 shrink-0 text-right tabular-nums">{children}</span>
      <span className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-subtle max-md:hidden" aria-hidden>
        <span className={cx("block h-full rounded-full", tone)} style={{ width: `${max ? Math.max(2, (value / max) * 100) : 0}%` }} />
      </span>
    </div>
  );
}

const VOLUME: ChartConfig = {
  ok: { label: "Succeeded", color: "color-mix(in oklab, var(--fg) 20%, var(--panel))", format: count },
  errors: { label: "Failed", color: "var(--fail)", format: count },
};
const LATENCY: ChartConfig = {
  p50_ms: { label: "p50", color: "color-mix(in oklab, var(--info) 55%, var(--panel))", format: ms, indicator: "dashed" },
  p95_ms: { label: "p95", color: "var(--info)", format: ms, indicator: "line" },
};
const TOKENS: ChartConfig = { tokens: { label: "Tokens", color: "var(--cat-violet)", format: tokens, indicator: "line" } };
const COST: ChartConfig = { cost_usd: { label: "Known cost", color: "var(--cat-cyan)", format: usd } };
const SERIES: Record<string, MetricSeries[]> = {
  volume: [{ key: "ok", type: "bar", stack: "v" }, { key: "errors", type: "bar", stack: "v" }],
  latency: [{ key: "p50_ms", type: "line" }, { key: "p95_ms", type: "line" }],
  tokens: [{ key: "tokens", type: "area" }],
  cost: [{ key: "cost_usd", type: "bar" }],
};

/** Loading placeholder in the dashboard's own shape: six stat cards, four charts, two tables. */
function MetricsSkeleton() {
  const bars = [38, 52, 30, 64, 46, 72, 58, 40, 66, 84, 70, 50, 62, 44, 76, 56, 34, 60];
  return (
    <div className="space-y-4" role="status" aria-label="Loading metrics">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <div key={i} className="rounded-xl border border-line bg-panel px-4 pt-3.5 pb-3 shadow-[var(--shadow-card)]">
            <span className="skeleton block h-3 w-20 rounded opacity-70" />
            <div className="mt-2.5 flex items-end justify-between gap-2">
              <span className="skeleton block h-[26px] w-20 rounded" />
              <span className="skeleton block h-6 w-16 rounded opacity-50" />
            </div>
            <span className="skeleton mt-3 block h-3 w-28 rounded opacity-60" />
          </div>
        ))}
      </div>
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="rounded-xl border border-line bg-panel px-4 pt-3.5 pb-3 shadow-[var(--shadow-card)]">
            <span className="skeleton block h-3.5 w-24 rounded" />
            <span className="skeleton mt-1.5 block h-3 w-44 rounded opacity-60" />
            <div className="mt-4 flex h-[150px] items-end gap-[5px] border-b border-line pl-10">
              {bars.map((h, k) => (
                <span key={k} className="skeleton block flex-1 rounded-t-[3px]" style={{ height: `${(i % 2 ? bars[(k + 5) % bars.length]! : h) * 0.9}%` }} />
              ))}
            </div>
            <div className="mt-2 flex justify-between pl-10">
              {[0, 1, 2, 3, 4].map((k) => <span key={k} className="skeleton block h-2.5 w-8 rounded opacity-50" />)}
            </div>
          </div>
        ))}
      </div>
      <div className="grid grid-cols-1 gap-3 2xl:grid-cols-2">
        {[0, 1].map((i) => (
          <div key={i} className="overflow-hidden rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
            <div className="space-y-1.5 border-b border-line px-4 py-3.5">
              <span className="skeleton block h-3.5 w-20 rounded" />
              <span className="skeleton block h-3 w-36 rounded opacity-60" />
            </div>
            {[0, 1, 2, 3].map((k) => (
              <div key={k} className="flex items-center gap-4 border-b border-line px-4 py-2.5 last:border-0">
                <span className="skeleton block h-3 w-36 rounded" />
                <span className="skeleton ml-auto block h-1.5 w-24 rounded-full opacity-60" />
                <span className="skeleton block h-3 w-12 rounded opacity-60" />
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

export function MetricsPage() {
  const { custom, win, set, source, setSource } = useRange();
  const navigate = useNavigate();
  const zoom = (start: string, end: string) => set({ start, end });
  const rangeLabel = custom ? rangeText(custom.start, custom.end) : WINDOW_LABEL[win];
  const q = useQuery({
    queryKey: ["metrics", custom?.start ?? win, custom?.end, source],
    queryFn: () => api(`/metrics/traces?${new URLSearchParams({ ...(custom ?? { window: win }), ...(source && { source }) })}`),
    placeholderData: keepPreviousData,
    refetchInterval: 60_000,
  });

  return (
    <>
      <PageHeader
        title="Metrics"
        subtitle="Volume, failures, latency, tokens and cost of your agents' traces, from the spans they report."
        actions={
          <>
            <Select value={source} onChange={(e) => setSource(e.target.value)} className="w-44" aria-label="Trace source">
              <option value="">All sources</option>
              <option value="ingest">Production (ingest)</option>
              <option value="evaluation">Evaluations</option>
            </Select>
            <div className="rounded-lg border border-line bg-panel p-0.5">
              <FilterChips label="Time range" options={WINDOWS} value={custom ? ("" as Window) : win} onChange={(w) => set({ window: w })} />
            </div>
            <RangePicker key={custom ? `${custom.start}|${custom.end}` : "none"} active={custom} onApply={zoom} onClear={() => set({ window: win })} />
          </>
        }
      />
      {q.isLoading ? <MetricsSkeleton /> : (
      <Query q={q} skeleton="content">
        {(d: any) => {
          const t = d.totals, p = d.previous;
          const rows = d.series.map((r: any) => ({ ...r, ok: r.traces - r.errors }));
          const maxModel = Math.max(0, ...d.models.map((m: any) => m.calls));
          const maxTool = Math.max(0, ...d.tools.map((m: any) => m.calls));
          const knownCost = t.cost_usd;
          // links into the trace list, over exactly the range these numbers cover
          const traces = (extra: Record<string, string> = {}, range: { start: string; end: string } = d) =>
            `/traces?${new URLSearchParams({ start: wholeSecond(range.start), end: wholeSecond(range.end, true), ...(source && { source }), ...extra })}`;
          const bucket = (start: string, end: string) => ({
            start: start < d.start ? d.start : start,
            end: end > d.end ? d.end : end,
          });
          const pick = (extra: (key?: string) => Record<string, string>) => (start: string, end: string, key?: string) => navigate(traces(extra(key), bucket(start, end)));
          return (
            <div className="animate-fade space-y-4">
              <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
                <Kpi label="Traces" value={count(t.traces)} spark={d.series.map((r: any) => r.traces)} color="var(--info)" to={t.traces ? traces() : undefined} toLabel={`Traces: ${count(t.traces)}. Open these traces`}
                  delta={<Delta now={t.traces} before={p.traces} />} foot={t.sessions ? <Link to="/sessions" className="hover:text-fg hover:underline">{count(t.sessions)} sessions</Link> : undefined} />
                <Kpi label="Trace failure rate" hint="Runs that ended in an error. A run can still end ok after a failed or blocked tool call: those are under Tool-call failures."
                  to={t.errors ? traces({ status: "error" }) : undefined} toLabel={`Trace failure rate: ${pct(t.error_rate)}. Open the ${count(t.errors)} failed traces`} value={pct(t.error_rate)} spark={d.series.map((r: any) => (r.traces ? r.errors / r.traces : null))} color="var(--fail)"
                  delta={<Delta now={t.error_rate} before={p.error_rate} better="down" kind="pts" />} foot={`${count(t.errors)} failed`} />
                <Kpi label="Tool-call failures"
                  hint={t.tool_calls ? `Tool calls that failed (${count(t.tool_failed)}) or were blocked by a policy (${count(t.tool_blocked)}), out of ${count(t.tool_calls)} calls in the range.` : "Tool calls that failed or were blocked by a policy."}
                  value={t.tool_calls ? pct((t.tool_failed + t.tool_blocked) / t.tool_calls) : "—"}
                  to={t.tool_failed ? traces({ tool_status: "failed" }) : t.tool_blocked ? traces({ tool_status: "blocked" }) : undefined}
                  toLabel={`Tool-call failures: ${count(t.tool_failed)} failed and ${count(t.tool_blocked)} blocked of ${count(t.tool_calls)} calls. Open the traces with a ${t.tool_failed ? "failed" : "blocked"} call`}
                  delta={<Delta now={t.tool_calls ? (t.tool_failed + t.tool_blocked) / t.tool_calls : null} before={p.tool_calls ? (p.tool_failed + p.tool_blocked) / p.tool_calls : null} better="down" kind="pts" />}
                  foot={t.tool_calls ? `${count(t.tool_failed + t.tool_blocked)} of ${count(t.tool_calls)} calls` : "no tool calls"} />
                <Kpi label="Latency p95" to={t.traces ? traces({ sort: "slowest" }) : undefined} toLabel={`Latency p95: ${ms(t.p95_ms)}. Open the slowest traces`} value={ms(t.p95_ms)} spark={d.series.map((r: any) => r.p95_ms)} color="var(--info)"
                  delta={<Delta now={t.p95_ms} before={p.p95_ms} better="down" />} foot={`p50 ${ms(t.p50_ms)}`} />
                <Kpi label="Tokens" value={tokens((t.input_tokens ?? 0) + (t.output_tokens ?? 0) || null)} spark={d.series.map((r: any) => r.tokens)} color="var(--cat-violet)"
                  delta={<Delta now={t.input_tokens == null ? null : t.input_tokens + (t.output_tokens ?? 0)} before={p.input_tokens == null ? null : p.input_tokens + (p.output_tokens ?? 0)} />}
                  foot={t.input_tokens != null ? `${tokens(t.input_tokens)} in · ${tokens(t.output_tokens)} out` : undefined} />
                <Kpi label="Cost" value={t.traces ? usd(knownCost) : "—"} spark={d.series.map((r: any) => r.cost_usd)} color="var(--cat-cyan)"
                  delta={<Delta now={knownCost} before={p.cost_usd} />}
                  foot={t.unpriced_traces ? <span className="text-warn" title="These traces used a model without a price. Set one under Model providers.">{count(t.unpriced_traces)} unpriced</span> : undefined} />
              </div>

              <ActivityPanel source={source} onPick={zoom} />
              {t.traces === 0 ? (
                <Panel>
                  <Empty icon={ChartLineIcon} title={`No ${source === "evaluation" ? "evaluation " : source === "ingest" ? "production " : ""}traces in the ${custom ? rangeLabel : rangeLabel.toLowerCase()}`}>
                    {source === "evaluation" ? (
                      <>Evaluation runs record a trace for each case. <Link to="/runs" className="text-info hover:underline">Start a run</Link>, or switch to All sources.</>
                    ) : (
                      <>Production traces come from your running agent: send its spans to <span className="mono">/api/v1/traces/otlp</span>{source ? ", or switch to All sources" : ", or pick a longer time range"}.</>
                    )}
                  </Empty>
                </Panel>
              ) : (<>
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <ChartPanel title="Traces" total={`${count(t.traces)} ${custom ? `between ${rangeLabel}` : `in the ${rangeLabel.toLowerCase()}`} · click a bar to open its traces`} config={VOLUME}>
                  <MetricChart syncId="metrics" onZoom={zoom} onPick={pick((k): Record<string, string> => (k === "errors" ? { status: "error" } : k === "ok" ? { status: "ok" } : {}))} rows={rows} config={VOLUME} series={SERIES.volume!} format={count} bucketSeconds={d.bucket_seconds} label={`Traces per bucket, ${rangeLabel}: ${t.traces} total, ${t.errors} failed`} />
                </ChartPanel>
                <ChartPanel title="Latency" total="Trace duration, per bucket · click to open the slowest" config={LATENCY}>
                  <MetricChart syncId="metrics" capOutliers onZoom={zoom} onPick={pick(() => ({ sort: "slowest" }))} rows={rows} config={LATENCY} series={SERIES.latency!} format={ms} bucketSeconds={d.bucket_seconds} label={`Trace latency, ${rangeLabel}: p50 ${ms(t.p50_ms)}, p95 ${ms(t.p95_ms)}`} />
                </ChartPanel>
                <ChartPanel title="Tokens" total="Input and output tokens reported by model calls" config={TOKENS}>
                  {t.input_tokens == null && t.output_tokens == null ? (
                    <ChartEmpty title="No token usage reported in this range">
                      Report <span className="mono">gen_ai.usage.input_tokens</span> and <span className="mono">gen_ai.usage.output_tokens</span> on your model-call spans.
                    </ChartEmpty>
                  ) : <MetricChart syncId="metrics" onZoom={zoom} rows={rows} config={TOKENS} series={SERIES.tokens!} format={tokens} bucketSeconds={d.bucket_seconds} label={`Tokens per bucket, ${rangeLabel}`} />}
                </ChartPanel>
                <ChartPanel title="Cost" total={t.unpriced_traces ? `Known cost only; ${count(t.unpriced_traces)} traces have no price` : "USD, from reported cost or model prices"} config={COST}>
                  {knownCost == null ? (
                    <ChartEmpty title={t.unpriced_traces ? "No known cost in this range" : "No cost reported in this range"}>
                      {t.unpriced_traces ? <>{count(t.unpriced_traces)} traces used a model without a price. </> : "Report a cost on your spans, or "}
                      {t.unpriced_traces ? "Set its price under " : "set model prices under "}<Link to="/model-providers" className="text-info hover:underline">Model providers</Link>.
                    </ChartEmpty>
                  ) : <MetricChart syncId="metrics" onZoom={zoom} rows={rows} config={COST} series={SERIES.cost!} format={usd} bucketSeconds={d.bucket_seconds} label={`Cost per bucket, ${rangeLabel}: ${usd(knownCost)}`} />}
                </ChartPanel>
              </div>

              <div className="grid grid-cols-1 gap-3 2xl:grid-cols-2">
                <Panel title="Models" description="LLM spans in the window" pad={false}>
                  <DataTable<any> data={d.models} pageSize={false} dense empty="No model calls in this window" rowHref={(m) => (m.model ? traces({ model: m.model }) : null)} columns={[
                    { header: "Model", accessorKey: "model", cell: (c) => c.getValue() ? <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> : <span className="text-faint" title="These LLM spans name no model: report gen_ai.request.model (or llm.model_name) on them">Not reported</span> },
                    { header: "Calls", accessorKey: "calls", meta: { width: "10rem", narrow: "4.5rem" }, cell: (c) => <Meter value={c.getValue()} max={maxModel}>{count(c.getValue())}</Meter> },
                    { header: "Failed", accessorKey: "errors", meta: { width: "4.5rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() ? "text-fail" : "text-faint")}>{c.getValue()}</span> },
                    { header: "Tokens", id: "tok", accessorFn: (r) => (r.input_tokens == null ? null : r.input_tokens + (r.output_tokens ?? 0)), sortUndefined: "last", meta: { width: "6rem", hideBelow: "lg" }, cell: ({ row }) => <span className="tabular-nums">{tokens(row.original.input_tokens == null ? null : row.original.input_tokens + (row.original.output_tokens ?? 0))}</span> },
                    { header: "Cost", accessorKey: "cost_usd", meta: { width: "6rem", hideBelow: "md" }, cell: ({ row }) => <span className="tabular-nums" title={row.original.unpriced_calls ? `${row.original.unpriced_calls} calls without a price` : undefined}>{row.original.unpriced_calls && row.original.cost_usd == null ? "unknown" : usd(row.original.cost_usd)}{row.original.unpriced_calls > 0 && row.original.cost_usd != null ? "+" : ""}</span> },
                    { header: "p95", accessorKey: "p95_ms", meta: { width: "5rem", hideBelow: "md" }, cell: (c) => <span className="tabular-nums">{ms(c.getValue())}</span> },
                  ]} />
                </Panel>
                <Panel title="Tools" description="Tool spans in the window" pad={false}>
                  <DataTable<any> data={d.tools} pageSize={false} dense empty="No tool calls in this window" rowHref={(r) => traces({ tool: r.tool })} columns={[
                    { header: "Tool", accessorKey: "tool", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
                    { header: "Calls", accessorKey: "calls", meta: { width: "9rem", narrow: "4.5rem" }, cell: (c) => <Meter value={c.getValue()} max={maxTool}>{count(c.getValue())}</Meter> },
                    { header: "Failure rate", id: "fail", accessorFn: (r) => (r.calls ? r.failed / r.calls : 0), meta: { width: "6.5rem", narrow: "5.5rem" }, cell: ({ row }) => { const r = row.original.failed / row.original.calls; return r > 0
                      ? <Link to={traces({ tool: row.original.tool, tool_status: "failed" })} className="tabular-nums text-fail hover:underline" title={`Open traces with one of the ${row.original.failed} failed calls`}>{pct(r)}</Link>
                      : <span className="tabular-nums text-faint">{pct(r)}</span>; } },
                    { header: "Blocked", accessorKey: "blocked", meta: { width: "5rem", narrow: "4.5rem" }, cell: ({ row }) => row.original.blocked
                      ? <Link to={traces({ tool: row.original.tool, tool_status: "blocked" })} className="tabular-nums text-warn hover:underline" title={`Open traces with one of the ${row.original.blocked} blocked calls`}>{row.original.blocked}</Link>
                      : <span className="tabular-nums text-faint">0</span> },
                    { header: "p95", accessorKey: "p95_ms", meta: { width: "5rem", hideBelow: "md" }, cell: (c) => <span className="tabular-nums">{ms(c.getValue())}</span> },
                  ]} />
                </Panel>
              </div>
              </>)}
              <p className="max-w-[72ch] text-xs text-faint">
                {t.traces > 0 && <>Compared with the {custom ? "same length of time just before" : WINDOW_LABEL[win].toLowerCase().replace("last", "previous")}. Drag across a chart to zoom in. </>}Updates every minute. <Link className="text-info hover:underline" to="/traces">Browse traces</Link>
              </p>
            </div>
          );
        }}
      </Query>
      )}
    </>
  );
}
