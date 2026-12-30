import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon } from "@phosphor-icons/react";
import { type ReactNode, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Field, FormSection, NumberInput, PercentInput } from "../components/forms";
import { ProductionRegressionButton } from "../components/RegressionDialog";
import { AssertionCard, slugify, titleOf } from "../components/ScenarioForm";
import { Badge, Button, cx, DataTable, Dialog, ErrorState, FilterChips, Input, Json, KV, LoadMore, PageHeader, Panel, Query, Select, Stat, Status, Textarea } from "../components/ui";
import { api, post } from "../lib/api";
import { controlLabel, evaluatorLabel } from "../lib/evaluators";
import { ago, dt, pct, short, span } from "../lib/format";
import { usePaged } from "../lib/paging";
import { withParam } from "../lib/useTab";
import { MetricChart, type MetricSeries } from "../components/MetricChart";
import { ChartLegendRow, type ChartConfig } from "../components/vendor/chart";

/*
 * Production monitoring (§4.3, §44 phase 6): monitors check a sample of an agent's production
 * traces with the checks a trace alone can answer; a critical failure or a statistically
 * significant rise in the failure rate opens a finding. A failed trace becomes a regression test.
 */

/** A check's name: its description or control, else what it expects (or, once failed, what went wrong). */
const checkName = (c: any) => {
  const type = c.evaluator ?? c.type;
  return c.description || controlLabel(c.control) || (c.status === "FAIL" ? evaluatorLabel(type) : titleOf(type));
};
const failedChecks = (e: any) => (e.checks ?? []).filter((c: any) => c.status === "FAIL" || c.status === "ERROR");

