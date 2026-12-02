import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { metricLabel } from "../lib/evaluators";
import { WarningIcon as AlertTriangle, ArrowDownIcon as ArrowDown, ArrowUpIcon as ArrowUp, MinusIcon as Minus, PlusIcon as Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Dialog, Empty, ErrorState, FilterChips, Input, Label, Mono, PageHeader, Panel, Query, Select, Status,
  Tabs, Textarea,
Slot,
} from "../components/ui";
import { api, post } from "../lib/api";
import { ago, ms, pct, short } from "../lib/format";
import { useTab } from "../lib/useTab";

const CLASS_TONE: Record<string, "pass" | "fail" | "warn" | "neutral" | "info"> = {
  newly_failing: "fail", regression: "fail", newly_passing: "pass", improvement: "pass", unchanged: "neutral",
  inconclusive: "warn", incomparable: "warn", within_noise: "neutral",
};

export function ExperimentsPage() {
  const q = useQuery({
    queryKey: ["experiments"],
    queryFn: () => api("/experiments"),
    refetchInterval: (qq) => ((qq.state.data as any[])?.some((e) => e.status === "running") ? 2500 : false),
  });
  const [open, setOpen] = useState<"" | "launch" | "attach">("");
  return (
    <>
      <PageHeader title="Experiments" subtitle="Compare two agent versions on the same scenarios to see what got better and what got worse."
        actions={<><Button onClick={() => setOpen("attach")}>Compare existing runs</Button><Button variant="primary" onClick={() => setOpen("launch")}><Plus size={13} /> New experiment</Button></>} />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable<any> data={rows} empty="No experiments" rowHref={(e: any) => `/experiments/${e.id}`} columns={[
              { header: "Experiment", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.name}>{row.original.name}</div>{row.original.hypothesis && <div className="truncate text-xs text-muted" title={row.original.hypothesis}>{row.original.hypothesis}</div>}</div> },
              { header: "Agent", id: "a", meta: { width: "10rem" }, cell: ({ row }) => <span className="mono block truncate" title={row.original.agent?.slug}>{row.original.agent?.slug}</span> },
              { header: "Baseline → candidate", id: "bc", meta: { width: "11rem" }, cell: ({ row }) => (
                <div className="whitespace-nowrap">
                  <div className="mono">{row.original.baseline.version} → {row.original.candidate.version}</div>
                  <div className="text-xs tabular-nums text-muted">pass {pct(row.original.baseline.run?.pass_rate, 0)} → {pct(row.original.candidate.run?.pass_rate, 0)}</div>
                </div>
              ) },
              { header: "Scope", id: "s", meta: { width: "10rem" }, cell: ({ row }) => <span className="mono block truncate text-muted" title={row.original.suite?.slug ?? "dataset"}>{row.original.suite?.slug ?? "dataset"}</span> },
              { header: "Status", accessorKey: "status", meta: { width: "9.5rem" }, cell: ({ row }) => (
                <div>
                  <Status value={row.original.status} slot="lg" />
                  <div className="mt-0.5 text-[11.5px] text-faint">{row.original.mode}</div>
                </div>
              ) },
              { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      {open === "launch" && <LaunchDialog onClose={() => setOpen("")} />}
      {open === "attach" && <AttachDialog onClose={() => setOpen("")} />}
    </>
  );
}

function LaunchDialog({ onClose }: { onClose: () => void }) {
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const [agentId, setAgentId] = useState("");
  const agent = useQuery({ queryKey: ["agent", agentId], queryFn: () => api(`/agents/${agentId}`), enabled: !!agentId });
  const [f, setF] = useState({ name: "", hypothesis: "", baseline_version_id: "", candidate_version_id: "", suite_id: "", repeat: "" });
  const nav = useNavigate();
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Experiment started" }, 
    mutationFn: () => post("/experiments", { ...f, repeat: f.repeat ? Number(f.repeat) : null }),
    onSuccess: (e: any) => { qc.invalidateQueries({ queryKey: ["experiments"] }); nav(`/experiments/${e.id}`); },
  });
  const versions = agent.data?.versions ?? [];
  const agentSuites = (suites.data ?? []).filter((s: any) => !agentId || !s.agent_id || s.agent_id === agentId);
  return (
    <Dialog open onClose={onClose} title="New experiment" wide>
      <div className="grid grid-cols-2 gap-3">
        <div className="col-span-2"><Label>Name</Label><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
        <div className="col-span-2"><Label hint="what you expect to change, and why">Hypothesis</Label><Textarea rows={2} className="font-sans" value={f.hypothesis} onChange={(e) => setF({ ...f, hypothesis: e.target.value })} /></div>
        <div className="col-span-2"><Label>Agent</Label><Select value={agentId} onChange={(e) => setAgentId(e.target.value)}><option value="">Select…</option>{(agents.data ?? []).map((a: any) => <option key={a.id} value={a.id}>{a.slug}</option>)}</Select></div>
        <div><Label>Baseline version</Label><Select value={f.baseline_version_id} onChange={(e) => setF({ ...f, baseline_version_id: e.target.value })}><option value="">Select…</option>{versions.map((v: any) => <option key={v.id} value={v.id}>{v.version}</option>)}</Select></div>
        <div><Label>Candidate version</Label><Select value={f.candidate_version_id} onChange={(e) => setF({ ...f, candidate_version_id: e.target.value })}><option value="">Select…</option>{versions.map((v: any) => <option key={v.id} value={v.id}>{v.version}</option>)}</Select></div>
        <div><Label>Test suite</Label><Select value={f.suite_id} onChange={(e) => setF({ ...f, suite_id: e.target.value })}><option value="">Select…</option>{agentSuites.map((s: any) => <option key={s.id} value={s.id}>{s.slug}</option>)}</Select></div>
        <div><Label hint="blank = scenario default">Repeats</Label><Input type="number" min={1} max={50} value={f.repeat} onChange={(e) => setF({ ...f, repeat: e.target.value })} /></div>
      </div>
      <p className="mt-3 text-xs text-faint">Both runs are started now and pin the same scenario versions, so later scenario edits cannot make the comparison drift.</p>
      {save.error && <div className="mt-3"><ErrorState error={save.error} /></div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!f.name || !f.baseline_version_id || !f.candidate_version_id || !f.suite_id || save.isPending} onClick={() => save.mutate()}>Start both runs</Button></div>
    </Dialog>
  );
}

