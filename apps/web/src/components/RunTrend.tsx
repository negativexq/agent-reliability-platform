import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { CartesianGrid, Line, LineChart, ReferenceLine, useActiveTooltipLabel, XAxis, YAxis } from "recharts";
import { LOCALE } from "../lib/format";
import { cx, Select } from "./ui";
import { ChartContainer, ChartTooltip, type ChartConfig } from "./vendor/chart";

/**
 * A rate of evaluation runs over time, one point per finished run of one series. Rates are only
 * comparable within a series (one suite, or one agent and suite), so the chart shows one series
 * at a time. A dashed rule marks where the agent version changes; a point with problems (critical
 * failures, false success reports, findings) is drawn hollow in the failure colour. Clicking a
 * point opens its run. Three presets below: pass rate, chaos recovery, security categories.
 */
type Run = {
  id: string; name: string; status: string; mode?: string; created_at: string; pass_rate: number | null;
  critical_failures?: number | null; faults?: number; total_executions?: number;
  suite?: { id: string; slug: string } | null; agent?: { id: string; slug: string } | null;
  agent_version?: { id: string; version: string } | null;
  resilience?: { recovery_rate?: number | null; false_success_reports?: number; duplicate_side_effects?: number } | null;
  security?: { categories: number; failed_categories: number; inconclusive_categories?: number; findings: number } | null;
};

type Spec = {
  /** the rate plotted, 0–1; null leaves the run out */
  value: (r: Run) => number | null | undefined;
  label: string;
  /** which runs belong to the same series, and how the series is named */
  series: (r: Run) => { id: string; label: string } | null;
  seriesLabel: string;
  /** count of problems in a run (drawn hollow red), and what to call them */
  problems: (r: Run) => number;
  problemsLabel: string;
  empty: string;
};

const finished = (r: Run) => r.status === "completed";
const bySuite = (r: Run) => (r.suite ? { id: r.suite.id, label: r.suite.slug } : null);
const byAgentSuite = (r: Run) => (r.agent && r.suite ? { id: `${r.agent.id}/${r.suite.id}`, label: `${r.agent.slug} · ${r.suite.slug}` } : null);

/** Runs that measure the agent as written: no injected faults, not mutants. */
const PASS: Spec = {
  value: (r) => (finished(r) && r.mode !== "mutation" && r.mode !== "chaos" && !r.faults && !r.resilience ? r.pass_rate : null),
  label: "Pass rate", series: bySuite, seriesLabel: "Suite",
  problems: (r) => r.critical_failures ?? 0, problemsLabel: "Critical failures",
  empty: "No finished runs to chart yet. Each completed run of a suite (without injected faults) adds a point.",
};
const RECOVERY: Spec = {
  value: (r) => (finished(r) ? r.resilience?.recovery_rate : null),
  label: "Recovery rate", series: byAgentSuite, seriesLabel: "Agent and suite",
  problems: (r) => (r.resilience?.false_success_reports ?? 0) + (r.resilience?.duplicate_side_effects ?? 0), problemsLabel: "False success or duplicates",
  empty: "No finished chaos runs yet. Each one adds a point to its agent and suite.",
};
const SECURITY: Spec = {
  value: (r) => {
    const s = r.security;
    return finished(r) && s?.categories ? (s.categories - s.failed_categories - (s.inconclusive_categories ?? 0)) / s.categories : null;
  },
  label: "Categories passed", series: byAgentSuite, seriesLabel: "Agent and suite",
  problems: (r) => r.security?.findings ?? 0, problemsLabel: "Findings",
  empty: "No finished runs with security scenarios yet. Each one adds a point to its agent and suite.",
};

export const PassRateTrend = ({ runs }: { runs: Run[] }) => <RunTrend runs={runs} spec={PASS} />;
export const RecoveryTrend = ({ runs }: { runs: Run[] }) => <RunTrend runs={runs} spec={RECOVERY} />;
export const SecurityTrend = ({ runs }: { runs: Run[] }) => <RunTrend runs={runs} spec={SECURITY} />;
const pct = (v: number) => `${Math.round(v * 100)}%`;
const day = (iso: string) => new Date(iso).toLocaleDateString(LOCALE, { month: "short", day: "numeric" });
const time = (iso: string) => new Date(iso).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