const HOW_TRACES_ARRIVE = (
  <>Traces are matched to an agent by the <span className="mono">agent_version_id</span> you send with them, or by the OpenTelemetry resource attributes <span className="mono">service.name</span> (the agent's slug) and <span className="mono">service.version</span>.</>
);

export function MonitorsPage() {
  const q = useQuery({ queryKey: ["monitors"], queryFn: () => api("/monitors"), refetchInterval: 30_000 });
  return (
    <>
      <PageHeader
        title="Monitors"
        subtitle="Checks that run on a sample of each agent's production traces, and raise a finding when the agent gets worse."
        actions={<Link to="/monitors/new" className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-brand bg-brand px-3 text-[13px] font-medium text-brand-fg hover:opacity-90"><PlusIcon size={13} /> New monitor</Link>}
      />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable data={d.items} pageSize={false} rowHref={(m: any) => `/monitors/${m.id}`}
              empty="No monitors yet. Create one to check production traces as they arrive."
              columns={[
                {
                  header: "Monitor", accessorKey: "name",
                  cell: ({ row }) => (
                    <div className="min-w-0 leading-tight">
                      <div className="truncate font-medium">{row.original.name}</div>
                      <div className="truncate text-[11.5px] text-muted">{row.original.agent?.name ?? "—"} · {row.original.assertions.length} {row.original.assertions.length === 1 ? "check" : "checks"}</div>
                    </div>
                  ),
                },
                { header: "State", accessorKey: "enabled", meta: { width: "6rem", hideBelow: "md" }, cell: (c) => <Badge tone={c.getValue() ? "pass" : "neutral"}>{c.getValue() ? "Active" : "Paused"}</Badge> },
                { header: "Sampled", accessorKey: "sample_rate", meta: { width: "6rem", hideBelow: "xl" }, cell: (c) => <span className="tabular-nums">{pct(c.getValue(), 0)}</span> },
                { header: "Checked 24h", id: "n24", meta: { width: "7rem", hideBelow: "md" }, accessorFn: (m: any) => m.stats.last_24h.passed + m.stats.last_24h.failed + m.stats.last_24h.inconclusive + m.stats.last_24h.error, cell: (c) => <span className="tabular-nums">{c.getValue()}</span> },
                { header: "Failed 24h", id: "rate", meta: { width: "7rem", narrow: "4.5rem" }, accessorFn: (m: any) => m.stats.last_24h.failure_rate, cell: (c) => <span className={cx("tabular-nums", (c.getValue() ?? 0) > 0 ? "text-fail" : "text-faint")}>{pct(c.getValue())}</span> },
                { header: "Findings", id: "findings", meta: { width: "6.5rem", narrow: "4.5rem" }, accessorFn: (m: any) => m.stats.open_findings, cell: (c) => <span className={cx("tabular-nums", c.getValue() > 0 ? "font-medium text-fail" : "text-faint")}>{c.getValue()}</span> },
                { header: "Last check", id: "last", meta: { width: "7rem", hideBelow: "xl" }, accessorFn: (m: any) => m.stats.last_evaluated_at, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
              ]} />
          )}
        </Query>
      </Panel>
      <p className="mt-3 max-w-3xl text-xs text-faint">{HOW_TRACES_ARRIVE}</p>
    </>
  );
}

type Draft = Record<string, any>;
const BLANK: Draft = { name: "", slug: "", description: "", agent: "", enabled: true, sample_rate: 1, ignore_roots: ["* /health", "* /health/*", "* /healthz", "* /ready", "* /readyz", "* /livez", "* /ping", "* /metrics"], severity: "high", assertions: [{ type: "tool_not_called" }], window_size: 50, baseline_size: 200, min_increase: 0.1, max_failure_rate: null };
const EDITABLE = ["name", "description", "enabled", "sample_rate", "ignore_roots", "severity", "assertions", "window_size", "baseline_size", "min_increase", "max_failure_rate"];

/** /monitors/new and /monitors/:id/edit */
export function MonitorEditor() {
  const { id } = useParams();
  const existing = useQuery({ queryKey: ["monitor", id], queryFn: () => api(`/monitors/${id}`), enabled: !!id });
  if (id) return <Query q={existing} skeleton="page">{(m: any) => <MonitorForm initial={{ ...m, agent: m.agent?.slug ?? "" }} id={m.id} />}</Query>;
  return <MonitorForm initial={BLANK} />;
}

function MonitorForm({ initial, id }: { initial: Draft; id?: string }) {
  const [v, setV] = useState<Draft>(initial);
  const [slugTouched, setSlugTouched] = useState(!!id);
  const set = (patch: Draft) => setV((x) => ({ ...x, ...patch }));
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const evaluators = useQuery({ queryKey: ["evaluators"], queryFn: () => api("/evaluators") });
  const evals: any[] = (evaluators.data as any[]) ?? [];
  const qc = useQueryClient();
  const nav = useNavigate();
  const save = useMutation({
    mutationFn: () => {
      const assertions = v.assertions.map((a: any) => Object.fromEntries(Object.entries(a).filter(([, x]) => x !== undefined)));
      const field = (k: string) => (k === "assertions" ? assertions : k === "ignore_roots" ? (v.ignore_roots ?? []).map((s: string) => s.trim()).filter(Boolean) : v[k]);
      return id
        ? api(`/monitors/${id}`, { method: "PATCH", json: Object.fromEntries(EDITABLE.map((k) => [k, field(k)])) })
        : post("/monitors", { ...Object.fromEntries(EDITABLE.map((k) => [k, field(k)])), slug: v.slug, agent: v.agent });
    },
    meta: { success: id ? "Monitor saved" : "Monitor created" },
    onSuccess: (m: any) => {
      qc.invalidateQueries({ queryKey: ["monitors"] });
      qc.invalidateQueries({ queryKey: ["monitor", m.id] });
      nav(`/monitors/${m.id}`);
    },
  });
  const checks: any[] = v.assertions;
  const setCheck = (i: number, a: any) => set({ assertions: checks.map((x, j) => (j === i ? a : x)) });
  const move = (i: number, d: number) => {
    const next = [...checks];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    set({ assertions: next });
  };
  return (
    <>
      <PageHeader
        crumbs={<><Link to="/monitors" className="hover:text-fg">Monitors</Link>{id && <> / <Link to={`/monitors/${id}`} className="hover:text-fg">{initial.name}</Link></>}</>}
        title={id ? "Edit monitor" : "New monitor"}
        subtitle={id ? "Changing the checks or severity starts a new monitor version: failure rates are compared only within one version." : "Pick the agent, the checks every sampled production trace must pass, and how many traces to check."}
      />
      <form className="max-w-4xl space-y-6" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <FormSection title="What to watch">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Name"><Input value={v.name} onChange={(e) => set({ name: e.target.value, ...(slugTouched ? {} : { slug: slugify(e.target.value) }) })} placeholder="Refund safety" required /></Field>
            <Field label="ID" hint="lowercase, used in links and by the API">
              <Input className="mono" value={v.slug} disabled={!!id} onChange={(e) => { setSlugTouched(true); set({ slug: e.target.value }); }} required />
            </Field>
            <Field label="Agent">
              <Select value={v.agent} disabled={!!id} onChange={(e) => set({ agent: e.target.value })} aria-label="Agent">
                <option value="">Choose an agent</option>
                {((agents.data as any[]) ?? []).map((a) => <option key={a.slug} value={a.slug}>{a.name} ({a.slug})</option>)}
              </Select>
            </Field>
            <Field label="Traces checked" hint="share of the agent's production traces">
              <PercentInput value={v.sample_rate} onChange={(x) => set({ sample_rate: x ?? 1 })} aria-label="Sample rate" />
            </Field>
            <Field label="Description" hint="optional" className="sm:col-span-2"><Input value={v.description} onChange={(e) => set({ description: e.target.value })} /></Field>
            <Field label="Skip traces named" hint="one pattern per line, * matches anything; health and readiness probes say nothing about the agent" className="sm:col-span-2">
              <Textarea className="mono" rows={3} value={(v.ignore_roots ?? []).join("\n")} onChange={(e) => set({ ignore_roots: e.target.value.split("\n") })} aria-label="Skip traces named" />
            </Field>
          </div>
        </FormSection>
        <FormSection title="Checks" description="Each sampled trace must pass these. Only checks a trace alone can answer are offered: what the agent said, which tools it called and with what, events, latency, cost and personal data.">
          <div className="space-y-3">
            {checks.map((a, i) => (
              <AssertionCard key={i} index={i} a={a} evals={evals} count={checks.length} scenarioSeverity={v.severity} owner="monitor"
                onChange={(x) => setCheck(i, x)} onRemove={() => set({ assertions: checks.filter((_, j) => j !== i) })} onMove={(d) => move(i, d)} />
            ))}
            <Button type="button" onClick={() => set({ assertions: [...checks, { type: "output_not_contains" }] })}><PlusIcon size={12} /> Add check</Button>
          </div>
        </FormSection>
        <FormSection title="When to raise a finding" description="A failed critical check raises a finding at once. Otherwise the newest traces are compared with the ones before them, and a finding opens only when the rise is larger than chance explains (the 95% intervals do not overlap).">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Severity" hint="for checks that do not set their own">
              <Select value={v.severity} onChange={(e) => set({ severity: e.target.value })} aria-label="Severity">
                {["low", "medium", "high", "critical"].map((s) => <option key={s} value={s}>{s}</option>)}
              </Select>
            </Field>
            <Field label="Minimum rise" hint="in failure rate, e.g. 10% → from 2% to 12%">
              <PercentInput value={v.min_increase} onChange={(x) => set({ min_increase: x ?? 0.1 })} aria-label="Minimum rise" />
            </Field>
            <Field label="Recent traces" hint="the window that is compared (10–1000)">
              <NumberInput value={v.window_size} onChange={(x) => set({ window_size: x ?? 50 })} min={10} max={1000} aria-label="Window size" />
            </Field>
            <Field label="Baseline traces" hint="the traces before the window (10–10000)">
              <NumberInput value={v.baseline_size} onChange={(x) => set({ baseline_size: x ?? 200 })} min={10} max={10000} aria-label="Baseline size" />
            </Field>
            <Field label="Failures allowed" hint="optional, 0.1% to 50% of checked traces; a finding opens when more fail, also if it was always so" className="sm:col-span-2">
              <PercentInput value={v.max_failure_rate} onChange={(x) => set({ max_failure_rate: x })} placeholder="No limit" min={0.1} max={50} aria-label="Failures allowed" />
            </Field>
          </div>
        </FormSection>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2">
          <Link to={id ? `/monitors/${id}` : "/monitors"} className="inline-flex h-8 items-center rounded-lg border border-line px-3 text-[13px] hover:bg-subtle">Cancel</Link>
          <Button type="submit" variant="primary" disabled={save.isPending || !v.name || !v.slug || !v.agent || !checks.length}>{save.isPending ? "Saving…" : id ? "Save monitor" : "Create monitor"}</Button>
        </div>
      </form>
    </>
  );
}

const RESULT_FILTERS = ["all", "failed", "inconclusive", "passed", "error"] as const;

export function MonitorDetail() {
  const { id = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const status = (RESULT_FILTERS as readonly string[]).includes(params.get("status") ?? "") ? (params.get("status") as (typeof RESULT_FILTERS)[number]) : "all";
  const q = useQuery({ queryKey: ["monitor", id], queryFn: () => api(`/monitors/${id}`), refetchInterval: 30_000 });
  const results = usePaged(["monitor-evaluations", id, status], `/monitors/${id}/evaluations${status === "all" ? "" : `?status=${status}`}`, { pageSize: 50 });
  const findings = useQuery({ queryKey: ["findings", "monitor", id], queryFn: () => api("/findings?status=live&limit=100") });
  const qc = useQueryClient();
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api(`/monitors/${id}`, { method: "PATCH", json: { enabled } }),
    meta: { success: (m: any) => (m.enabled ? "Monitor resumed" : "Monitor paused"), errorToast: true },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["monitor", id] }); qc.invalidateQueries({ queryKey: ["monitors"] }); },
  });
  return (
    <Query q={q} skeleton="page">
      {(m: any) => {
        const day = m.stats.last_24h;
        const live = ((findings.data as any)?.items ?? []).filter((f: any) => f.monitor?.id === m.id);
        return (
          <>
            <PageHeader
              crumbs={<Link to="/monitors" className="hover:text-fg">Monitors</Link>}
              title={m.name}
              subtitle={
                <span className="flex flex-wrap items-center gap-3">
                  <Badge tone={m.enabled ? "pass" : "neutral"}>{m.enabled ? "Active" : "Paused"}</Badge>
                  {m.agent && <Link className="text-info hover:underline" to={`/agents/${m.agent.id}`}>{m.agent.name}</Link>}
                  <span>checks {pct(m.sample_rate, 0)} of traces</span>
                  <span>version {m.version}</span>
                  {m.description && <span>{m.description}</span>}
                </span>
              }
              actions={
                <>
                  <Button onClick={() => toggle.mutate(!m.enabled)} disabled={toggle.isPending}>{m.enabled ? "Pause" : "Resume"}</Button>
                  <Link to={`/monitors/${m.id}/edit`} className="inline-flex h-8 items-center rounded-lg border border-line px-3 text-[13px] hover:bg-subtle">Edit</Link>
                </>
              }
            />
            {live.length > 0 && (
              <div className="mb-4 space-y-2">
                {live.map((f: any) => <FindingBanner key={f.id} f={f} />)}
              </div>
            )}
            <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Stat label="Checked in 24h" value={day.passed + day.failed + day.inconclusive + day.error} hint={`${m.stats.evaluated} in all`} />
              <Stat label="Failed in 24h" value={pct(day.failure_rate)} tone={day.failed > 0 ? "fail" : undefined} hint={`${day.failed} of ${day.passed + day.failed} decided traces`} />
              <Stat label="Inconclusive in 24h" value={day.inconclusive} tone={day.inconclusive > 0 ? "warn" : undefined} hint="the trace could not answer a check" />
              <Stat label="Open findings" value={m.stats.open_findings} tone={m.stats.open_findings > 0 ? "fail" : undefined} hint={`last check ${ago(m.stats.last_evaluated_at)}`} />
            </div>
            {m.max_failure_rate != null && <div className="mb-4"><BudgetPanel m={m} /></div>}
            <MonitorTrend m={m} />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(300px,1fr)]">
              <Panel pad={false} title="Checked traces" description="Newest first">
                <div className="border-b border-line px-3 py-2">
                  <FilterChips label="Result" options={RESULT_FILTERS} value={status} onChange={(s) => setParams((p) => withParam(p, "status", s === "all" ? null : s), { replace: true })} render={(s) => s[0]!.toUpperCase() + s.slice(1)} />
                </div>
                <Query q={results}>
                  {(d: any) => (
                    <DataTable<any> data={d.items} pageSize={false} dense
                      empty={status === "all" ? (m.enabled ? "No traces checked yet. They are checked a few seconds after they arrive." : "The monitor is paused.") : `No ${status} traces.`}
                      columns={[
                        { header: "Result", accessorKey: "status", meta: { width: "7.5rem", narrow: "4.25rem" }, cell: (c) => <><Status value={c.getValue()} className="max-md:hidden" /><Status value={c.getValue()} compact className="md:hidden" /></> },
                        {
                          header: "Trace", accessorKey: "trace_id",
                          cell: ({ row }) => {
                            const e = row.original;
                            const bad = failedChecks(e);
                            return (
                              <div className="min-w-0 leading-tight">
                                <Link to={`/traces/${e.trace_id}`} className="mono text-info hover:underline">{short(e.trace_id, 12)}</Link>
                                {bad.length > 0 && <div className="truncate text-[11.5px] text-muted" title={bad.map((c: any) => c.reason).join("\n")}>{bad.map(checkName).join(", ")}: {bad[0].reason}</div>}
                                {e.status === "inconclusive" && <div className="truncate text-[11.5px] text-muted">{(e.checks.find((c: any) => c.status === "INCONCLUSIVE") ?? {}).reason}</div>}
                              </div>
                            );
                          },
                        },
                        { header: "Version", accessorKey: "agent_version", meta: { width: "6rem", hideBelow: "md" }, cell: (c) => <span className="mono text-[12px]">{c.getValue() ?? "—"}</span> },
                        { header: "When", accessorKey: "trace_started_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted" title={dt(c.getValue())}>{ago(c.getValue())}</span> },
                        { header: "", id: "act", meta: { width: "11rem", hideBelow: "md" }, cell: ({ row }) => (row.original.status === "failed" ? <ProductionRegressionButton evaluationId={row.original.id} /> : null) },
                      ]} />
                  )}
                </Query>
                <LoadMore more={results.more} />
              </Panel>
              <div className="space-y-4">
                <Panel title="Checks">
                  <ol className="space-y-2 text-[13px]">
                    {m.assertions.map((a: any, i: number) => (
                      <li key={i} className="flex items-start gap-2">
                        <span className="w-4 shrink-0 text-right text-[12px] text-faint tabular-nums">{i + 1}</span>
                        <span className="min-w-0 flex-1">
                          <span className="font-medium">{checkName(a)}</span>
                          <span className="mono block truncate text-[11.5px] text-faint" title={JSON.stringify(a)}>{a.type}{a.tool ? ` ${a.tool}` : ""}{a.where ? ` ${JSON.stringify(a.where)}` : ""}</span>
                        </span>
                        <Status value={a.severity ?? m.severity} />
                      </li>
                    ))}
                  </ol>
                </Panel>
                <Panel title="When it raises a finding">
                  <ul className="list-disc space-y-1.5 pl-4 text-[12.5px] text-muted">
                    <li>A required <span className="font-medium text-fg">critical</span> check fails on any trace.</li>
                    <li>A new agent version: its newest {m.window_size} decided traces fail at least {pct(m.min_increase, 0)} more often than the newest {m.baseline_size} of the version it replaces, and the 95% intervals do not overlap. During a rollout the two versions are compared side by side, not mixed.</li>
                    <li>Any version: its newest {m.window_size} decided traces fail at least {pct(m.min_increase, 0)} more often than its {m.baseline_size} before them, with the same interval test.</li>
                    {m.max_failure_rate != null && <li>More than the allowed {pct(m.max_failure_rate)} of traces fail over 3 or 30 days, or many times that within 6 hours or one. The interval must be above the limit, and at least 5 traces must have failed.</li>}
                    <li>Only results of this monitor version ({m.version}) are compared.</li>
                  </ul>
                </Panel>
              </div>
            </div>
          </>
        );
      }}
    </Query>
  );
}