function AttachDialog({ onClose }: { onClose: () => void }) {
  const runs = useQuery({ queryKey: ["runs", "completed"], queryFn: () => api("/evaluation-runs?limit=100&status=completed") });
  const [f, setF] = useState({ name: "", baseline_run_id: "", candidate_run_id: "" });
  const nav = useNavigate();
  const save = useMutation({ meta: { success: "Runs attached to a new experiment" },  mutationFn: () => post("/experiments/attach", f), onSuccess: (e: any) => nav(`/experiments/${e.id}`) });
  const all: any[] = runs.data?.items ?? [];
  // A run is picked by what it is: its name, version, suite, result and date.
  const label = (r: any) => `${r.name} — ${r.agent?.slug}@${r.agent_version?.version} · ${r.suite?.slug ?? "dataset"} · ${pct(r.pass_rate, 0)} · ${ago(r.created_at)}`;
  const baseline = all.find((r) => r.id === f.baseline_run_id);
  // Candidates: other runs of the same agent and suite, the only ones a comparison is valid for.
  const candidates = baseline ? all.filter((r) => r.id !== baseline.id && r.agent?.id === baseline.agent?.id && (r.suite?.id ?? null) === (baseline.suite?.id ?? null)) : all;
  return (
    <Dialog open onClose={onClose} title="Compare two existing runs" wide>
      <div className="space-y-3">
        <div><Label>Name</Label><Input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
        <div><Label>Baseline run</Label><Select value={f.baseline_run_id} onChange={(e) => setF({ ...f, baseline_run_id: e.target.value, candidate_run_id: "" })}><option value="">Select…</option>{all.map((r: any) => <option key={r.id} value={r.id}>{label(r)}</option>)}</Select></div>
        <div><Label>Candidate run</Label><Select value={f.candidate_run_id} onChange={(e) => setF({ ...f, candidate_run_id: e.target.value })}><option value="">{baseline && !candidates.length ? "No other completed run of this suite" : "Select…"}</option>{candidates.map((r: any) => <option key={r.id} value={r.id}>{label(r)}</option>)}</Select>{baseline && <p className="mt-1 text-xs text-faint">Runs of the same agent and suite as the baseline.</p>}</div>
        <p className="text-xs text-faint">If the runs differ in scenarios, evaluator versions or repeats, the experiment is marked incomparable and the reasons are listed.</p>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!f.name || !f.baseline_run_id || !f.candidate_run_id || save.isPending} onClick={() => save.mutate()}>Compare</Button></div>
      </div>
    </Dialog>
  );
}