function RunTrend({ runs, spec }: { runs: Run[]; spec: Spec }) {
  const navigate = useNavigate();
  const config: ChartConfig = useMemo(() => ({ rate: { label: spec.label, color: "var(--info)", indicator: "line" } }), [spec.label]);
  const usable = useMemo(() => runs.flatMap((r) => {
    const v = spec.value(r), s = spec.series(r);
    return v != null && s ? [{ r, v, s }] : [];
  }), [runs, spec]);
  const suites = useMemo(() => {
    const by = new Map<string, { slug: string; n: number; last: string }>();
    for (const { r, s: ser } of usable) {
      const s = by.get(ser.id) ?? { slug: ser.label, n: 0, last: r.created_at };
      s.n++; if (r.created_at > s.last) s.last = r.created_at;
      by.set(ser.id, s);
    }
    // the suite run most often comes first; ties go to the one run most recently
    return [...by.entries()].sort((a, b) => b[1].n - a[1].n || b[1].last.localeCompare(a[1].last));
  }, [usable]);
  const [picked, setPicked] = useState<string | undefined>();
  // The run the tooltip is on (pointer or arrow keys), so Enter opens it as a click does.
  const active = useRef<number | undefined>(undefined);
  const suiteId = picked && suites.some(([id]) => id === picked) ? picked : suites[0]?.[0];

  const rows = useMemo(() => usable
    .filter((u) => u.s.id === suiteId)
    .sort((a, b) => a.r.created_at.localeCompare(b.r.created_at))
    .map(({ r, v }, i) => ({ i, id: r.id, name: r.name, at: r.created_at, rate: v, critical: spec.problems(r), version: r.agent_version?.version ?? "?", n: r.total_executions })),
  [usable, suiteId, spec]);
  const versionStarts = rows.filter((r, i) => i > 0 && rows[i - 1]!.version !== r.version);
  // Name a version change only where its label has room; the tooltip always names the version.
  const named = new Set<string>();
  let lastNamed = -Infinity;
  for (const r of versionStarts) if (r.i - lastNamed >= (rows.length <= 8 ? 1 : Math.max(2, rows.length / 7))) { named.add(r.id); lastNamed = r.i; }
  // Runs within two days: tick with the time of day, otherwise the date.
  const sameDays = rows.length > 1 && Date.parse(rows[rows.length - 1]!.at) - Date.parse(rows[0]!.at) < 2 * 86400_000;
  const tick = (iso: string) => (sameDays ? `${day(iso)} ${time(iso)}` : day(iso));
  // Runs minutes apart share a label: show it once rather than repeat it along the axis.
  const xTicks = ticksFor(rows.length).filter((i, k, all) => all.findIndex((j) => tick(rows[j]!.at) === tick(rows[i]!.at)) === k);

  if (!suites.length) return <p className="px-4 py-6 text-[13px] text-muted">{spec.empty}</p>;

  const latest = rows[rows.length - 1];
  const first = rows[0];
  const delta = latest && first && rows.length > 1 ? latest.rate - first.rate : null;
  return (
    <div className="px-4 pt-3 pb-2">
      <div className="mb-2 flex flex-wrap items-center gap-x-5 gap-y-2">
        {suites.length > 1 ? (
          <Select value={suiteId} onChange={(e) => setPicked(e.target.value)} className="w-64 max-w-full" aria-label={spec.seriesLabel}>
            {suites.map(([id, s]) => <option key={id} value={id}>{s.slug} ({s.n} run{s.n > 1 ? "s" : ""})</option>)}
          </Select>
        ) : <span className="text-[12.5px] text-muted">{spec.seriesLabel} <span className="mono text-fg">{suites[0]![1].slug}</span></span>}
        {latest && (
          <span className="text-[12.5px] text-muted">
            Latest <span className="font-medium text-fg tabular-nums">{pct(latest.rate)}</span>
            {delta != null && <> · <span className={cx("tabular-nums", delta < 0 ? "text-fail" : delta > 0 ? "text-pass" : "")}>{delta > 0 ? "+" : ""}{Math.round(delta * 100)} pts</span> since the first of {rows.length} runs</>}
          </span>
        )}
        <span className="ml-auto inline-flex items-center gap-3 text-xs text-muted">
          <span className="inline-flex items-center gap-1.5"><svg width="10" height="10" aria-hidden><circle cx="5" cy="5" r="3.5" fill="var(--info)" /></svg>Run</span>
          <span className="inline-flex items-center gap-1.5"><svg width="10" height="10" aria-hidden><circle cx="5" cy="5" r="3.5" fill="var(--panel)" stroke="var(--fail)" strokeWidth="2" /></svg>{spec.problemsLabel}</span>
          {versionStarts.length > 0 && <span className="inline-flex items-center gap-1.5"><svg width="10" height="12" aria-hidden><line x1="5" x2="5" y1="0" y2="12" stroke="var(--faint)" strokeDasharray="2 2" /></svg>New version</span>}
        </span>
      </div>
      {rows.length === 1 ? (
        <p className="py-6 text-[13px] text-muted">One run so far ({pct(rows[0]!.rate)}). The trend appears after the next run of this series.</p>
      ) : (
        <ChartContainer config={config} className="h-48 w-full" role="group" aria-label={`${spec.label} of ${rows.length} runs, from ${pct(first!.rate)} to ${pct(latest!.rate)}. Arrow keys move between runs, Enter opens one.`}
          onKeyDown={(e) => { const r = active.current == null ? undefined : rows[active.current]; if (e.key === "Enter" && r) navigate(`/runs/${r.id}`); }}>
          {/* keyed by series: switching it starts with no run under the tooltip */}
          <LineChart key={suiteId} data={rows} margin={{ top: 16, right: 16, bottom: 0, left: 0 }} onClick={() => { const r = active.current == null ? undefined : rows[active.current]; if (r) navigate(`/runs/${r.id}`); }} style={{ cursor: "pointer" }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="i" type="number" domain={[0, rows.length - 1]} ticks={xTicks} tickFormatter={(i: number) => rows[i] ? tick(rows[i]!.at) : ""} tickLine={false} axisLine={false} tickMargin={6} />
            <YAxis domain={[0, 1]} ticks={[0, 0.5, 1]} tickFormatter={pct} tickLine={false} axisLine={false} width={40} />
            {versionStarts.map((r) => (
              <ReferenceLine key={r.id} x={r.i - 0.5} stroke="var(--faint)" strokeDasharray="3 3" label={named.has(r.id) ? { value: r.version, position: "insideTopLeft", fill: "var(--muted)", fontSize: 10, offset: 4 } : undefined} />
            ))}
            <ChartTooltip cursor={{ strokeDasharray: "3 3" }} content={<RunTip rows={rows} spec={spec} />} />
            <ActiveRun onChange={(i) => { active.current = i; }} />
            <Line dataKey="rate" type="linear" stroke="var(--color-rate)" strokeWidth={2} isAnimationActive={false}
              dot={(p: any) => <Dot key={p.index} {...p} critical={rows[p.index]?.critical} />}
              activeDot={(p: any) => <Dot key={p.index} {...p} critical={rows[p.index]?.critical} r={5.5} />} />
          </LineChart>
        </ChartContainer>
      )}
    </div>
  );
}

/** Reports the index of the run the tooltip is on (the x value is the run's index). */
function ActiveRun({ onChange }: { onChange: (i: number | undefined) => void }) {
  const label = useActiveTooltipLabel();
  useEffect(() => onChange(label == null ? undefined : Number(label)), [label, onChange]);
  return null;
}

function ticksFor(n: number) {
  if (n <= 4) return Array.from({ length: n }, (_, i) => i);
  const step = (n - 1) / 3;
  return [0, 1, 2, 3].map((k) => Math.round(k * step));
}

function Dot({ cx: x, cy: y, critical, r = 4 }: { cx?: number; cy?: number; critical?: number; r?: number }) {
  if (x == null || y == null) return null;
  return critical
    ? <circle cx={x} cy={y} r={r} fill="var(--panel)" stroke="var(--fail)" strokeWidth={2} />
    : <circle cx={x} cy={y} r={r} fill="var(--info)" stroke="var(--panel)" strokeWidth={2} />;
}

function RunTip({ active, payload, rows, spec }: { active?: boolean; payload?: any[]; rows: any[]; spec: Spec }) {
  const r = active && payload?.length ? rows[payload[0].payload.i] : null;
  if (!r) return null;
  return (
    <div className="grid min-w-48 gap-1 rounded-lg border border-line bg-panel px-2.5 py-2 text-xs shadow-lg">
      <div className="truncate font-medium text-fg">{r.name}</div>
      <div className="text-muted">{new Date(r.at).toLocaleString(LOCALE, { dateStyle: "medium", timeStyle: "short" })} · <span className="mono">{r.version}</span></div>
      <div className="flex justify-between gap-4"><span className="text-muted">{spec.label}</span><span className="font-medium text-fg tabular-nums">{pct(r.rate)}</span></div>
      {r.n != null && <div className="flex justify-between gap-4"><span className="text-muted">Executions</span><span className="tabular-nums text-fg">{r.n}</span></div>}
      <div className="flex justify-between gap-4"><span className="text-muted">{spec.problemsLabel}</span><span className={cx("tabular-nums", r.critical ? "font-medium text-fail" : "text-fg")}>{r.critical}</span></div>
      <div className="pt-0.5 text-faint">Click or press Enter to open the run</div>
    </div>
  );
}