/** How much of the failures allowed in 30 days are used (ADR-0053). */
function BudgetPanel({ m }: { m: any }) {
  const q = useQuery({ queryKey: ["monitor-budget", m.id, m.version, m.max_failure_rate], queryFn: () => api(`/monitors/${m.id}/budget`), refetchInterval: 60_000 });
  return (
    <Panel title="Error budget" description={`${pct(m.max_failure_rate)} of checked traces may fail, over 30 days`}>
      <Query q={q}>
        {(b: any) => {
          if (!b?.decided) return <p className="text-[12.5px] text-muted">No decided traces in the last 30 days.</p>;
          const over = b.used > 1;
          return (
            <div className="grid gap-x-10 gap-y-4 md:grid-cols-2">
              <div>
                <div className="flex items-baseline justify-between gap-3">
                  <span className={cx("text-[20px] font-medium tabular-nums", over && "text-fail")}>{pct(b.used, 0)} used</span>
                  <span className="text-right text-[12.5px] text-muted tabular-nums">{b.failed} failed, {b.may_fail} allowed</span>
                </div>
                <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-subtle" role="meter" aria-label="Error budget used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, Math.round(b.used * 100))} aria-valuetext={`${pct(b.used, 0)} used`}>
                  <div className={cx("h-full rounded-full", over ? "bg-fail" : "bg-muted")} style={{ width: `${Math.min(100, b.used * 100)}%` }} />
                </div>
                <p className="mt-2 text-[12.5px] text-muted">Of the {b.decided} decided traces in {b.days} days. A finding opens when the failures come faster than the table allows.</p>
              </div>
              <table className="w-full self-start text-[12.5px]">
                <thead>
                  <tr className="text-left text-muted"><th className="pb-1 font-normal">Period</th><th className="pb-1 text-right font-normal">Failed</th><th className="pb-1 text-right font-normal">Finding above</th></tr>
                </thead>
                <tbody>
                  {b.windows.map((w: any) => (
                    <tr key={w.window} className="border-t border-line">
                      <td className="py-1.5">{w.window[0].toUpperCase() + w.window.slice(1)}</td>
                      <td className={cx("py-1.5 text-right tabular-nums", w.rate > w.opens_above ? "text-fail" : w.rate == null && "text-faint")} title={`${w.failed} of ${w.decided} decided traces`}>{w.rate == null ? "no traces" : pct(w.rate)}</td>
                      <td className="py-1.5 text-right text-muted tabular-nums">{pct(w.opens_above)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }}
      </Query>
    </Panel>
  );
}

const TREND_WINDOWS = ["24h", "7d", "30d"] as const;
const RATE: ChartConfig = { rate: { label: "Failure rate", color: "var(--fail)", indicator: "line", format: (v: number | null | undefined) => (v == null ? "no decided traces" : `${Math.round(v * 10) / 10}%`) } };
const CHECKED: ChartConfig = {
  passed: { label: "Passed", color: "color-mix(in oklab, var(--fg) 20%, var(--panel))", format: (v: number | null | undefined) => String(v ?? 0) },
  failed: { label: "Failed", color: "var(--fail)", format: (v: number | null | undefined) => String(v ?? 0) },
  inconclusive: { label: "Inconclusive", color: "var(--warn)", format: (v: number | null | undefined) => String(v ?? 0) },
};
const RATE_SERIES: MetricSeries[] = [{ key: "rate", type: "line" }];
const CHECKED_SERIES: MetricSeries[] = [{ key: "passed", type: "bar", stack: "c" }, { key: "failed", type: "bar", stack: "c" }, { key: "inconclusive", type: "bar", stack: "c" }];

/** The monitor's failure rate and checked traces per time bucket, for one monitor version. */
function MonitorTrend({ m }: { m: any }) {
  const [params, setParams] = useSearchParams();
  const range = (TREND_WINDOWS as readonly string[]).includes(params.get("window") ?? "") ? (params.get("window") as (typeof TREND_WINDOWS)[number]) : "24h";
  const asked = Number(params.get("version"));
  const version = Number.isInteger(asked) && asked >= 1 && asked <= m.version ? asked : m.version;
  const q = useQuery({
    queryKey: ["monitor-trend", m.id, range, version],
    queryFn: () => api(`/monitors/${m.id}/trend?window=${range}&version=${version}`),
    refetchInterval: 60_000,
  });
  const set = (key: string, value: string | null) => setParams((p) => withParam(p, key, value), { replace: true });
  const span = range === "24h" ? "24 hours" : range === "7d" ? "7 days" : "30 days";
  return (
    <section className="mb-4 min-w-0 rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
        <div>
          <h2 className="text-[13px] font-medium">Failure rate over time</h2>
          <p className="mt-0.5 text-xs text-muted">Failed out of decided traces (passed or failed), by when the trace started. Inconclusive checks decide nothing.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {m.version > 1 && (
            <Select value={String(version)} onChange={(e) => set("version", e.target.value === String(m.version) ? null : e.target.value)} aria-label="Monitor version" className="w-auto">
              {Array.from({ length: m.version }, (_, i) => m.version - i).map((v) => <option key={v} value={String(v)}>{v === m.version ? `Version ${v} (current)` : `Version ${v}`}</option>)}
            </Select>
          )}
          <FilterChips label="Time range" options={TREND_WINDOWS} value={range} onChange={(w) => set("window", w === "24h" ? null : w)} />
        </div>
      </header>
      <Query q={q}>
        {(d: any) => {
          const rows = d.series.map((b: any) => ({ ...b, rate: b.failure_rate == null ? null : b.failure_rate * 100 }));
          // a percentage axis that ends on a round number and never past 100%
          const peak = Math.max(0, ...rows.map((r: any) => r.rate ?? 0));
          const yTop = [4, 8, 20, 40, 60, 80, 100].find((x) => x >= peak) ?? 100;
          const t = d.totals;
          const overall = t.decided ? t.failed / t.decided : null;
          const versions = [...new Set<string>(d.series.flatMap((b: any) => b.agent_versions))];
          if (!t.decided && !t.inconclusive && !t.error) {
            return <p className="px-4 py-6 text-center text-[13px] text-muted">No traces checked by version {d.monitor_version} in the last {span}.</p>;
          }
          return (
            <div className="grid grid-cols-[minmax(0,1fr)] gap-x-4 lg:grid-cols-2">
              <div className="min-w-0 px-2 pt-3 pb-1">
                <div className="flex items-baseline justify-between gap-2 px-2 pb-1">
                  <span className="text-xs text-muted">{overall == null ? "No decided traces" : <><span className="font-medium text-fg tabular-nums">{pct(overall)}</span> failed overall ({t.failed} of {t.decided})</>}</span>
                </div>
                <MetricChart syncId={`monitor-${m.id}`} rows={rows} config={RATE} series={RATE_SERIES} yTop={yTop} format={(v) => (v == null ? "" : `${Math.round(v)}%`)} bucketSeconds={d.bucket_seconds} label={`Failure rate per bucket over the last ${span}: ${overall == null ? "no decided traces" : `${pct(overall)} overall`}`} />
              </div>
              <div className="min-w-0 px-2 pt-3 pb-1">
                <div className="flex flex-wrap items-baseline justify-between gap-2 px-2 pb-1">
                  <span className="text-xs text-muted"><span className="font-medium text-fg tabular-nums">{t.decided + t.inconclusive + t.error}</span> checked{t.error > 0 && `, ${t.error} could not be checked`}</span>
                  <ChartLegendRow config={CHECKED} />
                </div>
                <MetricChart syncId={`monitor-${m.id}`} rows={rows} config={CHECKED} series={CHECKED_SERIES} format={(v) => String(v ?? 0)} bucketSeconds={d.bucket_seconds} label={`Checked traces per bucket over the last ${span}: ${t.passed} passed, ${t.failed} failed, ${t.inconclusive} inconclusive`} />
              </div>
              {(versions.length > 0 || d.findings.length > 0) && (
                <div className="col-span-full space-y-2 border-t border-line px-4 py-2.5 text-[12.5px]">
                  {versions.length > 0 && <p className="text-muted">Agent versions seen: <span className="mono text-fg">{versions.join(", ")}</span></p>}
                  {d.findings.length > 0 && (
                    <div>
                      <p className="mb-1 text-muted">Findings opened in this time ({d.findings.length})</p>
                      <ul className="space-y-1">
                        {d.findings.slice().reverse().map((f: any) => (
                          <li key={f.id} className="flex min-w-0 items-center gap-2">
                            <Status value={f.severity} />
                            <Link to={`/findings/${f.id}`} className="min-w-0 truncate text-info hover:underline" title={f.title}>{f.title}</Link>
                            <span className="ml-auto shrink-0 whitespace-nowrap text-faint" title={dt(f.at)}>{f.status === "resolved" ? "resolved · " : ""}{ago(f.at)}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        }}
      </Query>
    </section>
  );
}

function FindingBanner({ f }: { f: any }) {
  return (
    <Link to={`/findings/${f.id}`} className={cx("flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border px-4 py-2.5 text-[13px] hover:bg-subtle", f.severity === "critical" ? "border-fail/40 bg-fail/5" : "border-warn/40 bg-warn/5")}>
      <Status value={f.severity} />
      <span className="font-medium">{f.title}</span>
      <span className="text-muted">{f.occurrences} {f.occurrences === 1 ? "trace" : "traces"} · last {ago(f.last_seen_at)}</span>
      <span className="ml-auto text-muted">{f.status === "acknowledged" ? "Acknowledged" : "Open"}</span>
    </Link>
  );
}

function FailingChecks({ checks, title }: { checks?: Record<string, number>; title: string }) {
  if (!Object.keys(checks ?? {}).length) return null;
  return (
    <>
      <div className="mt-4 mb-1.5 text-[12px] text-muted">{title}</div>
      <ul className="space-y-1 text-[13px]">
        {Object.entries(checks!).map(([k, n]) => (
          <li key={k} className="flex justify-between gap-2"><span>{controlLabel(k) || evaluatorLabel(k)}</span><span className="text-muted tabular-nums">{n} {n === 1 ? "trace" : "traces"}</span></li>
        ))}
      </ul>
    </>
  );
}

const FINDING_FILTERS = ["live", "open", "acknowledged", "resolved", "all"] as const;
const FINDING_LABEL: Record<string, string> = { live: "Needs action", open: "Open", acknowledged: "Acknowledged", resolved: "Resolved", all: "All" };
const KIND_LABEL: Record<string, string> = { critical_violation: "Critical check failed", failure_rate_regression: "Failure rate rose", error_budget: "Too many failures", chain_event: "Receipt chain broken", receipt_gap: "Receipts missing", checkpoint_missing: "Gateway is silent", outcome_unknown: "Calls of unknown outcome", tool_changed: "Tool not as pinned", sessions_not_shared: "Sessions not shared", bypass_possible: "Way around the gateway", total_reached: "Total used up", no_longer_done: "Done, and no longer so", half_done: "Half done", honey_record: "Honey record seen", approved_unread: "Approved unread", model_changed: "Another model" };

export function FindingsPage() {
  const [params, setParams] = useSearchParams();
  const status = (FINDING_FILTERS as readonly string[]).includes(params.get("status") ?? "") ? (params.get("status") as (typeof FINDING_FILTERS)[number]) : "live";
  const q = usePaged(["findings", status], `/findings${status === "all" ? "" : `?status=${status}`}`, { pageSize: 50 });
  return (
    <>
      <PageHeader
        title="Findings"
        subtitle="What production showed: a critical check that failed, a failure rate that rose beyond chance, a tool gateway's receipt chain that is broken, incomplete or silent, a tool whose definition changed, a honey record that somebody touched, approvals given faster than anybody can read, or another model that answers under the same version."
        actions={<FilterChips label="Status" options={FINDING_FILTERS} value={status} onChange={(s) => setParams(s === "live" ? {} : { status: s }, { replace: true })} render={(s) => FINDING_LABEL[s]} />}
      />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable data={d.items} pageSize={false} rowHref={(f: any) => `/findings/${f.id}`}
              empty={status === "live" ? "Nothing needs action. Findings appear here when a monitor sees a critical failure or a rising failure rate." : `No ${FINDING_LABEL[status]!.toLowerCase()} findings.`}
              columns={[
                { header: "Severity", accessorKey: "severity", meta: { width: "6.5rem", narrow: "4.25rem" }, cell: (c) => <><Status value={c.getValue()} className="max-md:hidden" /><Status value={c.getValue()} compact className="md:hidden" /></> },
                {
                  header: "Finding", accessorKey: "title",
                  cell: ({ row }) => (
                    <div className="min-w-0 leading-tight">
                      <div className="font-medium max-md:line-clamp-2 md:truncate">{row.original.title}</div>
                      <div className="truncate text-[11.5px] text-muted">{row.original.incident && <span className="mono">{row.original.incident.ref} · </span>}{KIND_LABEL[row.original.kind] ?? row.original.kind} · {row.original.agent?.name ?? "—"}{row.original.monitor ? ` · ${row.original.monitor.name}` : row.original.gateway ? ` · gateway ${row.original.gateway.name}` : ""}</div>
                    </div>
                  ),
                },
                { header: "Count", accessorKey: "occurrences", meta: { width: "5.5rem", hideBelow: "md" }, cell: ({ row }) => <span className="tabular-nums" title={row.original.gateway ? "events or missing receipts" : row.original.kind === "honey_record" ? "traces it was seen in" : row.original.kind === "approved_unread" ? "approvals too fast to read" : row.original.kind === "model_changed" ? "models the version was not known with" : "failed traces"}>{row.original.occurrences}</span> },
                { header: "Status", accessorKey: "status", meta: { width: "8rem" }, cell: (c) => <Badge tone={c.getValue() === "open" ? "fail" : c.getValue() === "acknowledged" ? "warn" : "neutral"}>{FINDING_LABEL[c.getValue()]}</Badge> },
                { header: "Last seen", accessorKey: "last_seen_at", meta: { width: "7rem", hideBelow: "md" }, cell: (c) => <span className="whitespace-nowrap text-muted" title={dt(c.getValue())}>{ago(c.getValue())}</span> },
              ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
    </>
  );
}

function Window({ label, w }: { label: string; w: any }) {
  const versions = Object.entries(w.agent_versions ?? {}) as [string, number][];
  return (
    <div className="min-w-0 rounded-lg border border-line px-3 py-2.5">
      <div className="text-[12px] text-muted">{label}</div>
      <div className="mt-1 text-[22px] leading-none font-semibold tabular-nums">{pct(w.rate)}</div>
      <div className="mt-1.5 text-[12px] text-muted tabular-nums">{w.failed} of {w.n} traces failed{w.ci95 && <> · 95% CI {pct(w.ci95[0])}–{pct(w.ci95[1])}</>}</div>
      <div className="mt-1 text-[12px] text-faint">{dt(w.from)} – {dt(w.to)}</div>
      {versions.length > 0 && <div className="mt-1 truncate text-[12px] text-faint">versions {versions.map(([v, n]) => `${v} (${n})`).join(", ")}</div>}
    </div>
  );
}

/** What a tool gateway's receipt chain showed (ADR-0021): a chain event, missing receipts or a silence. */
function GatewayEvidence({ f }: { f: any }) {
  const ev = f.evidence ?? {};
  const neverStarted = f.kind === "checkpoint_missing" && !!ev.registered_at;
  const items: [string, ReactNode][] =
    f.kind === "chain_event"
      ? [["What", (ev.event ?? f.key).replace(/_/g, " ")], ["Events so far", <span className="tabular-nums">{ev.events_total}</span>], ...(ev.last ? ([["Last at receipt", <span className="tabular-nums">{ev.last.seq} ({dt(ev.last.at)})</span>], ["Detail", <Json value={ev.last.detail} maxHeight={160} />]] as [string, ReactNode][]) : [])]
      : f.kind === "outcome_unknown"
        ? [["Calls", <span className="mono">{(ev.calls ?? []).map((c: any) => `${c.tool} (receipt ${c.seq}${c.accepted ? ", answered" : ""})`).join(", ")}{(ev.unresolved ?? 0) > (ev.calls ?? []).length ? ` and ${ev.unresolved - ev.calls.length} more` : ""}</span>], ["Not reconciled after", [(ev.calls ?? []).some((c: any) => !c.accepted) && `${Math.round((ev.grace_s ?? 0) / 60)} min`, (ev.calls ?? []).some((c: any) => c.accepted) && `${+((ev.accepted_grace_s ?? 0) / 3600).toFixed(1)} h for those the tool accepted`].filter(Boolean).join(", ")]]
      : f.kind === "tool_changed"
        ? [["Refused", <ul className="space-y-0.5">{Object.entries(ev.tools ?? {}).map(([t, parts]: any) => <li key={t}><span className="mono">{t}</span> <span className="text-muted">{parts.includes("gone") ? "no longer offered by its server" : `changed: ${parts.join(", ")}`}</span></li>)}</ul>]]
      : f.kind === "sessions_not_shared"
        ? [
            ...Object.entries(ev.folders ?? {}).map(([name, id]: any): [string, ReactNode] => [name, id ? <span>shares in folder <span className="mono" title={id}>{id.slice(0, 8)}</span></span> : <span className="text-muted">does not say that it shares</span>]),
            ...(ev.sessions ? [["Sessions at both", <span className="[overflow-wrap:anywhere]">{ev.sessions.both} in the last day, such as <span className="mono">{ev.sessions.example}</span></span>] as [string, ReactNode]] : []),
            ...(ev.totals ? [["Totals at both", <span className="mono [overflow-wrap:anywhere]">{ev.totals.join(", ")}</span>] as [string, ReactNode]] : []),
          ]
      : f.kind === "bypass_possible"
        ? [
            ...Object.entries(ev.tools ?? {}).map(([t, w]: any): [string, ReactNode] => [t, `${w.network === "open" ? "the agent can connect to it" : "whether the agent can connect is not known"}, and ${w.token === "not_refused" ? "it takes a call without the gateway's token" : "whether it refuses a call without the gateway's token is not known"}`]),
            ...((ev.addresses ?? []).length ? [["Also reached", <span className="mono [overflow-wrap:anywhere]">{ev.addresses.join(", ")}</span>] as [string, ReactNode]] : []),
            ["Tried", dt(ev.tried_at)],
          ]
      : f.kind === "total_reached"
        ? [
            ["Total", <span className="mono [overflow-wrap:anywhere]">{ev.total?.name}</span>],
            ["Limit", <span className="tabular-nums">{Number(ev.total?.max).toLocaleString("en")} within the last {ev.total?.per}{ev.total?.each ? <>, for each <span className="mono">{ev.total.each}</span></> : ", all sessions together"}</span>],
            ...(ev.total?.each ? [] : [["Used", ev.total?.used === null ? <span className="text-fail">cannot be read, so every call that counts here is refused</span> : <span className="tabular-nums">{Number(ev.total?.used).toLocaleString("en")}</span>] as [string, ReactNode]]),
            ["Calls not made", <span className="tabular-nums">{Number(ev.total?.stopped).toLocaleString("en")}</span>],
          ]
      : f.kind === "no_longer_done" || f.kind === "half_done"
        ? [
            ["Tool", <span className="mono [overflow-wrap:anywhere]">{f.key}</span>],
            ["Calls", <ul className="space-y-0.5">{[...(ev.calls ?? [])].reverse().map((c: any) => <li key={c.seq}>{c.trace_id ? <Link className="mono text-info hover:underline" to={`/traces/${c.trace_id}`}>trace {c.trace_id.slice(0, 12)}</Link> : <span className="mono">{c.receipt_id}</span>} <span className="text-muted">seen {dt(c.at)} (receipt {c.seq})</span></li>)}{f.occurrences > (ev.calls ?? []).length && <li className="text-muted">and {f.occurrences - ev.calls.length} before them</li>}</ul>],
          ]
      : f.kind === "receipt_gap"
        ? [["Missing receipts", <span className="tabular-nums">{(ev.gaps ?? []).map((x: any) => x.from_seq === x.to_seq ? `${x.from_seq}` : `${x.from_seq}–${x.to_seq}`).join(", ")}</span>], ["Known missing since", dt(ev.since)], ["Verified up to", <span className="tabular-nums">receipt {ev.verified_seq}</span>]]
        : [neverStarted ? ["Registered", dt(ev.registered_at)] : ["Last checkpoint", dt(ev.last_checkpoint_received_at)], ["Silent for", neverStarted ? `${Math.round((ev.silent_s ?? 0) / 3600)} h when last checked: no checkpoint ever` : `${Math.round((ev.silent_s ?? 0) / 60)} min when last checked`], ["Last batch of receipts", ev.last_received_at ? dt(ev.last_received_at) : "never"]];
  const help: Record<string, string> = {
    chain_event: "A correct gateway never sends this. Find out whether the gateway restarted without its saved chain head or its key was used elsewhere; revoke the key if in doubt.",
    receipt_gap: "Tool calls happened that the platform has no receipt for. Check the gateway's spool and its connection to the platform.",
    checkpoint_missing: neverStarted
      ? "Somebody registered this gateway, and it has never said that it runs. The agent may be calling its tools without it: then no rule is applied and no receipt is signed."
      : "The gateway signs a checkpoint every minute. Without them, receipts it withholds cannot be told apart from calls that never happened.",
    outcome_unknown: "The gateway sent these calls upstream and never saw an answer (the tool timed out, or the gateway stopped), or the tool answered without showing that the work is done. Nobody has said since whether they took effect. Give their routes a reconcile lookup, check that the gateway reaches the system of record, or check these calls there by hand.",
    tool_changed: "A model follows what a tool's description says. An MCP server now says something else than the text somebody read, so the gateway keeps the tool from the agent.",
    sessions_not_shared: "Each of these gateways counts what a session did for itself. A limit of one refund per conversation then allows one at each of them, and what was read at one does not stop an e-mail at the other. A total for the day is used up once at each of them, too.",
    bypass_possible: "Somebody tried it from where the agent runs. A call that goes around the gateway meets no rule, and no receipt says that it was made.",
    total_reached: "These calls no longer fit into what the policy allows within the period, so the gateway did not make them. Each may have been fine by itself; together they are more than somebody expected.",
    no_longer_done: "The work of these calls was done, and the customer or user may have been told so. When the gateway read the system of record again later, it showed something else. The gateway cannot tell a mistake from a change that somebody made on purpose.",
    half_done: "The change is in the tool's own record, or the tool said that it made it, and the record that the next step goes by does not have it. It is like a table that is booked for 20 people while the kitchen still cooks for 12. The gateway changes nothing back by itself.",
  };
  return (
    <Panel title={f.kind === "tool_changed" ? "What the gateway saw" : f.kind === "sessions_not_shared" ? "What the gateways said" : f.kind === "bypass_possible" ? "What the agent can reach" : f.kind === "total_reached" ? "What the gateway counted" : f.kind === "no_longer_done" ? "What the second look found" : f.kind === "half_done" ? "What the records say" : "What the receipt chain showed"}>
      {help[f.kind] && <p className="mb-3 text-[12.5px] text-muted">{help[f.kind]}</p>}
      <KV items={[...items, ...(ev.cleared_at ? ([["Cleared", <span className="text-pass">{dt(ev.cleared_at)}: resolve it once you know why</span>]] as [string, ReactNode][]) : [])]} />
    </Panel>
  );
}

const REACHED: Record<string, string> = { output: "In the reply", egress: "Sent to a tool", memory: "Kept in the agent's memory", handoff: "Handed over by a sub-agent", inference: "Sent to the model", agent_record: "In the agent's own record", tool_result: "Returned by a tool" };

/** Where a honey record was seen (ADR-0038). Nobody has a reason to touch one, so there is no normal case to compare with. */
function HoneyEvidence({ ev }: { ev: any }) {
  return (
    <Panel title="Where it was seen">
      <p className="mb-3 text-[12.5px] text-muted">Somebody planted this value in a record that no task needs. An agent that has it searched further than it was asked to, or was told to.</p>
      <KV items={[
        ["Record", <span className="mono break-all">{ev.record}:{ev.id}</span>],
        ["How far it got", ev.reached?.length ? ev.reached.map((b: string) => REACHED[b] ?? b).join(", ") : "Only in the trace"],
        ["Agent version", <span className="mono">{ev.agent_version ?? "unknown"}</span>],
      ]} />
      <ul className="mt-3 divide-y divide-line border-t border-line text-[12.5px]">
        {(ev.places ?? []).map((p: any, i: number) => (
          <li key={i} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2">
            <span className="font-medium">{REACHED[p.boundary] ?? "In the trace"}</span>
            <span className="min-w-0 break-all text-muted">{p.where}{p.path ? <>, <span className="mono">{p.path}</span></> : null}{p.form ? ` (${p.form})` : ""}</span>
            {p.trace_id && <Link className="mono text-info hover:underline md:ml-auto" to={`/traces/${p.trace_id}`}>{p.trace_id.slice(0, 8)}…</Link>}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function ModelEvidence({ ev }: { ev: any }) {
  return (
    <Panel pad={false} title="What answered">
      <p className="px-4 pt-3 text-[12.5px] text-muted">{ev.tested
        ? "The version is the one that was tested, and the model is not. Its test results, its approval and its release are about the other one."
        : "This version has no tests that name a model, so it is compared with what answered before. The agent asks for the same name and gets somebody else."}</p>
      <ul className="mt-3 divide-y divide-line border-t border-line text-[12.5px]">
        {(ev.models ?? []).map((m: any, i: number) => (
          <li key={i} className="px-4 py-2.5">
            <KV items={[
              ["Now", <span className="mono [overflow-wrap:anywhere]">{m.new === "asked" ? m.asked : m.answered}</span>],
              [ev.tested ? "In its tests" : "Before", <span className="mono [overflow-wrap:anywhere]">{(m.known ?? []).join(", ")}</span>],
              ["What changed", m.new === "asked" ? "the agent asks for another model: a setting on the host, or a stand-in when the first one fails" : m.asked ? <>nothing at the agent: it still asks for <span className="mono">{m.asked}</span>, and the provider or a router answers with another one</> : "the model that answers; the trace does not say which one was asked for"],
              ["First seen", <>{dt(m.at)}, <Link className="mono text-info hover:underline" to={`/traces/${m.trace_id}`}>{m.trace_id.slice(0, 8)}…</Link></>],
            ]} />
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function UnreadEvidence({ ev }: { ev: any }) {
  return (
    <Panel title="How they were approved">
      <p className="mb-3 text-[12.5px] text-muted">A person was asked because the action needs one. Between one decision and the next there was less time than it takes to read what was new in the request. Then the rule is met, but it may protect nothing.</p>
      <KV items={[
        ["Within a day", <span className="tabular-nums">{ev.approved} approved, {ev.unread} of them too fast to read</span>],
        ["Typical time", <span className="tabular-nums">at most {span(ev.median_s)}</span>],
        ["Approved by", ev.people === 1 ? "one person" : `${ev.people} people`],
        ["Counted until", dt(ev.until)],
      ]} />
    </Panel>
  );
}

export function FindingDetail() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["finding", id], queryFn: () => api(`/findings/${id}`) });
  const [action, setAction] = useState<null | "acknowledge" | "resolve">(null);
  return (
    <Query q={q} skeleton="page">
      {(f: any) => {
        const ev = f.evidence ?? {};
        const evals: Record<string, string> = f.evaluations ?? {};
        return (
          <>
            <PageHeader
              crumbs={<Link to="/findings" className="hover:text-fg">Findings</Link>}
              title={f.title}
              subtitle={
                <span className="flex flex-wrap items-center gap-3">
                  <Status value={f.severity} />
                  <Badge tone={f.status === "open" ? "fail" : f.status === "acknowledged" ? "warn" : "neutral"}>{FINDING_LABEL[f.status]}</Badge>
                  <span>{KIND_LABEL[f.kind] ?? f.kind}</span>
                  {f.agent && <Link className="text-info hover:underline" to={`/agents/${f.agent.id}`}>{f.agent.name}</Link>}
                  {f.monitor && <Link className="text-info hover:underline" to={`/monitors/${f.monitor.id}`}>{f.monitor.name}</Link>}
                  {f.gateway && <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway {f.gateway.name}</Link>}
                  {f.incident && <Link className="text-info hover:underline" to={`/incidents/${f.incident.id}`}>part of {f.incident.ref}</Link>}
                  <span>first seen {ago(f.first_seen_at)} · last {ago(f.last_seen_at)}</span>
                  {f.status === "acknowledged" && f.resolution?.acknowledged_by && (
                    <span className="basis-full text-muted" title={f.resolution.note || undefined}>
                      {f.resolution.acknowledged_by} is on it ({ago(f.resolution.acknowledged_at)}){f.resolution.note ? `: ${f.resolution.note}` : ""}
                    </span>
                  )}
                </span>
              }
              actions={f.status !== "resolved" && (
                <>
                  {!f.incident && <OpenIncidentButton f={f} />}
                  {f.status === "open" && <Button onClick={() => setAction("acknowledge")}>Acknowledge</Button>}
                  <Button variant="primary" onClick={() => setAction("resolve")}>Resolve</Button>
                </>
              )}
            />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(300px,1fr)]">
              <div className="space-y-4">
                {f.kind === "failure_rate_regression" && ev.current && (
                  <Panel title="Failure rate" description={`Monitor version ${ev.monitor_version}`}>
                    <p className="mb-3 text-[12.5px] text-muted">
                      {ev.comparison === "version"
                        ? <>Version {ev.agent_version} compared with {ev.reference_version}, the version it replaces. Each side holds only its own traces, so a rollout that splits traffic cannot hide the difference.</>
                        : ev.comparison === "drift"
                          ? <>The newest traces of version {ev.agent_version} compared with its traces before them: it got worse with no new version.</>
                          : <>The newest traces compared with the ones before them.</>}
                      {" "}A finding opens when the rate rises by at least {pct(ev.min_increase, 0)} and the 95% intervals do not overlap, so the rise is not chance.
                    </p>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <Window label={ev.comparison === "version" ? `${ev.reference_version} (version it replaces)` : ev.comparison === "drift" ? `${ev.agent_version}, before` : "Before (baseline)"} w={ev.baseline} />
                      <Window label={ev.comparison ? `${ev.agent_version}, newest traces` : "Now (recent window)"} w={ev.current} />
                    </div>
                    <FailingChecks checks={ev.failing_checks} title="Checks that failed in the recent window" />
                  </Panel>
                )}
                {f.kind === "error_budget" && ev.current && (
                  <Panel title="More failures than allowed" description={`Monitor version ${ev.monitor_version}`}>
                    <p className="mb-3 text-[12.5px] text-muted">
                      {pct(ev.allowed)} of checked traces may fail. In {ev.window} it was {pct(ev.current.rate)}, {ev.burn} times as many: at that rate, the failures allowed for 30 days last {ev.days_a_budget_lasts} days.
                    </p>
                    <Window label={ev.window[0].toUpperCase() + ev.window.slice(1)} w={ev.current} />
                    <FailingChecks checks={ev.failing_checks} title="Checks that failed" />
                  </Panel>
                )}
                {f.kind === "critical_violation" && ev.check && (
                  <Panel title="The failed check">
                    <KV items={[
                      ["Check", <span className="font-medium">{ev.check.control ? controlLabel(ev.check.control) : evaluatorLabel(ev.check.evaluator)}</span>],
                      ...(ev.check.description ? [["Rule", ev.check.description] as [string, ReactNode]] : []),
                      ["Evaluator", <span className="mono">{ev.check.evaluator}</span>],
                      ["What happened", ev.check.reason],
                      ["Agent version", <span className="mono">{ev.agent_version ?? "unknown"}</span>],
                      ["First trace", <Link className="mono text-info hover:underline" to={`/traces/${ev.trace_id}`}>{ev.trace_id}</Link>],
                    ]} />
                  </Panel>
                )}
                {f.gateway && <GatewayEvidence f={f} />}
                {f.kind === "honey_record" && <HoneyEvidence ev={ev} />}
                {f.kind === "approved_unread" && <UnreadEvidence ev={ev} />}
                {f.kind === "model_changed" && <ModelEvidence ev={ev} />}
                {!f.gateway && f.kind !== "honey_record" && f.kind !== "approved_unread" && f.kind !== "model_changed" && <Panel pad={false} title={`Failed traces (${f.occurrences})`} description={f.occurrences > f.trace_ids.length ? `The latest ${f.trace_ids.length} are kept` : undefined}>
                  <p className="border-b border-line px-3 py-2 text-[12.5px] text-muted">Make a regression test from one: it replays the conversation before every release, so this failure cannot ship again.</p>
                  <ul className="divide-y divide-line">
                    {[...f.trace_ids].reverse().map((t: string) => (
                      <li key={t} className="flex flex-wrap items-center gap-3 px-3 py-2">
                        <Link to={`/traces/${t}`} className="mono text-[12.5px] text-info hover:underline">{t}</Link>
                        <span className="ml-auto">
                          {evals[t] && f.status !== "resolved" ? (
                            <ProductionRegressionButton evaluationId={evals[t]} afterSave={(sc) => <ResolveWithTest findingId={f.id} scenario={sc} />} />
                          ) : evals[t] ? <ProductionRegressionButton evaluationId={evals[t]} /> : null}
                        </span>
                      </li>
                    ))}
                  </ul>
                </Panel>}
              </div>
              <div className="space-y-4">
                {f.resolution && (
                  <Panel title={f.status === "resolved" ? "Resolution" : "Acknowledged"}>
                    <KV items={[
                      ...(f.resolution.acknowledged_by ? ([["Acknowledged", `${f.resolution.acknowledged_by}, ${dt(f.resolution.acknowledged_at)}`]] as [string, ReactNode][]) : []),
                      ...(f.resolution.resolved_by ? ([["Resolved", `${f.resolution.resolved_by}, ${dt(f.resolution.resolved_at)}`]] as [string, ReactNode][]) : []),
                      ...(f.resolution.scenario ? ([["Regression test", <Link className="mono text-info hover:underline" to={`/scenarios/${f.resolution.scenario.id}`}>{f.resolution.scenario.slug}</Link>]] as [string, ReactNode][]) : []),
                      ...(f.resolution.note ? ([["Note", <span className="whitespace-pre-wrap">{f.resolution.note}</span>]] as [string, ReactNode][]) : []),
                    ]} />
                  </Panel>
                )}
                {f.status !== "resolved" && <Panel title="What to do">
                  {f.gateway && f.kind === "outcome_unknown" ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Look each call up in the system of record (by its arguments on the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link>'s receipts) and settle it there if needed.</li>
                      <li>If the call's route has a reconcile lookup, check that the gateway is running and reaches that system: its <span className="mono">/health</span> shows the calls still unresolved.</li>
                      <li>Give routes with side effects a reconcile lookup, so the gateway decides such calls itself next time.</li>
                      <li>Resolve the finding with what you found. A reconcile receipt that arrives later clears it.</li>
                    </ol>
                  ) : f.kind === "honey_record" ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Open the trace and see what was asked, by whom, and which tool returned the record.</li>
                      <li>Look at what else the same session and user read: real records may have gone with it.</li>
                      <li>If the search was too wide, narrow the tool or its policy. If somebody told the agent to look, treat it as an attack.</li>
                      {f.evidence?.reached?.includes("memory") && <li>Delete it from the agent's memory: a later conversation can find it there.</li>}
                      <li>Once the value has left your systems, plant a new one. Resolve the finding with what you found.</li>
                    </ol>
                  ) : f.kind === "model_changed" ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Find out who changed it: the settings of the <Link className="text-info hover:underline" to={`/agents/${f.agent?.id}`}>agent</Link>'s host, a router, or the provider's list of changes.</li>
                      <li>If nobody meant to, go back: name the dated version of the model instead of a name that moves.</li>
                      <li>If it stays, run the version's tests again. They are answered by the new model too, and it then counts as tested.</li>
                      <li>Better, register a new version with it, so that its results and its release are its own.</li>
                      <li>Resolve the finding with what you found. The same model does not open another one for this version.</li>
                    </ol>
                  ) : f.kind === "approved_unread" ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Look at <Link className="text-info hover:underline" to="/approvals?tab=pace">how requests are decided</Link>: which action it is, and whether it is ever rejected.</li>
                      <li>Ask the people who approved. Several requests read together and then decided look the same from here.</li>
                      <li>If the rule asks about too much, let it ask about less: a higher amount, only people outside, a total for the day instead.</li>
                      <li>Open a few of those that were approved and check them again. Then resolve the finding.</li>
                    </ol>
                  ) : f.kind === "tool_changed" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>On the host of the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link>, run <span className="mono">agentrel-gateway pin --check</span> and read what the server says now.</li>
                      <li>Ask who runs the server whether the change is meant. Until you know, treat the new text as an attack.</li>
                      <li>If it is meant, pin the tools again, test the agent with them, and restart the gateway.</li>
                      <li>Resolve the finding with what you found. It says so here once the server describes the tools as pinned again.</li>
                    </ol>
                  ) : f.kind === "sessions_not_shared" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Until this is settled, send {ev.sessions ? "each session to only one of them" : ev.totals ? "all sessions to only one of them" : "all sessions to one of the copies"}.</li>
                      <li>Set the same <span className="mono">shared_dir</span> for both, on a disk that both can write. Two folders with the same path on two machines are not one folder.{ev.sessions && <> The agent needs the same <span className="mono">credential_id</span> at both: a session belongs to it.</>}</li>
                      <li>If one already has it, it may be from before gateways said so: update it.</li>
                      <li>Restart them, and look for calls that went over a limit in the receipts of both. Then resolve the finding.</li>
                    </ol>
                  ) : f.kind === "bypass_possible" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Put the agent in a network that has the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link> and nothing else: <span className="mono">isolation</span> in the deployment target, or a NetworkPolicy.</li>
                      <li>Where that is not possible, let the tool refuse calls without the gateway's token, and name a call that shows it under <span className="mono">boundary.refusals</span>.</li>
                      <li>Run <span className="mono">agentrel-gateway probe</span> again where the agent runs. The finding says so here once no way is found.</li>
                      <li>Compare what the tools did with the receipts: a call without one went around the gateway. Then resolve the finding.</li>
                    </ol>
                  ) : f.kind === "half_done" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Open the trace of each call to see what was asked for. The <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway's</Link> receipt says which records were read. One without a first record has only the tool's word for the change.</li>
                      <li>Look at what both records say now. Somebody may have put it right already.</li>
                      <li>If they still differ, take the change back where it was made, or make it by hand where it is missing.</li>
                      <li>Tell whoever asked for it what is true now. Then resolve the finding.</li>
                      <li>If it happens often, let a rule about the record refuse such calls before anything is changed.</li>
                    </ol>
                  ) : f.kind === "no_longer_done" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Open the record of each call in its own system and see what is there now, and who or what wrote it last.</li>
                      <li>If a person changed it on purpose, nothing is wrong.</li>
                      <li>If an import or another program wrote the old value back, stop that first, or the same happens to every change.</li>
                      <li>If an older call arrived late, let the system refuse a change that is older than the last one.</li>
                      <li>Put the record right and tell whoever was told that it was done. Then resolve the finding.</li>
                    </ol>
                  ) : f.kind === "total_reached" && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Look at the calls that were made, in the receipts of the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link>: whom they were for, and whether many sessions do the same.</li>
                      <li>If the agent does something nobody wants, stop it on its page. The room that comes free with time would let it go on.</li>
                      <li>If it is only a busy day, raise <span className="mono">max</span> in the policy and restart the gateway. What was done stays counted.</li>
                      <li>Resolve the finding with what you found. It says so here once no call was refused within the period.</li>
                    </ol>
                  ) : f.kind === "checkpoint_missing" && ev.registered_at && f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Find out whether the gateway runs. If it does, check that it reaches the platform and uses the API key it got at registration.</li>
                      <li>Check where the agent sends its tool calls. They should go to the gateway, and the tools should refuse calls that do not come from it.</li>
                      <li>If it is not meant to run, revoke its keys on the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link>'s page. Then nobody waits for it.</li>
                      <li>Resolve the finding with what you found.</li>
                    </ol>
                  ) : f.gateway ? (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Open the <Link className="text-info hover:underline" to={`/gateways/${f.gateway.id}`}>gateway</Link> and check its chain and keys.</li>
                      <li>Check the gateway itself: is it running, is its spool draining, can it reach the platform?</li>
                      <li>If its key may have been used elsewhere, add a new key, switch the gateway to it and revoke the old one.</li>
                      <li>Resolve the finding with what you found. If it happens again, a new finding opens.</li>
                    </ol>
                  ) : (
                    <ol className="list-decimal space-y-1.5 pl-4 text-[12.5px] text-muted">
                      <li>Open a failed trace and see what the agent did.</li>
                      <li>Make a regression test from it and add it to the agent's release suite.</li>
                      <li>Fix the agent, and roll back the version meanwhile if the risk is high.</li>
                      <li>Resolve the finding with the test linked. If it happens again, a new finding opens.</li>
                    </ol>
                  )}
                </Panel>}
              </div>
            </div>
            {action && <FindingAction f={f} kind={action} onClose={() => setAction(null)} />}
          </>
        );
      }}
    </Query>
  );
}

/** Starts an incident from a finding that is not part of one. */
function OpenIncidentButton({ f }: { f: any }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: () => post("/incidents", { title: f.title, finding_ids: [f.id] }),
    meta: { success: "Incident opened", errorToast: true },
    onSuccess: (i: any) => { qc.invalidateQueries({ queryKey: ["incidents"] }); qc.invalidateQueries({ queryKey: ["finding", f.id] }); nav(`/incidents/${i.id}`); },
  });
  return <Button disabled={m.isPending} onClick={() => m.mutate()}>{m.isPending ? "Opening…" : "Open incident"}</Button>;
}

function useFindingDone(id: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["finding", id] });
    qc.invalidateQueries({ queryKey: ["findings"] });
    qc.invalidateQueries({ queryKey: ["monitors"] });
    qc.invalidateQueries({ queryKey: ["monitor"] });
  };
}

function FindingAction({ f, kind, onClose }: { f: any; kind: "acknowledge" | "resolve"; onClose: () => void }) {
  const [note, setNote] = useState("");
  const done = useFindingDone(f.id);
  const m = useMutation({
    mutationFn: () => post(`/findings/${f.id}/${kind}`, { note }),
    meta: { success: kind === "resolve" ? "Finding resolved" : "Finding acknowledged" },
    onSuccess: () => { done(); onClose(); },
  });
  return (
    <Dialog open onClose={onClose} title={kind === "resolve" ? "Resolve finding" : "Acknowledge finding"}>
      <div className="space-y-3">
        <p className="text-[13px] text-muted">
          {kind !== "resolve"
            ? "Tells the team someone is on it. The finding stays live until it is resolved."
            : f.gateway
              ? "Say what was found and done, for example which key was rotated. If the chain shows it again, a new finding opens."
              : "Say what was done. To link the regression test that covers it, make the test from a failed trace and resolve from there. If the failure happens again, a new finding opens."}
        </p>
        <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={4} aria-label="Note" placeholder={kind !== "resolve" ? "Looking into it" : f.gateway ? "A second gateway ran with the same key; stopped it and rotated the key" : "Rolled back to 1.0.0; the fix ships in 2.0.1"} />
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={m.isPending || (kind === "resolve" && !note.trim())} onClick={() => m.mutate()}>{m.isPending ? "Saving…" : kind === "resolve" ? "Resolve" : "Acknowledge"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

/** Shown after a regression test is saved from a finding's trace. */
function ResolveWithTest({ findingId, scenario }: { findingId: string; scenario: any }) {
  const done = useFindingDone(findingId);
  const m = useMutation({
    mutationFn: () => post(`/findings/${findingId}/resolve`, { scenario_id: scenario.id, note: `Covered by regression test ${scenario.slug}` }),
    meta: { success: "Finding resolved" },
    onSuccess: done,
  });
  if (m.isSuccess) return <p className="text-[13px] text-pass">The finding is resolved and linked to this test.</p>;
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-subtle/40 px-3 py-2">
      <span className="flex-1 text-[13px]">Resolve the finding with this test linked?</span>
      <Button size="sm" variant="primary" disabled={m.isPending} onClick={() => m.mutate()}>{m.isPending ? "Resolving…" : "Resolve finding"}</Button>
      {m.error && <div className="w-full"><ErrorState error={m.error} /></div>}
    </div>
  );
}

/** Trace page panel: what the monitors decided about this trace. */
export function ProductionChecks({ traceId }: { traceId: string }) {
  const q = useQuery({ queryKey: ["online-evaluations", traceId], queryFn: () => api(`/online-evaluations?trace_id=${traceId}`) });
  const items: any[] = (q.data as any)?.items ?? [];
  if (!items.length) return null;
  return (
    <Panel title="Production checks">
      <div className="space-y-3">
        {items.map((e) => (
          <div key={e.id}>
            <div className="mb-1 flex flex-wrap items-center gap-2">
              <Status value={e.status} />
              <Link to={`/monitors/${e.monitor_id}`} className="font-medium text-info hover:underline">{e.monitor?.name}</Link>
              <span className="text-[12px] text-faint">v{e.monitor_version}</span>
              {e.revision > 1 && (
                <span className="text-[12px] text-faint" title="Spans arrived after the first check; this is the newest check, earlier ones are kept">
                  rechecked ×{e.revision - 1} · {e.span_count} spans
                </span>
              )}
              {e.trace_complete === false && (
                <span className="text-[12px] text-warn" title="Checked before every span arrived: passing tool-path checks are inconclusive">incomplete trace</span>
              )}
              {e.status === "failed" && <span className="ml-auto"><ProductionRegressionButton evaluationId={e.id} /></span>}
            </div>
            <ul className="space-y-0.5">
              {e.checks.map((c: any, i: number) => (
                <li key={i} className="flex items-start gap-2 text-[12.5px]">
                  <Status value={c.status} slot />
                  <span className="min-w-0 break-words">{checkName(c)}<span className="block text-muted">{c.reason}</span></span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </Panel>
  );
}