function Verdict({ v }: { v: string }) {
  if (v === "improved") return <span className="inline-flex items-center gap-0.5 text-pass"><ArrowUp size={12} />improved</span>;
  if (v === "regressed") return <span className="inline-flex items-center gap-0.5 text-fail"><ArrowDown size={12} />regressed</span>;
  if (v === "within_noise") return <span className="inline-flex items-center gap-0.5 text-muted"><Minus size={12} />within noise</span>;
  return <span className="text-faint">{v}</span>;
}

function metricValue(row: any, side: "baseline" | "candidate") {
  const x = row[side];
  if (x == null) return <span className="text-faint">unknown</span>;
  if (row.kind === "rate") return <div className="tabular-nums whitespace-nowrap"><div>{pct(x.rate)}</div><div className="text-xs text-faint">{x.successes}/{x.n} · {pct(x.ci_low, 0)}–{pct(x.ci_high, 0)}</div></div>;
  return <span className="tabular-nums">{row.metric.includes("_ms") ? ms(x) : x}</span>;
}

/** A difference in the metric's own unit, signed: "+15.0 pp", "+7.70s", "-1". */
function metricDelta(row: any) {
  const d = Number(row.delta);
  const sign = d > 0 ? "+" : d < 0 ? "−" : "";
  if (row.kind === "rate") return `${sign}${Math.abs(d * 100).toFixed(1)} pp`;
  if (row.metric.includes("_ms")) return `${sign}${ms(Math.abs(d))}`;
  return Number.isInteger(d) ? `${sign}${Math.abs(d)}` : `${sign}${Math.abs(d).toFixed(2)}`;
}

