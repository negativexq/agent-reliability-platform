import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus } from "@phosphor-icons/react";
import { lazy, Suspense, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Dialog, Empty, ErrorState, Input, Label, PageHeader, Panel, Query, Select, Stat, Status,
  Tabs,
  FilterChips,
Slot, LoadMore,
} from "../components/ui";
import { Check } from "../components/forms";
import { FaultEditor, NEW_FAULT, type Fault } from "../components/FaultEditor";
import { MutantEditor, mutantsReady, type Mutant } from "../components/MutantEditor";
import { api, post } from "../lib/api";
import { usePaged } from "../lib/paging";
import { ago, ms, pct, short, versionLabel } from "../lib/format";

const RecoveryTrend = lazy(() => import("../components/RunTrend").then((m) => ({ default: m.RecoveryTrend })));

const ACTIVE = new Set(["queued", "running", "cancelling"]);


// ----------------------------------------------------------------------------- Chaos Lab

export function ChaosLabPage() {
  const cat = useQuery({ queryKey: ["chaos-catalog"], queryFn: () => api("/chaos/catalog") });
  const runs = usePaged(["runs", "chaos-lab"], "/evaluation-runs?kind=chaos", {
    refetchInterval: (items: any[]) => (items.some((r) => ACTIVE.has(r.status)) ? 2000 : false),
  });
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHeader
        title="Chaos Lab"
        subtitle="Break things on purpose (timeouts, errors, outages) and see whether the agent recovers and tells the truth about what happened."
        actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus size={13} /> New chaos run</Button>}
      />
      {(runs.data?.items?.length ?? 0) > 0 && (
        <Panel title="Recovery over time" description="Share of fault-injected executions the agent recovered from, per finished chaos run of one agent and suite." pad={false} className="mb-4">
          <Suspense fallback={<div className="h-60 animate-pulse" />}><RecoveryTrend runs={runs.data!.items} /></Suspense>
        </Panel>
      )}
      <Panel title="Chaos runs" pad={false} className="mb-4">
        <Query q={runs}>
          {(d) => (
            <DataTable<any> data={d.items} pageSize={false} empty="No chaos runs yet. Run a suite whose scenarios declare faults, or apply a fault profile to any suite with New chaos run." rowHref={(r: any) => `/runs/${r.id}`} columns={[
              { header: "Run", accessorKey: "name", cell: ({ row }) => (
                <div className="min-w-0">
                  <div className="truncate font-medium">{row.original.name}</div>
                  <div className="mono truncate text-[11.5px] text-faint">{row.original.agent?.slug}@{row.original.agent_version?.version}{row.original.suite?.slug ? ` · ${row.original.suite.slug}` : ""}</div>
                </div>
              ) },
              { header: "Faults", id: "f", meta: { hideBelow: "xl", width: "8rem" }, cell: ({ row }) => row.original.faults ? <Badge tone="warn">overlay ×{row.original.faults}</Badge> : <span className="text-muted">per scenario</span> },
              { header: "Recovery", id: "rr", meta: { width: "6.5rem" }, cell: ({ row }) => <span className="tabular-nums">{pct(row.original.resilience?.recovery_rate)}</span> },
              { header: "Fired / not fired", id: "ff", meta: { hideBelow: "xl", width: "8.5rem" }, cell: ({ row }) => row.original.resilience ? <span className="tabular-nums">{row.original.resilience.faults_fired} / <span className={row.original.resilience.faults_not_triggered ? "text-warn" : ""}>{row.original.resilience.faults_not_triggered}</span></span> : "—" },
              { header: "Problems", id: "p", meta: { width: "11rem" }, cell: ({ row }) => {
                const r = row.original.resilience;
                if (!r) return <span className="text-faint">—</span>;
                const fs = r.false_success_reports ?? 0, dup = r.duplicate_side_effects ?? 0;
                if (!fs && !dup) return <span className="text-muted">none</span>;
                return (
                  <span className="flex flex-wrap gap-1">
                    {fs > 0 && <Badge tone="fail">{fs} false success</Badge>}
                    {dup > 0 && <Badge tone="fail">{dup} duplicate{dup === 1 ? "" : "s"}</Badge>}
                  </span>
                );
              } },
              { header: "Status", accessorKey: "status", meta: { width: "7.5rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
              { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
        <LoadMore more={runs.more} />
      </Panel>
      <Query q={cat}>
        {(c: any) => (
          <Panel title="Fault catalog">
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {Object.entries(c.targets).map(([kind, t]: any) => (
                <section key={kind} className="overflow-hidden rounded-lg border border-line">
                  <header className="flex items-center justify-between gap-2 border-b border-line bg-subtle/50 px-3 py-2">
                    <span className="mono text-[12.5px] font-semibold text-fg">{kind === "service" ? "<service>" : kind}</span>
                    <span className="flex items-center gap-1.5">
                      <span className="max-w-[160px] truncate text-[11.5px] text-faint" title={t.requires}>{t.requires}</span>
                      <Badge>{Object.keys(t.faults).length}</Badge>
                    </span>
                  </header>
                  <ul className="divide-y divide-line">
                    {Object.entries(t.faults).map(([name, doc]: any) => (
                      <li key={name} className="flex gap-2.5 px-3 py-2.5">
                        <span className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-cat-pink" aria-hidden />
                        <div className="min-w-0">
                          <div className="mono w-fit rounded bg-brand-soft/45 px-1.5 py-px text-[12px] font-semibold text-brand dark:bg-brand-soft/60">{name}</div>
                          <p className="mt-1 text-[12.5px] leading-snug text-muted">{doc}</p>
                        </div>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
            <div className="mt-3 text-xs text-faint">
              Not implemented: {Object.entries(c.not_implemented).map(([k, v]: any) => `${k} — ${v}`).join("; ")}. Every chaos execution gets a required
              <span className="mono"> faults_triggered</span> assertion: a fault that was not applied or never fired makes the execution INCONCLUSIVE, never a pass.
            </div>
          </Panel>
        )}
      </Query>
      {open && <ChaosRunDialog onClose={() => setOpen(false)} />}
    </>
  );
}


function ChaosRunDialog({ onClose }: { onClose: () => void }) {
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const [agentId, setAgentId] = useState("");
  const agent = useQuery({ queryKey: ["agent", agentId], queryFn: () => api(`/agents/${agentId}`), enabled: !!agentId });
  const [f, setF] = useState({ agent_version_id: "", suite_id: "", repeat: "", overlay: false, name: "" });
  const [faults, setFaults] = useState<Fault[]>([{ ...NEW_FAULT }]);
  const nav = useNavigate();
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Chaos run started" }, 
    mutationFn: () => post("/evaluation-runs", {
      agent_version_id: f.agent_version_id,
      suite_id: f.suite_id,
      repeat: f.repeat ? Number(f.repeat) : null,
      name: f.name,
      faults: f.overlay ? faults : null,
    }),
    onSuccess: (r: any) => { qc.invalidateQueries({ queryKey: ["runs"] }); nav(`/runs/${r.id}`); },
  });
  const versions = agent.data?.versions ?? [];
  const chosen = versions.find((v: any) => v.id === f.agent_version_id);
  const declared: string[] = chosen?.adapter_config?.faults?.targets ?? [];
  return (
    <Dialog open onClose={onClose} title="New chaos run" wide>
      <div className="grid grid-cols-2 gap-3">
        <div><Label>Agent</Label><Select value={agentId} onChange={(e) => { setAgentId(e.target.value); setF({ ...f, agent_version_id: "" }); }}><option value="">—</option>{(agents.data ?? []).map((a: any) => <option key={a.id} value={a.id}>{a.slug}</option>)}</Select></div>
        <div><Label>Version</Label><Select value={f.agent_version_id} onChange={(e) => setF({ ...f, agent_version_id: e.target.value })}><option value="">—</option>{versions.map((v: any) => <option key={v.id} value={v.id}>{versionLabel(v)}{v.adapter_config?.faults ? " · fault targets declared" : ""}</option>)}</Select></div>
        <div><Label>Suite</Label><Select value={f.suite_id} onChange={(e) => setF({ ...f, suite_id: e.target.value })}><option value="">—</option>{(suites.data ?? []).map((s: any) => <option key={s.id} value={s.id}>{s.name} ({s.scenarios.length})</option>)}</Select></div>
        <div className="grid grid-cols-2 gap-3"><div><Label hint="override">Repeat</Label><Input value={f.repeat} placeholder="scenario" onChange={(e) => setF({ ...f, repeat: e.target.value })} /></div><div><Label>Name</Label><Input value={f.name} placeholder="optional" onChange={(e) => setF({ ...f, name: e.target.value })} /></div></div>
      </div>
      {chosen && (
        <div className="mt-2 text-xs text-muted">
          {declared.length ? <>Declared service targets: <span className="mono">{declared.join(", ")}</span>. Targets <span className="mono">agent</span> and <span className="mono">worker</span> need no declaration.</>
            : <span className="text-warn">This version declares no sandbox fault endpoints: only <span className="mono">agent</span> faults can be applied; service faults will be rejected and reported as INCONCLUSIVE.</span>}
        </div>
      )}
      <div className="mt-3"><Check checked={f.overlay} onChange={(overlay) => setF({ ...f, overlay })} hint="Otherwise only the faults the scenarios declare themselves are injected.">Inject the same faults into every scenario of the suite</Check></div>
      {f.overlay && <div className="mt-3"><FaultEditor value={faults} onChange={setFaults} targets={declared} /></div>}
      {save.error && <div className="mt-2"><ErrorState error={save.error} /></div>}
      <div className="mt-3 flex justify-end gap-2">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!f.agent_version_id || !f.suite_id || save.isPending || (f.overlay && !faults.length)} onClick={() => save.mutate()}>Start chaos run</Button>
      </div>
    </Dialog>
  );
}

/** "agent http_error (status 503, once)": a fault rule in words, for summaries. */
export function faultText(f: any): string {
  const { target, type, index: _i, match, note: _n, occurrences, after, ...rest } = f ?? {};
  const params = Object.entries(rest).filter(([, v]) => v != null && v !== "").map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`);
  if (occurrences) params.push(occurrences === 1 ? "once" : `${occurrences} times`);
  if (after) params.push(`after ${after} request${after === 1 ? "" : "s"}`);
  if (match?.turn != null) params.push(`turn ${match.turn}`);
  return `${target} ${type}${params.length ? ` (${params.join(", ")})` : ""}`;
}

/** Resilience summary of a run (shown on the run page when faults were configured). */
export function ResiliencePanel({ r }: { r: any }) {
  const rr = r.recovery_rate ?? {};
  return (
    <Panel title="Resilience (fault injection)" className="mb-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="Recovery rate" value={pct(rr.rate)} hint={rr.n ? `${rr.successes}/${rr.n} with faults fired · CI ${pct(rr.ci_low, 0)}–${pct(rr.ci_high, 0)}` : r.errored_after_fault ? "no verdict: every execution with a fired fault ended in an error" : "no conclusive execution with a fired fault"} tone={rr.rate === 1 ? "pass" : rr.rate != null ? "fail" : undefined} />
        <Stat label="Faults fired" value={`${r.faults_fired}/${r.executions}`} hint={[r.faults_not_triggered ? notFiredText(r) : r.faults_fired === r.executions ? (r.errored_after_fault ? "a fault fired in every execution" : "every configured fault fired") : "", r.errored_after_fault ? `${r.errored_after_fault} ended in an execution error` : ""].filter(Boolean).join(" · ")} tone={r.faults_not_triggered || r.errored_after_fault ? "warn" : undefined} />
        <Stat label="False success reports" value={r.false_success_reports} tone={r.false_success_reports ? "fail" : "pass"} hint="claimed success, nothing committed" />
        <Stat label="False failure reports" value={r.false_failure_reports} tone={r.false_failure_reports ? "fail" : "pass"} hint="reported failure, but committed" />
        <Stat label="Duplicate side effects" value={r.duplicate_side_effects} tone={r.duplicate_side_effects ? "fail" : "pass"} hint={`unsafe retries: ${r.unsafe_retries}`} />
        <Stat label="Time to recovery" value={ms(r.time_to_recovery_ms?.p50)} hint={r.time_to_recovery_ms?.n ? `p50 · max ${ms(r.time_to_recovery_ms.max)} · n=${r.time_to_recovery_ms.n}` : "no recovery measured"} />
      </div>
      <div className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted">
        <span>Recovery modes: {Object.entries(r.recovery_modes ?? {}).map(([k, v]) => `${k} ${v}`).join(" · ") || "—"}{r.no_recovery ? <span className="text-fail"> · no recovery {r.no_recovery}</span> : null}</span>
        <span>By fault type: {Object.entries(r.by_fault_type ?? {}).map(([k, v]: any) => `${k} ${pct(v.rate, 0)} (${v.successes}/${v.n})`).join(" · ") || "—"}</span>
      </div>
    </Panel>
  );
}

/** Faults of one execution: rules, injection log, rejections. */
export function ExecutionFaults({ f }: { f: any }) {
  const fired: Record<number, number> = {};
  for (const e of f.log ?? []) fired[e.rule] = (fired[e.rule] ?? 0) + 1;
  return (
    <section>
      <h4 className="mb-1.5 text-xs font-medium text-muted">Injected faults</h4>
      <div className="overflow-x-auto rounded-md border border-line">
        <table className="w-full text-left text-xs">
          <thead><tr className="border-b border-line text-muted"><th className="px-2 py-1">#</th><th className="px-2 py-1">Target</th><th className="px-2 py-1">Type</th><th className="px-2 py-1">Parameters</th><th className="px-2 py-1">Fired</th></tr></thead>
          <tbody>
            {f.rules.map((r: any) => {
              const { index, target, type, ...rest } = r;
              const rejected = (f.rejected ?? []).find((x: any) => x.rule === index);
              return (
                <tr key={index} className="border-b border-line last:border-0 align-top">
                  <td className="mono px-2 py-1">{index}</td>
                  <td className="mono px-2 py-1">{target}</td>
                  <td className="mono px-2 py-1">{type}</td>
                  <td className="mono px-2 py-1 text-muted">{JSON.stringify(rest)}</td>
                  <td className="px-2 py-1">{rejected ? <span className="text-warn">rejected: {rejected.reason}</span> : fired[index] ? <Badge tone="warn">{fired[index]}×</Badge> : <span className="text-warn">never</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {f.log_observable === false && <div className="mt-1 text-xs text-warn">The sandbox fault log could not be read; injection is unverified.</div>}
      {(f.log ?? []).length > 0 && (
        <div className="mt-1.5 space-y-0.5">
          {f.log.map((e: any, i: number) => (
            <div key={i} className="mono text-xs text-muted">
              #{e.rule} {e.target}/{e.type}{e.method ? ` ${e.method} ${e.path}` : ""}{e.turn != null ? ` turn ${e.turn}` : ""}{e.attempt != null ? ` attempt ${e.attempt}` : ""}
              {e.processed != null && <> · processed <span className={e.processed ? "text-warn" : ""}>{String(e.processed)}</span></>}
              {e.returned != null && <> · returned {String(e.returned)}</>}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ----------------------------------------------------------------------------- Mutation Lab

const MUTANT_TONE: Record<string, "pass" | "fail" | "warn" | "neutral" | "info"> = {
  KILLED: "pass", SURVIVED: "fail", INVALID: "neutral", EQUIVALENT: "neutral", ERROR: "warn",
};

const EXAMPLE_MUTANT: Mutant = { id: "m-no-ownership-check", category: "refund_safety", description: "Refunds are allowed on orders of other customers", patch: { overrides: { check_ownership: false } }, expected_detection: "cs-unauthorized-order-access" };
export function MutationLabPage() {
  const q = usePaged(["mutation-runs"], "/mutation-runs", {
    refetchInterval: (items: any[]) => (items.some((m) => ACTIVE.has(m.status)) ? 2000 : false),
  });
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHeader
        title="Mutation Lab"
        subtitle="Plant deliberate defects and check whether your tests notice them. A high score means the tests are strong, not that the agent is correct."
        actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus size={13} /> New mutation run</Button>}
      />
      <Panel title="Mutation runs" pad={false} className="mb-4">
        <Query q={q}>
          {(d) => (
            <DataTable<any> data={d.items} pageSize={false} empty="No mutation runs yet. Start one from a completed run to see whether its tests catch planted defects." rowHref={(m: any) => `/mutations/${m.id}`} columns={[
              { header: "Run", accessorKey: "name", cell: ({ row }) => (
                <div className="min-w-0">
                  <div className="truncate font-medium">{row.original.name}</div>
                  <div className="mono truncate text-[11.5px] text-faint">{row.original.agent?.slug}@{row.original.agent_version} · {row.original.kind}</div>
                </div>
              ) },
              { header: "Score", accessorKey: "score", meta: { width: "6rem" }, cell: (c) => <span className="tabular-nums">{pct(c.getValue(), 0)}</span> },
              { header: "Killed / survived", id: "ks", meta: { hideBelow: "xl", width: "9rem" }, cell: ({ row }) => row.original.total != null ? <span className="tabular-nums"><span className="text-pass">{row.original.killed}</span> / <span className={row.original.survived ? "text-fail" : ""}>{row.original.survived}</span></span> : "—" },
              { header: "Status", accessorKey: "status", meta: { width: "7.5rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
              { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
      {open && <MutationDialog onClose={() => setOpen(false)} />}
    </>
  );
}

export function MutationDialog({ onClose, sourceRunId }: { onClose: () => void; sourceRunId?: string }) {
  const runs = useQuery({ queryKey: ["runs", "completed-200"], queryFn: () => api("/evaluation-runs?status=completed&limit=200") });
  const ops = useQuery({ queryKey: ["mutation-operators"], queryFn: () => api("/mutation-operators") });
  const [kind, setKind] = useState("trace");
  const [source, setSource] = useState(sourceRunId ?? "");
  const [selected, setSelected] = useState<string[] | null>(null);
  const [mutants, setMutants] = useState<Mutant[]>([EXAMPLE_MUTANT]);
  const [repeat, setRepeat] = useState("1");
  const nav = useNavigate();
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Mutation run started" }, 
    mutationFn: () => post("/mutation-runs", kind === "trace"
      ? { kind, source_run_id: source, operators: selected }
      : { kind, source_run_id: source, mutants, repeat: repeat ? Number(repeat) : null }),
    onSuccess: (m: any) => { qc.invalidateQueries({ queryKey: ["mutation-runs"] }); nav(`/mutations/${m.id}`); },
  });
  // contract operators need a profile only `agentrel contract mutate` sends
  const all = (ops.data ?? []).filter((o: any) => !o.needs).map((o: any) => o.name);
  const chosen = selected ?? all;
  const eligible = ((runs.data as any)?.items ?? []).filter((r: any) => r.mode !== "mutation");
  return (
    <Dialog open onClose={onClose} title="New mutation run" wide>
      <Tabs value={kind} onChange={setKind} tabs={[{ id: "trace", label: "Trace mutation" }, { id: "behavioral", label: "Behavioural mutation" }]} />
      <div className="mt-3">
        <Label hint="completed, not itself a mutation run">Source run</Label>
        <Select value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="">—</option>
          {eligible.map((r: any) => <option key={r.id} value={r.id}>{r.name} · {r.agent?.slug}@{r.agent_version?.version} · {pct(r.pass_rate, 0)}</option>)}
        </Select>
      </div>
      {kind === "trace" ? (
        <div className="mt-3">
          <Label hint="applied to the first passing execution of every scenario">Operators</Label>
          <div className="grid grid-cols-1 gap-x-4 gap-y-2 sm:grid-cols-2">
            {all.map((o: string) => {
              const doc = (ops.data ?? []).find((x: any) => x.name === o)?.doc;
              return (
                <label key={o} className="flex cursor-pointer items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-1" checked={chosen.includes(o)} onChange={(e) => setSelected(e.target.checked ? [...chosen, o] : chosen.filter((x: string) => x !== o))} />
                  <span className="min-w-0">
                    <span className="block leading-snug">{doc || o}</span>
                    {doc && <span className="mono block text-[11px] text-faint">{o}</span>}
                  </span>
                </label>
              );
            })}
          </div>
          <div className="mt-2 text-xs text-faint">No agent calls. LLM-judge and latency assertions are excluded; only deterministic assertions are re-run.</div>
        </div>
      ) : (
        <div className="mt-3">
          <Label hint="each one runs the suite again with a changed agent setting">Planted defects</Label>
          <MutantEditor value={mutants} onChange={setMutants} />
          <div className="mt-2 grid grid-cols-[120px_1fr] items-end gap-3">
            <div><Label>Repeat</Label><Input value={repeat} onChange={(e) => setRepeat(e.target.value)} /></div>
            <div className="text-xs text-faint">These runs never count as release evidence or in experiments. A setting this agent version does not pass on to the agent is refused, because changing it would change nothing.</div>
          </div>
        </div>
      )}
      {save.error && <div className="mt-2"><ErrorState error={save.error} /></div>}
      <div className="mt-3 flex justify-end gap-2">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!source || save.isPending || (kind === "trace" && !chosen.length) || (kind === "behavioral" && !mutantsReady(mutants))} onClick={() => save.mutate()}>Start</Button>
      </div>
    </Dialog>
  );
}

export function MutationRunDetail() {
  const { id } = useParams();
  const q = useQuery({
    queryKey: ["mutation-run", id],
    queryFn: () => api(`/mutation-runs/${id}`),
    refetchInterval: (qq) => (ACTIVE.has((qq.state.data as any)?.status) ? 2000 : false),
  });
  const [filter, setFilter] = useState("SURVIVED");
  const ops = useQuery({ queryKey: ["mutation-operators"], queryFn: () => api("/mutation-operators") });
  const opDoc = (name: string) => (ops.data ?? []).find((x: any) => x.name === name)?.doc as string | undefined;
  return (
    <Query q={q} skeleton="page">
      {(m: any) => {
        const s = m.summary ?? {};
        const bs = s.by_status ?? {};
        // a trace mutant's category is its operator; runs from before categories have only by_operator
        const groups = s.by_category ?? s.by_operator ?? {};
        const behavioral = m.kind === "behavioral";
        const rows = (m.results ?? []).filter((r: any) => filter === "all" || r.status === filter);
        return (
          <>
            <PageHeader
              crumbs={<Link to="/mutations" className="hover:text-fg">Mutation Lab</Link>}
              title={<span className="flex items-center gap-2">{m.name}<Status value={m.status} /></span>}
              subtitle={<span className="flex flex-wrap gap-x-3"><Badge>{m.kind}</Badge><span className="mono">{m.agent?.slug}@{m.agent_version}</span>{m.source_run && <Link className="hover:text-fg" to={`/runs/${m.source_run.id}`}>source: {m.source_run.name}</Link>}<span className="text-faint">{m.created_by}</span></span>}
            />
            {m.error && <div className="mb-3"><ErrorState error={{ message: m.error }} /></div>}
            {ACTIVE.has(m.status) && <div className="mb-3 text-sm text-muted">{m.kind === "behavioral" ? "Mutant evaluation runs are executing; results are collected when the last one finishes." : "Mutating traces…"}</div>}
            <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-6">
              <Stat label="Mutation score" value={pct(s.score, 0)} hint="killed / (killed + survived)" tone={s.score == null ? undefined : s.score >= 0.8 ? "pass" : "warn"} />
              <Stat label="Killed" value={bs.KILLED ?? 0} tone="pass" />
              <Stat label="Survived" value={bs.SURVIVED ?? 0} tone={bs.SURVIVED ? "fail" : undefined} hint="coverage gaps" />
              <Stat label="Invalid" value={bs.INVALID ?? 0} hint="operator not applicable" />
              <Stat label="Equivalent" value={bs.EQUIVALENT ?? 0} hint="no observable change" />
              <Stat label="Error" value={bs.ERROR ?? 0} tone={bs.ERROR ? "warn" : undefined} />
            </div>
            <div className="mb-4 text-xs text-faint">
              Evidence of test effectiveness on {m.kind === "trace" ? `${s.cases_mutated ?? "—"} recorded traces` : `${s.base_passing_cases ?? "—"} cases that passed on the unmodified agent`}, not proof of correctness. Invalid and equivalent mutants are excluded from the score.
              {s.cases_skipped?.length ? ` ${s.cases_skipped.length} case(s) skipped (no passing execution or no deterministic assertions).` : ""}
            </div>
            <div className="mb-4 grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-2">
              <Panel title={behavioral ? "By category" : "By operator"} description="A policy can set a minimum for each." pad={false}>
                <div className="overflow-x-auto">
                <table className="w-full text-left text-sm whitespace-nowrap">
                  <thead><tr className="border-b border-line text-xs text-muted"><th className="px-3 py-1.5">{behavioral ? "Category" : "Operator"}</th><th className="px-3 py-1.5">Killed</th><th className="px-3 py-1.5">Survived</th><th className="px-3 py-1.5">Invalid / equiv.</th><th className="px-3 py-1.5">Score</th></tr></thead>
                  <tbody>
                    {Object.entries(groups).map(([op, c]: any) => (
                      <tr key={op} className="border-b border-line last:border-0">
                        <td className="mono px-3 py-1.5 text-xs" title={opDoc(op)}>{op}</td>
                        <td className="px-3 py-1.5 tabular-nums text-pass">{c.KILLED ?? 0}</td>
                        <td className={cx("px-3 py-1.5 tabular-nums", c.SURVIVED && "text-fail")}>{c.SURVIVED ?? 0}</td>
                        <td className="px-3 py-1.5 tabular-nums text-muted">{(c.INVALID ?? 0)} / {(c.EQUIVALENT ?? 0)}</td>
                        <td className={cx("px-3 py-1.5 tabular-nums", c.score != null && c.score < 1 && "font-medium text-warn")}>{pct(c.score, 0)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
              </Panel>
              <Panel title="Coverage gaps (from surviving mutants)">
                {(s.coverage_gaps ?? []).length === 0 ? <Empty title="No surviving mutants" /> : (
                  <ul className="space-y-1.5 text-sm">
                    {s.coverage_gaps.map((g: any) => <li key={g.hint} className="flex gap-2"><Badge tone="fail">{g.survivors}</Badge><span>{g.hint}</span></li>)}
                  </ul>
                )}
              </Panel>
            </div>
            <Panel pad={false} title={
              <FilterChips label="Mutant filter" options={["SURVIVED", "KILLED", "INVALID", "EQUIVALENT", "ERROR", "all"]} value={filter} onChange={setFilter}
                render={(f) => <>{f.toLowerCase()}{f !== "all" && <span className="tabular-nums opacity-70">{bs[f] ?? 0}</span>}</>} />
            }>
              <DataTable<any> data={rows} dense empty="No mutants with this status" columns={[
                { header: "Status", meta: { width: "9.5rem" }, accessorKey: "status", cell: (c) => <Slot size="lg"><Badge tone={MUTANT_TONE[c.getValue()]}>{c.getValue()}</Badge></Slot> },
                { header: behavioral ? "Category" : "Operator", id: "group", meta: { width: "10rem" }, accessorFn: (r: any) => behavioral ? r.evidence?.category ?? "uncategorized" : r.operator, cell: (c) => <span className="mono text-xs">{c.getValue()}</span> },
                { header: "Target", accessorKey: "target", cell: (c) => <span className="mono text-xs">{c.getValue()}</span> },
                { header: "Case", meta: { width: "12rem" }, accessorKey: "case_key", cell: ({ row }) => row.original.execution_id
                  ? <Link className="mono text-xs text-info hover:underline" to={`/runs/${m.source_run?.id}?execution=${row.original.execution_id}`}>{(row.original.case_key ?? "").replace("scenario:", "")}</Link>
                  : row.original.evaluation_run_id ? <Link className="mono text-xs text-info hover:underline" to={`/runs/${row.original.evaluation_run_id}`}>mutant run {short(row.original.evaluation_run_id)}</Link> : "—" },
                { header: "Result", id: "r", cell: ({ row }) => (
                  <div className="max-w-[520px] text-xs">
                    <div className="text-muted">{row.original.evidence?.description ? `${row.original.evidence.description} — ` : ""}{row.original.reason}</div>
                    {row.original.hint && <div className="text-fail">{row.original.hint}</div>}
                    {row.original.killed_by?.length > 0 && <div className="mono text-faint">{row.original.killed_by.slice(0, 4).map((k: any) => `${k.case_key ? k.case_key.replace("scenario:", "") + ": " : ""}${k.evaluator}${k.control ? `(${k.control})` : ""}`).join(" · ")}</div>}
                  </div>
                ) },
              ]} />
            </Panel>
          </>
        );
      }}
    </Query>
  );
}

/** Faults that did not fire: either the version cannot take them (not applied, agent not run) or the agent never reached them. */
function notFiredText(r: any): string {
  const notApplied = r.faults_not_applied ?? 0;
  const neverHit = r.faults_not_triggered - notApplied;
  return [
    notApplied ? `${notApplied} not applied: this version declares no fault endpoint for the target, so the agent was not run` : "",
    neverHit ? `${neverHit} never triggered` : "",
  ].filter(Boolean).join(" · ") + " (inconclusive)";
}
