import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { CaretDownIcon as Down, CaretUpIcon as Up } from "@phosphor-icons/react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ChartLegend, Sparkline, TimeChart, type ChartSeries } from "../components/TimeChart";
import { cx, DataTable, Empty, FilterChips, PageHeader, Panel, Query, Select } from "../components/ui";
import { ChartLineIcon } from "@phosphor-icons/react";
import { api } from "../lib/api";
import { ms, pct, tokens, usd } from "../lib/format";

const WINDOWS = ["24h", "7d", "30d"] as const;
type Window = (typeof WINDOWS)[number];
const WINDOW_LABEL: Record<Window, string> = { "24h": "Last 24 hours", "7d": "Last 7 days", "30d": "Last 30 days" };

const count = (v: number | null | undefined) => (v == null ? "—" : v >= 10_000 ? tokens(v) : v.toLocaleString());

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

function Kpi({ label, value, delta, spark, color, foot }: { label: string; value: string; delta: React.ReactNode; spark?: (number | null)[]; color?: string; foot?: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col rounded-xl border border-line bg-panel px-4 pt-3.5 pb-3 shadow-[var(--shadow-card)]">
      <div className="text-[12.5px] text-muted">{label}</div>
      <div className="mt-2 flex items-end justify-between gap-2">
        <div className="text-[26px] leading-none font-semibold tracking-tight tabular-nums"><Num>{value}</Num></div>
        {spark && spark.some((v) => v) && <Sparkline values={spark} color={color} className="h-8 w-20 min-w-0 shrink" />}
      </div>
      <div className="mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
        {delta}
        {foot && <span className="truncate">{foot}</span>}
      </div>
    </div>
  );
}

function ChartPanel({ title, total, series, children, className }: { title: string; total?: React.ReactNode; series: ChartSeries[]; children: React.ReactNode; className?: string }) {
  return (
    <section className={cx("min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]", className)}>
      <header className="flex flex-wrap items-start justify-between gap-2 px-4 pt-3.5">
        <div>
          <h2 className="text-[13px] font-medium">{title}</h2>
          {total && <div className="mt-0.5 text-xs text-muted">{total}</div>}
        </div>
        {series.length > 1 && <ChartLegend series={series} />}
      </header>
      <div className="px-2 pt-2 pb-1">{children}</div>
    </section>
  );
}

/** Share of the largest row, as a thin meter behind the number. */
function Meter({ value, max, tone = "bg-info/70", children }: { value: number; max: number; tone?: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 items-center gap-2">
      <span className="w-12 shrink-0 text-right tabular-nums">{children}</span>
      <span className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-subtle" aria-hidden>
        <span className={cx("block h-full rounded-full", tone)} style={{ width: `${max ? Math.max(2, (value / max) * 100) : 0}%` }} />
      </span>
    </div>
  );
}

const VOLUME: ChartSeries[] = [
  { key: "ok", label: "Succeeded", color: "color-mix(in oklch, var(--fg) 20%, var(--panel))", type: "bar" },
  { key: "errors", label: "Failed", color: "var(--fail)", type: "bar" },
];
const LATENCY: ChartSeries[] = [
  { key: "p50_ms", label: "p50", color: "color-mix(in oklch, var(--info) 55%, var(--panel))", type: "line", dashed: true },
  { key: "p95_ms", label: "p95", color: "var(--info)", type: "line" },
];
const TOKENS: ChartSeries[] = [{ key: "tokens", label: "Tokens", color: "var(--cat-violet)", type: "area" }];
const COST: ChartSeries[] = [{ key: "cost_usd", label: "Known cost", color: "var(--cat-cyan)", type: "bar" }];