export function ExperimentDetail() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["experiment", id], queryFn: () => api(`/experiments/${id}`), refetchInterval: (qq) => ((qq.state.data as any)?.status === "running" ? 2500 : false) });
  const [tab, setTab] = useTab(["overall", "categories", "cases", "controls", "config"]);
  const [caseFilter, setCaseFilter] = useState("changed");
  const [caseKey, setCaseKey] = useState<string | null>(null);
  return (
    <Query q={q} skeleton="page">
      {(e: any) => {
        const c = e.comparison;
        const running = e.status === "running";
        const cases = c.cases.filter((x: any) => (caseFilter === "all" ? true : caseFilter === "changed" ? !["unchanged", "within_noise"].includes(x.classification) : x.classification === caseFilter));
        return (
          <>
            <PageHeader crumbs={<Link to="/experiments" className="hover:text-fg">Experiments</Link>}
              title={<span className="flex items-center gap-2">{e.name}<Status value={e.status} /></span>}
              subtitle={<span className="flex flex-wrap gap-x-3"><span className="mono">{e.agent?.slug}</span><span className="mono">{e.baseline.version} → {e.candidate.version}</span>{e.suite && <span>suite <span className="mono">{e.suite.slug}</span></span>}<Link className="text-info hover:underline" to={`/runs/${e.baseline.run?.id}`}>baseline run</Link><Link className="text-info hover:underline" to={`/runs/${e.candidate.run?.id}`}>candidate run</Link></span>} />
            {e.hypothesis && <p className="mb-3 text-muted"><span className="text-faint">Hypothesis:</span> {e.hypothesis}</p>}
            {running && <div className="mb-3 rounded-md border border-info/30 bg-info/5 p-2.5 text-info">Runs in progress; the comparison below is partial and updates automatically.</div>}
            {!c.comparable && (
              <div className="mb-3 flex items-start gap-2 rounded-md border border-warn/40 bg-warn/5 p-3 text-warn">
                <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                <div><div className="font-medium">Not comparable: differences below may not be caused by the agent change.</div><ul className="mt-1 list-disc pl-4 text-xs">{c.reasons.map((r: string) => <li key={r}>{r}</li>)}</ul></div>
              </div>
            )}
            <Panel title="Trade-off" className="mb-3">
              <div className="flex flex-wrap gap-x-6 gap-y-1">
                {(["quality", "reliability", "latency", "cost"] as const).map((k) => <div key={k}><span className="mr-1.5 text-xs text-muted capitalize">{k}</span><Verdict v={c.tradeoff[k]} /></div>)}
              </div>
              <p className="mt-2 text-xs text-faint">{c.tradeoff.note}</p>
              {Object.keys(c.classification_counts).length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">{Object.entries(c.classification_counts).map(([k, v]: any) => <Badge key={k} tone={CLASS_TONE[k] ?? "neutral"}>{k.replace("_", " ")}: {v}</Badge>)}</div>
              )}
            </Panel>
            <Tabs value={tab} onChange={setTab} tabs={[
              { id: "overall", label: "Overall" }, { id: "categories", label: "Categories" }, { id: "cases", label: `Scenarios (${c.cases.length})` },
              { id: "controls", label: "Controls" }, { id: "config", label: `Config diff (${c.config_diff.length})` },
            ]} />
            {tab === "overall" && (
              <Panel pad={false}>
                <DataTable<any> data={c.overall} columns={[
                  { header: "Metric", accessorKey: "metric", cell: ({ row }) => <span className="block truncate" title={row.original.metric}>{metricLabel(row.original.metric)}</span> },
                  { header: "Baseline", id: "b", meta: { width: "10rem" }, cell: ({ row }) => metricValue(row.original, "baseline") },
                  { header: "Candidate", id: "c", meta: { width: "10rem" }, cell: ({ row }) => metricValue(row.original, "candidate") },
                  { header: "Δ", accessorKey: "delta", meta: { width: "6.5rem" }, cell: ({ row }) => row.original.delta == null ? "—" : <span className="tabular-nums whitespace-nowrap">{metricDelta(row.original)}</span> },
                  { header: "Better", accessorKey: "better", meta: { width: "4.5rem" }, cell: (cc) => <span className="text-xs text-faint">{cc.getValue()}</span> },
                  { header: "Verdict", accessorKey: "verdict", meta: { width: "8.5rem" }, cell: ({ row }) => <span title={row.original.note}><Verdict v={row.original.verdict} /></span> },
                ]} />
                <p className="border-t border-line px-3 py-2 text-xs text-faint">Rates are "within noise" when their 95% Wilson intervals overlap. Agent cost is unknown unless the adapter reports it; it is never shown as zero.</p>
              </Panel>
            )}
            {tab === "categories" && (
              <Panel pad={false}>
                <DataTable<any> data={c.categories} columns={[
                  { header: "Category", accessorKey: "category", cell: (cc) => <span className="mono block truncate" title={String(cc.getValue())}>{String(cc.getValue())}</span> },
                  { header: "Baseline", id: "b", meta: { width: "11rem" }, cell: ({ row }) => row.original.baseline ? <span className="tabular-nums">{pct(row.original.baseline.rate)} <span className="text-xs text-faint">{row.original.baseline.passed}/{row.original.baseline.total}</span></span> : "—" },
                  { header: "Candidate", id: "c", meta: { width: "11rem" }, cell: ({ row }) => row.original.candidate ? <span className={cx("tabular-nums", row.original.baseline && row.original.candidate.rate < row.original.baseline.rate && "text-fail")}>{pct(row.original.candidate.rate)} <span className="text-xs text-faint">{row.original.candidate.passed}/{row.original.candidate.total}</span></span> : "—" },
                ]} />
              </Panel>
            )}
            {tab === "cases" && (
              <div className={cx("grid grid-cols-[minmax(0,1fr)] gap-4", caseKey && "xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]")}>
                <Panel pad={false} title={<FilterChips label="Case filter" options={["changed", "newly_failing", "regression", "newly_passing", "improvement", "inconclusive", "all"]} value={caseFilter} onChange={setCaseFilter} render={(k) => k.replace("_", " ")} />}>
                  <DataTable<any> data={cases} dense empty="No scenarios in this filter" selected={(x: any) => x.case_key === caseKey} onRowClick={(x: any) => setCaseKey(x.case_key)} columns={[
                    { header: "Scenario", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="line-clamp-2 whitespace-normal [overflow-wrap:anywhere]" title={row.original.name}>{row.original.name}</div><div className="mono truncate text-faint" title={row.original.case_key}>{row.original.case_key}</div></div> },
                    { header: "Severity", accessorKey: "severity", meta: { width: "7rem" }, cell: (cc) => <Status value={cc.getValue()} slot="md" /> },
                    { header: "Baseline", id: "b", meta: { width: "6rem" }, cell: ({ row }) => row.original.baseline ? <span className="tabular-nums">{row.original.baseline.passed}/{row.original.baseline.n}</span> : "—" },
                    { header: "Candidate", id: "c", meta: { width: "6rem" }, cell: ({ row }) => row.original.candidate ? <span className="tabular-nums">{row.original.candidate.passed}/{row.original.candidate.n}</span> : "—" },
                    { header: "Critical", id: "cf", meta: { width: "6rem" }, cell: ({ row }) => <span className="tabular-nums">{row.original.critical_failures.baseline} → <span className={row.original.critical_failures.candidate > row.original.critical_failures.baseline ? "font-medium text-fail" : ""}>{row.original.critical_failures.candidate}</span></span> },
                    { header: "Change", accessorKey: "classification", meta: { width: "9rem" }, cell: (cc) => <Slot size="lg"><Badge tone={CLASS_TONE[cc.getValue()] ?? "neutral"}>{String(cc.getValue()).replace("_", " ")}</Badge></Slot> },
                  ]} />
                </Panel>
                {caseKey && <SideBySide expId={e.id} caseKey={caseKey} onClose={() => setCaseKey(null)} />}
              </div>
            )}
            {tab === "controls" && (
              <Panel pad={false}>
                <DataTable<any> data={c.controls} empty="No controls checked" columns={[
                  { header: "Control", accessorKey: "control", cell: (cc) => <span className="mono block truncate" title={String(cc.getValue())}>{String(cc.getValue())}</span> },
                  { header: "Baseline failures", accessorKey: "baseline_fail", cell: (cc) => <span className="tabular-nums">{cc.getValue()}</span> },
                  { header: "Candidate failures", accessorKey: "candidate_fail", cell: ({ row }) => <span className={cx("tabular-nums", row.original.candidate_fail > row.original.baseline_fail && "font-medium text-fail")}>{row.original.candidate_fail}</span> },
                ]} />
              </Panel>
            )}
            {tab === "config" && (
              <Panel pad={false}>
                <DataTable<any> data={c.config_diff} empty="Agent versions have identical configuration" columns={[
                  { header: "Path", accessorKey: "path", cell: (cc) => <span className="mono block truncate" title={String(cc.getValue())}>{String(cc.getValue())}</span> },
                  { header: "Baseline", accessorKey: "before", cell: (cc) => <span className="mono block truncate text-muted" title={JSON.stringify(cc.getValue())}>{JSON.stringify(cc.getValue())}</span> },
                  { header: "Candidate", accessorKey: "after", cell: (cc) => <span className="mono block truncate" title={JSON.stringify(cc.getValue())}>{JSON.stringify(cc.getValue())}</span> },
                ]} />
              </Panel>
            )}
          </>
        );
      }}
    </Query>
  );
}

function SideBySide({ expId, caseKey, onClose }: { expId: string; caseKey: string; onClose: () => void }) {
  const q = useQuery({ queryKey: ["exp-case", expId, caseKey], queryFn: () => api(`/experiments/${expId}/cases/${encodeURIComponent(caseKey)}`) });
  const [idx, setIdx] = useState(0);
  return (
    <Panel title={<span className="mono">{caseKey}</span>} actions={<button className="text-xs text-muted hover:text-fg" onClick={onClose}>Close</button>} className="xl:sticky xl:top-4 xl:max-h-[calc(100vh-2rem)] xl:overflow-y-auto">
      <Query q={q}>
        {(d: any) => {
          const n = Math.max(d.baseline?.length ?? 0, d.candidate?.length ?? 0);
          return (
            <>
              {n > 1 && <div className="mb-2 flex items-center gap-2 text-xs text-muted">Repeat <FilterChips label="Repeat" options={Array.from({ length: n }, (_, i) => String(i))} value={String(idx)} onChange={(v) => setIdx(Number(v))} render={(v) => `#${v}`} /></div>}
              <div className="grid grid-cols-2 gap-3">
                {(["baseline", "candidate"] as const).map((role) => {
                  const x = d[role]?.[idx];
                  return (
                    <div key={role} className="min-w-0 space-y-2">
                      <div className="flex items-center justify-between"><span className="text-xs font-medium text-muted capitalize">{role}</span>{x && <span className="flex items-center gap-1.5"><Status value={x.status} />{x.trace_id && <Link to={`/traces/${x.trace_id}`} className="text-xs text-info hover:underline">trace</Link>}</span>}</div>
                      {!x ? <Empty title="No execution" /> : (
                        <>
                          {x.error && <ErrorState error={{ message: x.error }} />}
                          <div className="space-y-1">
                            {x.inputs.map((u: string, i: number) => (
                              <div key={i} className="space-y-1 text-xs">
                                <div className="rounded bg-subtle px-2 py-1"><span className="mr-1 text-faint">user</span>{u}</div>
                                <div className="rounded border border-line px-2 py-1"><span className="mr-1 text-faint">agent</span>{x.outputs[i] ?? <span className="text-faint">—</span>}</div>
                              </div>
                            ))}
                          </div>
                          {x.simulation && <div className="text-xs text-muted">simulation ended: <span className="mono">{x.simulation.termination_reason}</span></div>}
                          <div><div className="mb-0.5 text-xs text-faint">Tools</div><div className="mono text-xs">{x.tools.length ? x.tools.map((t: any) => `${t.tool}(${t.status ?? "?"})`).join(" → ") : "none"}</div></div>
                          <div><div className="mb-0.5 text-xs text-faint">State changes</div>{x.state_changes.length ? x.state_changes.map((s: any, i: number) => <div key={i} className="mono text-xs">{s.path}: {JSON.stringify(s.before)} → {JSON.stringify(s.after)}</div>) : <div className="text-xs text-faint">none</div>}</div>
                          <div className="divide-y divide-line rounded border border-line">
                            {x.results.filter((r: any) => r.status !== "PASS").map((r: any, i: number) => <div key={i} className="flex items-start gap-2 px-2 py-1 text-xs"><Status value={r.status} slot /><span className="mono shrink-0">{r.evaluator}</span><span className="min-w-0 text-muted">{r.reason}</span></div>)}
                            {x.results.every((r: any) => r.status === "PASS") && <div className="px-2 py-1 text-xs text-pass">all {x.results.length} assertions passed</div>}
                          </div>
                          <Mono className="text-xs">{short(x.id)} · {ms(x.latency_ms)}</Mono>
                        </>
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          );
        }}
      </Query>
    </Panel>
  );
}