/** Loading placeholder in the dashboard's own shape: five stat cards, four charts, two tables. */
function MetricsSkeleton() {
  const bars = [38, 52, 30, 64, 46, 72, 58, 40, 66, 84, 70, 50, 62, 44, 76, 56, 34, 60];
  return (
    <div className="space-y-4" role="status" aria-label="Loading metrics">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {[0, 1, 2, 3, 4].map((i) => (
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
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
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
  const [win, setWin] = useState<Window>("24h");
  const [source, setSource] = useState("");
  const q = useQuery({
    queryKey: ["metrics", win, source],
    queryFn: () => api(`/metrics/traces?${new URLSearchParams({ window: win, ...(source && { source }) })}`),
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
            <Select value={source} onChange={(e) => setSource(e.target.value)} className="w-36" aria-label="Trace source">
              <option value="">All sources</option>
              <option value="ingest">Production (ingest)</option>
              <option value="evaluation">Evaluations</option>
            </Select>
            <div className="rounded-lg border border-line bg-panel p-0.5">
              <FilterChips label="Time range" options={WINDOWS} value={win} onChange={setWin} />
            </div>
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
          return (
            <div className="animate-fade space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
                <Kpi label="Traces" value={count(t.traces)} spark={d.series.map((r: any) => r.traces)} color="var(--info)"
                  delta={<Delta now={t.traces} before={p.traces} />} foot={t.sessions ? `${count(t.sessions)} sessions` : undefined} />
                <Kpi label="Failure rate" value={pct(t.error_rate)} spark={d.series.map((r: any) => (r.traces ? r.errors / r.traces : null))} color="var(--fail)"
                  delta={<Delta now={t.error_rate} before={p.error_rate} better="down" kind="pts" />} foot={`${count(t.errors)} failed`} />
                <Kpi label="Latency p95" value={ms(t.p95_ms)} spark={d.series.map((r: any) => r.p95_ms)} color="var(--info)"
                  delta={<Delta now={t.p95_ms} before={p.p95_ms} better="down" />} foot={`p50 ${ms(t.p50_ms)}`} />
                <Kpi label="Tokens" value={tokens((t.input_tokens ?? 0) + (t.output_tokens ?? 0) || null)} spark={d.series.map((r: any) => r.tokens)} color="var(--cat-violet)"
                  delta={<Delta now={t.input_tokens == null ? null : t.input_tokens + (t.output_tokens ?? 0)} before={p.input_tokens == null ? null : p.input_tokens + (p.output_tokens ?? 0)} />}
                  foot={t.input_tokens != null ? `${tokens(t.input_tokens)} in · ${tokens(t.output_tokens)} out` : undefined} />
                <Kpi label="Cost" value={t.traces ? usd(knownCost) : "—"} spark={d.series.map((r: any) => r.cost_usd)} color="var(--cat-cyan)"
                  delta={<Delta now={knownCost} before={p.cost_usd} />}
                  foot={t.unpriced_traces ? <span className="text-warn" title="These traces used a model without a price. Set one under Model providers.">{count(t.unpriced_traces)} unpriced</span> : undefined} />
              </div>

              {t.traces === 0 ? (
                <Panel>
                  <Empty icon={ChartLineIcon} title={`No ${source === "evaluation" ? "evaluation " : source === "ingest" ? "production " : ""}traces in the ${WINDOW_LABEL[win].toLowerCase()}`}>
                    {source ? "Try All sources or a longer time range." : <>Send your agent's spans to <span className="mono">/api/v1/traces/otlp</span>, or pick a longer time range.</>}
                  </Empty>
                </Panel>
              ) : (<>
              <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
                <ChartPanel title="Traces" total={`${count(t.traces)} in the ${WINDOW_LABEL[win].toLowerCase()}`} series={VOLUME}>
                  <TimeChart rows={rows} series={VOLUME} format={count} bucketSeconds={d.bucket_seconds} label={`Traces per bucket, ${WINDOW_LABEL[win]}: ${t.traces} total, ${t.errors} failed`} />
                </ChartPanel>
                <ChartPanel title="Latency" total="Trace duration, per bucket" series={LATENCY}>
                  <TimeChart rows={rows} series={LATENCY} format={ms} bucketSeconds={d.bucket_seconds} label={`Trace latency, ${WINDOW_LABEL[win]}: p50 ${ms(t.p50_ms)}, p95 ${ms(t.p95_ms)}`} />
                </ChartPanel>
                <ChartPanel title="Tokens" total="Input and output tokens reported by model calls" series={TOKENS}>
                  <TimeChart rows={rows} series={TOKENS} format={tokens} bucketSeconds={d.bucket_seconds} label={`Tokens per bucket, ${WINDOW_LABEL[win]}`} />
                </ChartPanel>
                <ChartPanel title="Cost" total={t.unpriced_traces ? `Known cost only; ${count(t.unpriced_traces)} traces have no price` : "USD, from reported cost or model prices"} series={COST}>
                  <TimeChart rows={rows} series={COST} format={usd} bucketSeconds={d.bucket_seconds} label={`Cost per bucket, ${WINDOW_LABEL[win]}: ${usd(knownCost)}`} />
                </ChartPanel>
              </div>

              <div className="grid grid-cols-1 gap-3 2xl:grid-cols-2">
                <Panel title="Models" description="LLM spans in the window" pad={false}>
                  <DataTable<any> data={d.models} pageSize={false} dense empty="No model calls in this window" columns={[
                    { header: "Model", accessorKey: "model", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
                    { header: "Calls", accessorKey: "calls", meta: { width: "10rem" }, cell: (c) => <Meter value={c.getValue()} max={maxModel}>{count(c.getValue())}</Meter> },
                    { header: "Failed", accessorKey: "errors", meta: { width: "4.5rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() ? "text-fail" : "text-faint")}>{c.getValue()}</span> },
                    { header: "Tokens", id: "tok", meta: { width: "6rem", hideBelow: "lg" }, cell: ({ row }) => <span className="tabular-nums">{tokens(row.original.input_tokens == null ? null : row.original.input_tokens + (row.original.output_tokens ?? 0))}</span> },
                    { header: "Cost", accessorKey: "cost_usd", meta: { width: "6rem" }, cell: ({ row }) => <span className="tabular-nums" title={row.original.unpriced_calls ? `${row.original.unpriced_calls} calls without a price` : undefined}>{row.original.unpriced_calls && row.original.cost_usd == null ? "unknown" : usd(row.original.cost_usd)}{row.original.unpriced_calls > 0 && row.original.cost_usd != null ? "+" : ""}</span> },
                    { header: "p95", accessorKey: "p95_ms", meta: { width: "5rem" }, cell: (c) => <span className="tabular-nums">{ms(c.getValue())}</span> },
                  ]} />
                </Panel>
                <Panel title="Tools" description="Tool spans in the window" pad={false}>
                  <DataTable<any> data={d.tools} pageSize={false} dense empty="No tool calls in this window" columns={[
                    { header: "Tool", accessorKey: "tool", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
                    { header: "Calls", accessorKey: "calls", meta: { width: "9rem" }, cell: (c) => <Meter value={c.getValue()} max={maxTool}>{count(c.getValue())}</Meter> },
                    { header: "Failure rate", id: "fail", meta: { width: "6.5rem" }, cell: ({ row }) => { const r = row.original.failed / row.original.calls; return <span className={cx("tabular-nums", r > 0 ? "text-fail" : "text-faint")} title={`${row.original.failed} failed`}>{pct(r)}</span>; } },
                    { header: "Blocked", accessorKey: "blocked", meta: { width: "5rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() ? "text-warn" : "text-faint")}>{c.getValue()}</span> },
                    { header: "p95", accessorKey: "p95_ms", meta: { width: "5rem" }, cell: (c) => <span className="tabular-nums">{ms(c.getValue())}</span> },
                  ]} />
                </Panel>
              </div>
              </>)}
              <p className="text-xs text-faint">
                Compared with the {WINDOW_LABEL[win].toLowerCase().replace("last", "previous")}. Updates every minute. <Link className="text-info hover:underline" to="/traces">Browse traces</Link>
              </p>
            </div>
          );
        }}
      </Query>
      )}
    </>
  );
}
