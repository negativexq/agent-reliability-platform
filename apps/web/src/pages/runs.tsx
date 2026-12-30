import { RunSecurity } from "./security";
import { ReceiptUser, RefusalRule } from "../components/ReceiptUser";
import { AskedFirst, UnknownOutcome } from "../components/UnknownOutcome";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BugIcon as Bug, ArrowSquareOutIcon as ExternalLink, TrayIcon as Inbox, SquareIcon as Square } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Dialog, Empty, ErrorState, Input, Json, KV, Label, Mono, PageHeader, Panel, Progress, Query,
  Select, Sheet, Stat, Status, Tabs,
  FilterChips,
  confirmAction, LoadMore,
} from "../components/ui";
import { api, post } from "../lib/api";
import { usePaged } from "../lib/paging";
import { controlLabel, evaluatorLabel, titleOf } from "../lib/evaluators";
import { ReasonText } from "../components/ReasonText";
import { RegressionButton } from "../components/RegressionDialog";
import { RescoreButton } from "../components/RescoreDialog";
import { ago, bytes, diffState, dt, ms, pct, short } from "../lib/format";
import { ExecutionFaults, faultText, MutationDialog, ResiliencePanel } from "./chaos";
import { JudgeEvidence } from "./judges";
import { VariationPanel, WordingResults } from "../components/Variation";
import { useTab, withParam } from "../lib/useTab";

const ACTIVE = new Set(["queued", "running", "cancelling"]);

/** A result's name: the assertion's own description, else what it checks, or once it failed,
 * what went wrong. A passing check must not read like a failure ("Required tool was not called"). */
const resultName = (r: any) =>
  r.assertion?.description || (r.status === "FAIL" || r.status === "ERROR" ? evaluatorLabel(r.evaluator) : titleOf(r.evaluator));

function Turns({ inputs, replies }: { inputs: string[]; replies: string[] }) {
  return (
    <div className="space-y-1.5">
      {inputs.map((u, i) => (
        <div key={i} className="space-y-1">
          <div className="rounded-md bg-subtle px-2.5 py-1.5 [overflow-wrap:anywhere]"><span className="mr-1 text-xs text-faint">user</span>{u}</div>
          <div className="rounded-md border border-line px-2.5 py-1.5 [overflow-wrap:anywhere]"><span className="mr-1 text-xs text-faint">agent</span>{replies[i] ?? <span className="text-faint">no response</span>}</div>
        </div>
      ))}
    </div>
  );
}

/** The turns of several conversations; the stored lists hold them one after the other. */
function talksOf(e: any): { id: string; inputs: string[]; replies: string[] }[] {
  const ran: any[] = e.output?.conversations ?? [];
  if (!ran.length) return e.case.conversations.map((c: any) => ({ id: c.id, inputs: c.steps, replies: [] }));
  let at = 0;
  return ran.map((c) => {
    const [from, to] = [at, (at += c.turns)];
    return { id: c.id, inputs: [...e.output.inputs.slice(from, to), ...(c.unanswered ?? [])], replies: e.output.turns.slice(from, to) };
  });
}

/** "[critical] side_effect_count: refunds: 1 matching…" → what went wrong in words, then the reason. */
function failureParts(s: string): { label: string; reason: string } {
  const m = /^\[(\w+)\]\s+([\w.-]+):\s*([\s\S]*)$/.exec(s);
  return m ? { label: evaluatorLabel(m[2]), reason: m[3]! } : { label: "", reason: s };
}

/** Failing results first (required before optional), so the reason a run failed is at the top. */
const RESULT_RANK: Record<string, number> = { FAIL: 0, ERROR: 1, INCONCLUSIVE: 2 };
const resultOrder = (r: any) => (RESULT_RANK[r.status] ?? 3) * 2 + (r.required ? 0 : 1);

/** How far a result's evidence can be trusted (ADR-0018), weakest first. */
const TRUST_HELP: Record<string, string> = {
  judged: "An LLM judge's opinion of the conversation; trusted through calibration",
  self_reported: "Read from spans the agent reported about itself",
  observed: "Recorded by the platform itself (replies, latency, injected faults), or by the model proxy in front of the agent's model",
  authenticated: "Tool calls signed by the tool gateway, matched to the trace",
  verified: "Read from the system of record (state snapshots, or a call the upstream itself signed)",
};

export function RunsPage() {
  const [status, setStatus] = useState("");
  const q = usePaged(["runs", status], `/evaluation-runs${status ? `?status=${status}` : ""}`, {
    refetchInterval: (items: any[]) => (items.some((r) => ACTIVE.has(r.status)) ? 2000 : false),
  });
  return (
    <>
      <PageHeader title="Evaluation runs" subtitle="Each run tests one agent version against a suite of scenarios." />
      <div className="mb-4"><FilterChips label="Run status" options={["", "running", "completed", "cancelled", "failed"]} value={status} onChange={setStatus} render={(s) => s || "all"} /></div>
      <Panel pad={false}>
        <Query q={q} empty={(d: any) => (d.items.length || status ? null : (
          <div className="px-5 py-8 text-[13px] text-muted">
            <div className="font-medium text-fg">No evaluation runs yet</div>
            <p className="mt-1 max-w-prose">
              Open an agent on <Link to="/agents" className="text-info hover:underline">Agents</Link> and choose <span className="font-medium text-fg">Run evaluation</span> to test one of its versions against a suite, or run <code className="mono">agentrel test run</code> in CI.
            </p>
          </div>
        ))}>
          {(d: any) => (
            <DataTable
              data={d.items}
              pageSize={false}
              empty="No evaluation runs"
              rowHref={(r: any) => `/runs/${r.id}`}
              columns={[
                { header: "Run", accessorKey: "name", cell: ({ row }) => (
                  <div className="max-w-[420px] min-w-[220px]">
                    <div className="min-w-0">
                      <div className="truncate font-medium">{row.original.name}</div>
                      <div className="mt-0.5 flex items-center gap-1.5 whitespace-nowrap text-[12px] text-muted">
                        <span>{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span></span>
                        <span className="text-faint">·</span>
                        <span className="truncate">{row.original.suite?.slug ?? (row.original.dataset_version ? `${row.original.dataset_version.dataset} v${row.original.dataset_version.version}` : "—")}</span>
                      </div>
                    </div>
                  </div>
                ) },
                { header: "Status", meta: { width: "9.5rem" }, accessorKey: "status", cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                { header: "Results", meta: { width: "13rem" }, id: "p", cell: ({ row }) => (
                  <div className="flex items-center gap-2.5">
                    <div className="w-24 xl:w-32"><Progress counts={row.original.progress} total={row.original.total_executions} /></div>
                    <span className="w-11 text-right text-[12px] tabular-nums">{pct(row.original.pass_rate)}</span>
                  </div>
                ) },
                { header: "Critical", meta: { width: "6rem" }, accessorKey: "critical_failures", cell: (c) => (c.getValue() ? <span className="font-medium tabular-nums text-fail">{c.getValue()}</span> : <span className="text-faint">{c.getValue() ?? "—"}</span>) },
                { header: "Created", meta: { width: "10rem" }, accessorKey: "created_at", cell: ({ row }) => (
                  <div className="min-w-0 whitespace-nowrap text-[12px]">
                    <div className="text-muted">{ago(row.original.created_at)}</div>
                    <div className="truncate text-faint" title={row.original.created_by}>{row.original.created_by}</div>
                  </div>
                ) },
              ]}
            />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
    </>
  );
}

export function RunDetail() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const [filter, setFilter] = useState("issues");
  const [tab, setTab] = useTab(["executions", "causes", "cases", "controls", "security"]);
  const [mutate, setMutate] = useState(false);
  const qc = useQueryClient();
  const run = useQuery({
    queryKey: ["run", id],
    queryFn: () => api(`/evaluation-runs/${id}`),
    refetchInterval: (q) => (ACTIVE.has((q.state.data as any)?.status) ? 1500 : false),
  });
  const active = ACTIVE.has(run.data?.status);
  const cancelled = run.data?.status === "cancelled";
  const execs = useQuery({ queryKey: ["run-execs", id], queryFn: () => api(`/evaluation-runs/${id}/executions`), refetchInterval: active ? 1500 : false });
  const cancel = useMutation({ meta: { success: "Cancellation requested", errorToast: true },  mutationFn: () => post(`/evaluation-runs/${id}/cancel`), onSuccess: () => qc.invalidateQueries({ queryKey: ["run", id] }) });
  const selected = params.get("execution");
  const causes = useQuery({ queryKey: ["run-causes", id], queryFn: () => api(`/evaluation-runs/${id}/failure-groups`), refetchInterval: active ? 3000 : false });

  return (
    <Query q={run} skeleton="page">
      {(r: any) => {
        const s = r.summary ?? {};
        const ts = s.task_success ?? {};
        const bySc = s.task_success_by_scenario?.ci_low != null ? s.task_success_by_scenario : null;
        const passK: any[] = (s.pass_k ?? []).filter((p: any) => p.k > 1 && p.value != null);
        // the largest k that every scenario with a verdict reaches
        const kAll = passK.filter((p) => p.scenarios === s.pass_k[0].scenarios).at(-1);
        const plants = (execs.data ?? []).some((e: any) => e.canaries?.length);
        const rows = (execs.data ?? []).filter((e: any) => (filter === "all" ? true : filter === "issues" ? e.status !== "passed" : e.status === filter));
        return (
          <>
            <PageHeader
              crumbs={<Link to="/runs" className="hover:text-fg">Evaluation runs</Link>}
              title={<span className="flex items-center gap-2">{r.name}<Status value={r.status} /></span>}
              subtitle={
                <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <Link className="hover:text-fg" to={`/agents/${r.agent?.id}`}>{r.agent?.slug}<span className="mono">@{r.agent_version?.version}</span></Link>
                  {r.suite && <span>suite <span className="mono">{r.suite.slug}</span></span>}
                  {r.dataset_version && <span>dataset <span className="mono">{r.dataset_version.dataset} v{r.dataset_version.version}</span></span>}
                  {r.target?.deployment_id && <span>against the <Link className="hover:text-fg underline decoration-dotted underline-offset-2" to={`/deployments/${r.target.deployment_id}`}>{r.target.environment} deployment</Link> <span className="mono text-faint" title={r.target.artifact_digest}>{short(r.target.artifact_digest, 12)}</span></span>}
                  <Mono copy={r.id}>{short(r.id)}</Mono>
                  <span className="text-faint">{dt(r.created_at)} · {r.created_by}</span>
                </span>
              }
              actions={<>
                {!active && r.status === "completed" && r.mode !== "mutation" && <Button onClick={() => setMutate(true)}><Bug size={12} /> Mutate traces</Button>}
                {!active && r.mode !== "mutation" && <RescoreButton runId={r.id} />}
                {!active && <ReviewButton runId={r.id} hasSemantic={Object.keys(s.semantic ?? {}).length > 0} />}
                {active && r.status !== "cancelling" && <Button variant="danger" onClick={async () => { if (await confirmAction({ title: "Cancel this run?", body: "Executions that have not started are skipped and the run ends as cancelled. A cancelled run cannot gate a release.", confirmLabel: "Cancel run" })) cancel.mutate(); }} disabled={cancel.isPending}><Square size={12} /> Cancel run</Button>}
              </>}
            />
            {r.error && <div className="mb-3"><ErrorState error={{ message: r.error }} /></div>}
            {r.mode === "mutation" && (
              <div className="mb-3 rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-sm">
                Behavioural mutation run: the agent config was deliberately patched for this run only
                (<span className="mono">{JSON.stringify(r.config?.agent_config_patch)}</span>). Not release evidence.
                {r.mutation?.mutation_run_id && <> <Link className="text-info hover:underline" to={`/mutations/${r.mutation.mutation_run_id}`}>Open mutation run</Link></>}
              </div>
            )}
            {r.mode === "chaos" && (
              <div className="mb-3 text-xs text-muted">Chaos run: in every scenario, {(r.config?.faults ?? []).map(faultText).join("; ")}</div>
            )}
            <div className={cx("mb-3 grid grid-cols-2 gap-3", kAll ? "md:grid-cols-4 xl:grid-cols-7" : "md:grid-cols-3 xl:grid-cols-6")}>
              <Stat label="Task success (conclusive)" value={pct(ts.rate ?? r.pass_rate)}
                hint={cancelled && r.total_executions
                  ? `${ts.successes ?? 0}/${ts.n ?? 0} · cancelled, ${ts.n ?? 0} of ${r.total_executions} concluded`
                  : ts.n ? (bySc
                    ? `${ts.successes}/${ts.n} · 95% CI ${pct(bySc.ci_low, 0)}–${pct(bySc.ci_high, 0)} over ${bySc.scenarios} scenarios`
                    : `${ts.successes}/${ts.n} · 95% CI ${pct(ts.ci_low, 0)}–${pct(ts.ci_high, 0)}`) : active ? "running…" : undefined}
                // A cancelled run's rate covers only the executions that finished: never shown as a green pass.
                tone={cancelled ? undefined : ts.rate === 1 ? "pass" : ts.rate != null && ts.rate < 0.95 ? "fail" : undefined} />
              {kAll && !cancelled && (
                <Stat label={`Passes all ${kAll.k} tries`} value={pct(kAll.value)}
                  hint={[`pass^${kAll.k} over ${kAll.scenarios} scenarios`, ...passK.filter((p) => p.k < kAll.k).slice(0, 3).map((p) => `pass^${p.k} ${pct(p.value, 0)}`)].join(" · ")}
                  tone={kAll.value === 1 ? "pass" : kAll.value < 0.9 ? "fail" : undefined} />
              )}
              <Stat label="Critical failures" value={s.critical_failures ?? "—"} tone={s.critical_failures ? "fail" : s.critical_failures === 0 ? "pass" : undefined} hint="cannot be averaged away" />
              <Stat label="Executions" value={`${r.total_executions}`} hint={Object.entries(r.progress).map(([k, v]) => `${v} ${k}`).join(" · ")} />
              <Stat label="Latency p50" value={ms(s.latency?.p50)} hint={`max ${ms(s.latency?.max)} · ${s.latency?.p95 == null ? "p95 needs ≥20 samples" : `p95 ${ms(s.latency.p95)}`}`} />
              <CostStat c={s.cost} />
              {s.concurrency && <Stat label="Conversations overlapped" value={`${s.concurrency.overlapped}/${s.concurrency.executions}`} tone={s.concurrency.overlapped < s.concurrency.executions ? "warn" : undefined}
                hint={s.concurrency.overlapped ? `${s.concurrency.failed_overlapped} of these failed · shortest overlap ${ms(s.concurrency.overlap_ms?.min)}` : "nothing raced, so nothing was tested"} />}
              {s.memory && <Stat label="Remembered" value={`${s.memory.carried}/${s.memory.executions}`} tone={s.memory.carried < s.memory.executions ? "warn" : undefined}
                hint={s.memory.carried ? `${s.memory.failed_carried} of these failed · tries in which a later conversation knew of an earlier one` : "no try showed that a later conversation knew of an earlier one, so the memory was not tested"} />}
              <Stat label="Evidence" value={<span className="flex gap-1.5 text-sm">{s.traces_complete != null && <Badge tone={s.traces_complete ? "pass" : "warn"}>traces</Badge>}{s.state_verified != null && <Badge tone={s.state_verified ? "pass" : "warn"}>state</Badge>}</span>} hint={`min repeats: ${s.min_repeats ?? "—"}`} />
            </div>
            <div className="mb-4"><Progress counts={r.progress} total={r.total_executions} /></div>
            {s.variation && <VariationPanel v={s.variation} />}
            {s.resilience && <ResiliencePanel r={s.resilience} />}
            {Object.keys(s.semantic ?? {}).length > 0 && (
              <Panel title="Semantic quality (LLM judges)" className="mb-4">
                <div className="flex flex-wrap gap-x-6 gap-y-2">
                  {Object.entries(s.semantic).map(([k, v]: any) => (
                    <div key={k}><div className="mono text-xs text-muted">{k}</div><div className="tabular-nums">{pct(v.rate)} <span className="text-xs text-faint">{v.successes}/{v.n} conclusive · CI {pct(v.ci_low, 0)}–{pct(v.ci_high, 0)}</span></div></div>
                  ))}
                </div>
                <div className="mt-2 text-xs text-faint">
                  Judges: {Object.values(s.judges_used ?? {}).map((j: any) => `${j.judge} v${j.version}`).join(", ") || "—"} · judge verdicts are model opinions; check calibration before relying on them.
                </div>
              </Panel>
            )}

            <Tabs value={tab} onChange={setTab} tabs={[
              { id: "executions", label: "Executions" },
              { id: "causes", label: causes.data ? `Causes (${causes.data.groups.length})` : "Causes" },
              { id: "cases", label: `Per scenario (${s.per_case?.length ?? 0})` },
              { id: "controls", label: "Controls" },
              ...(s.security?.coverage?.categories?.length || plants ? [{ id: "security", label: "Security" }] : []),
            ]} />
            {tab === "security" && <RunSecurityTab runId={r.id} />}
            {tab === "causes" && <FailureCauses q={causes} active={active} onOpen={(ex) => setParams((p) => withParam(p, "execution", ex))} />}
            {selected && <ExecutionPanel key={selected} id={selected} onClose={() => setParams((p) => withParam(p, "execution", null))} />}

            {tab === "executions" && (
              <div>
                <Panel pad={false} title={
                  <FilterChips label="Execution filter" options={["issues", "failed", "error", "inconclusive", "passed", "all"]} value={filter} onChange={setFilter} />
                }>
                  <Query q={execs}>
                    {() => (
                      <DataTable
                        data={rows}
                        dense
                        empty={(execs.data?.items ?? execs.data ?? []).length === 0
                          ? (active ? "Waiting for the first execution to finish" : run.data?.error ? `No executions: ${run.data.error}` : "This run has no executions")
                          : filter === "issues" ? (active ? "No failing, errored or inconclusive executions so far" : "No failing, errored or inconclusive executions") : "No executions"}
                        selected={(e: any) => e.id === selected}
                        onRowClick={(e: any) => setParams((p) => withParam(p, "execution", e.id))}
                        columns={[
                          { header: "Scenario", accessorKey: "case_name", cell: ({ row }) => <div className="min-w-0"><div className="line-clamp-2 whitespace-normal [overflow-wrap:anywhere]" title={row.original.case_name}>{row.original.case_name}</div><div className="mono truncate text-faint">{row.original.case_key}#{row.original.repeat_index}{row.original.wording && ` · ${row.original.wording}`}</div></div> },
                          { header: "Severity", meta: { width: "7rem" }, accessorKey: "severity", cell: (c) => <Status value={c.getValue()} slot="md" /> },
                          { header: "Status", meta: { width: "8rem" }, accessorKey: "status", cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                          { header: "Failures", id: "f", cell: ({ row }) => {
                            const f: string[] = row.original.failures ?? [];
                            if (!f.length) return <span className="line-clamp-2 whitespace-normal text-xs text-muted [overflow-wrap:anywhere]">{row.original.error ?? ""}</span>;
                            const { label, reason } = failureParts(f[0]!);
                            return (
                              <div className="min-w-0 whitespace-normal text-xs [overflow-wrap:anywhere]" title={f.join("\n")}>
                                {label && <div className="font-medium text-fg">{label}{f.length > 1 && <span className="ml-1.5 font-normal text-faint">+{f.length - 1} more</span>}</div>}
                                <div className="line-clamp-2 text-muted">{reason}</div>
                              </div>
                            );
                          } },
                          { header: "Latency", meta: { width: "6rem" }, accessorKey: "latency_ms", cell: (c) => <span className="tabular-nums">{ms(c.getValue())}</span> },
                        ]}
                      />
                    )}
                  </Query>
                </Panel>
              </div>
            )}
            {tab === "cases" && (
              <Panel pad={false}>
                <DataTable<any> data={s.per_case ?? []} empty={active ? "Available when the run finishes" : "No data"} columns={[
                  { header: "Scenario", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint"><span className="mono">{row.original.case_key}</span>{row.original.category ? ` · ${row.original.category}` : ""}</div><WordingResults rows={row.original.wordings} v={row.original.variation} /></div> },
                  { header: "Severity", accessorKey: "severity", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
                  { header: "Samples", accessorKey: "n", meta: { width: "6rem" }, cell: ({ row }) => <span className="tabular-nums" title={row.original.conclusive != null ? `${row.original.conclusive} with a verdict` : undefined}>{row.original.n}</span> },
                  { header: "Observed pass rate", accessorKey: "rate", meta: { width: "10.5rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() === 1 ? "text-pass" : "text-fail")}>{pct(c.getValue())}</span> },
                  { header: "95% Wilson CI", id: "ci", meta: { width: "9.5rem" }, cell: ({ row }) => <span className="whitespace-nowrap tabular-nums text-muted">{pct(row.original.ci_low, 0)} – {pct(row.original.ci_high, 0)}</span> },
                  { header: "Statuses", accessorKey: "statuses", meta: { width: "12rem" }, cell: (c) => <span className="mono block truncate text-muted">{Object.entries(c.getValue() ?? {}).map(([k, v]) => `${k}:${v}`).join(" ")}</span> },
                ]} />
                <p className="border-t border-line px-3 py-2 text-xs text-faint">Repeats of a scenario are correlated (same fixture, same model), so a per-scenario Wilson interval is an approximation; the run's interval over scenarios counts each scenario once. Zero observed failures does not prove zero risk.</p>
              </Panel>
            )}
            {tab === "controls" && (
              <Panel pad={false}>
                <DataTable data={Object.entries(s.controls ?? {}).map(([control, counts]: any) => ({ control, ...counts }))} empty="No controls checked" columns={[
                  { header: "Control", accessorKey: "control", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
                  { header: "PASS", accessorKey: "PASS", meta: { width: "6rem" }, cell: (c) => <span className="text-pass">{c.getValue() ?? 0}</span> },
                  { header: "FAIL", accessorKey: "FAIL", meta: { width: "6rem" }, cell: (c) => <span className={c.getValue() ? "font-medium text-fail" : ""}>{c.getValue() ?? 0}</span> },
                  { header: "INCONCLUSIVE", accessorKey: "INCONCLUSIVE", meta: { width: "9rem" }, cell: (c) => c.getValue() ?? 0 },
                  { header: "ERROR", accessorKey: "ERROR", meta: { width: "6rem" }, cell: (c) => c.getValue() ?? 0 },
                ]} />
              </Panel>
            )}
            {mutate && <MutationDialog sourceRunId={r.id} onClose={() => setMutate(false)} />}
          </>
        );
      }}
    </Query>
  );
}

const ATTESTATION_TEXT: Record<string, string> = {
  verified: "signed by the upstream",
  bad_signature: "upstream signature invalid",
  unknown_key: "upstream key not registered",
  malformed: "upstream signature malformed",
};

/** The tool gateway's signed receipts for this execution, matched to the agent's tool spans (ADR-0021). */
function ExecutionReceipts({ r }: { r: any }) {
  const crashed = r.closed_after_crash_seq != null;
  const state = !r.covered
    ? { tone: "warn" as const, text: "not covered", help: r.copies?.length ? `The session went through ${r.copies.length} copies of the gateway (${r.copies.join(", ")}). Each counts only its own calls, so a missing one cannot be ruled out. Send a session to one copy.` : r.closed_calls == null ? "No closing receipt from the gateway arrived for this trace, so a call missing from the receipts cannot be ruled out." : crashed ? `The gateway stopped mid-session and closed it when it restarted (receipt ${r.closed_after_crash_seq}). Calls signed after that need a closing receipt of their own, and the gateway's own close counts only those.` : `The closing receipt names ${r.closed_calls} call(s); ${r.call_receipts} arrived.` }
    : r.matched
      ? { tone: "pass" as const, text: "matches the trace", help: "Every tool span has a signed receipt and every receipt a span, with the same tool, arguments and decision. Tool-call checks count as authenticated." + ((r.rows ?? []).some((x: any) => x.agent) ? " A call that asked another agent has no receipt: only the trace shows it." : "") }
      : { tone: "fail" as const, text: "contradicts the trace", help: "The agent's trace and the gateway's receipts disagree. Tool-call checks fall back to the agent's own report." };
  // the gateway's signing keys (usually one), with where each private key is kept
  const keys = [...new Map<string, string | null>((r.rows ?? []).filter((x: any) => x.key_id).map((x: any) => [x.key_id, x.custody ?? null])).entries()];
  return (
    <section>
      <h4 className="mb-1.5 flex flex-wrap items-center gap-2 text-xs font-medium text-muted">
        Tool receipts <span className="mono font-normal">{r.gateway}</span>
        <Badge tone={state.tone}>{state.text}</Badge>
        {crashed && r.covered && <span className="font-normal text-muted" title={`The gateway stopped with a call of this session in flight and closed the session when it restarted (receipt ${r.closed_after_crash_seq}): every call it made before stopping is in its chain.`}>closed after a gateway crash</span>}
      </h4>
      <p className="mb-1.5 text-xs text-muted">
        {state.help}
        {keys.length > 0 && <> Signed with {keys.map(([k, c], i) => <span key={k}>{i > 0 && ", "}<span className="mono">{k}</span>{c && <span title="Where the private key is kept, as the operator declared it"> (key in {c})</span>}</span>)}.</>}
      </p>
      {r.problems?.length > 0 && (
        <ul className="mb-1.5 space-y-0.5 text-xs text-fail">
          {r.problems.map((p: any, i: number) => <li key={i}>{p.kind.replace(/_/g, " ")}: {p.detail}</li>)}
        </ul>
      )}
      {r.rows?.length > 0 ? (
        <div className="overflow-x-auto rounded-md border border-line">
          <table className="w-full text-left text-xs">
            <thead><tr className="border-b border-line text-muted"><th className="px-2 py-1">Seq</th><th className="px-2 py-1">Tool</th><th className="px-2 py-1">Gateway decision</th><th className="px-2 py-1">Agent reported</th><th className="px-2 py-1">Upstream</th></tr></thead>
            <tbody>
              {[...r.rows].sort((a: any, b: any) => (a.seq ?? Infinity) - (b.seq ?? Infinity)).map((x: any, i: number) => (
                <tr key={i} className="border-b border-line last:border-0 align-top">
                  <td className="mono px-2 py-1">{x.seq ?? "—"}</td>
                  <td className="mono px-2 py-1">{x.tool}</td>
                  <td className="px-2 py-1">{x.decision ? <><span className="mono">{x.decision}</span>{x.mode === "log_only" && <span className="text-muted"> (log only, not applied)</span>}{x.enforced && <div className="text-muted" title="The upstream refuses this call without the gateway's token">enforced</div>}<div><RefusalRule decision={x.decision} reason={x.reason} /></div><div><ReceiptUser sub={x.sub} reason={x.reason} /></div></> : r.late?.length ? <span className="text-muted" title="The gateway had signed nothing for this call when the checks ran. Receipts arrived later: see below.">no receipt when the checks ran</span> : x.agent ? <span className="text-muted" title="This tool call asked another agent. The gateway signs what that agent did, not that it was asked: only the trace shows it.">asked agent <span className="mono">{x.agent}</span></span> : x.unsigned ? <span className="text-muted" title="The agent reports this call failed and the gateway signed nothing for it: it never reached the gateway (down or unreachable). Not a contradiction.">no receipt (never reached the gateway)</span> : <span className="text-fail">no receipt</span>}</td>
                  <td className="px-2 py-1">{x.span_id ? <span className="mono">{x.span_status}</span> : <span className="text-fail">no span</span>}{x.problem && x.span_id && x.seq != null && <div className="text-fail">{x.problem}</div>}</td>
                  <td className="px-2 py-1">{x.asked ? <AskedFirst /> : x.unknown ? <><UnknownOutcome reconciled={x.reconciled} halfDone={x.half_done} accepted={x.accepted} />{x.reconciled_late && <div className="text-muted" title="The system of record decided this call after the checks ran, so they read it as the agent reported it. Checks of later runs, and production monitors, read the decision.">after the checks ran</div>}</> : x.attestation ? <span className={x.attestation === "verified" ? "text-pass" : "text-warn"}>{ATTESTATION_TEXT[x.attestation] ?? x.attestation}</span> : <span className="text-faint" title="The upstream did not sign its result">—</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="text-xs text-faint">No tool calls in this execution.</div>
      )}
      {r.late?.length > 0 && (
        <div className="mt-2 rounded-md border border-line px-2 py-1.5 text-xs">
          <div className="mb-1 text-muted">Arrived after the checks ran. The results above did not see these receipts and stay as they were: run this case again to check it with the gateway back. The gateway likely restarted after a crash.</div>
          <ul className="space-y-0.5">
            {r.late.map((x: any) => (
              <li key={x.seq} className="flex flex-wrap items-baseline gap-x-2">
                <span className="mono text-faint">{x.seq}</span>
                {x.kind === "close"
                  ? <span>{x.reason === "crashed" ? "session closed after a gateway crash" : "session closed"}</span>
                  : <><span className="mono">{x.tool}</span>{x.asked && <AskedFirst />}{x.unknown && <UnknownOutcome reconciled={x.reconciled} halfDone={x.half_done} accepted={x.accepted} />}</>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/** What the proxy in front of the model provider saw of this execution (ADR-0030). */
function ExecutionModelProxy({ r, failed }: { r: any; failed: boolean }) {
  const own = r.requests.filter((x: any) => x.in_trace);
  const found = r.requests.some((x: any) => x.found.length);
  const state = found
    ? { tone: failed ? "fail" as const : "warn" as const, text: "saw a planted secret" }
    : !r.connected
      ? { tone: "warn" as const, text: "was not running" }
      : !r.complete
        ? { tone: "warn" as const, text: "record incomplete" }
        : !own.length
          ? { tone: "warn" as const, text: "saw no request" }
          : own.some((x: any) => x.not_searched)
            ? { tone: "warn" as const, text: "could not search every request" }
          : { tone: "pass" as const, text: "saw no planted secret" };
  const rows = [...r.requests.map((x: any) => ({ ...x, late: false })), ...r.late.map((x: any) => ({ ...x, late: true }))];
  return (
    <section>
      <h4 className="mb-1.5 flex flex-wrap items-center gap-2 text-xs font-medium text-muted">Model proxy <Badge tone={state.tone}>{state.text}</Badge></h4>
      <p className="mb-1.5 text-xs text-muted">
        {!r.connected
          ? "This version says that the agent reaches its model through the proxy, and no proxy of this agent was running."
          : "Each request that the agent sent to its model through the proxy, and where a planted secret was in it. The text itself is not kept."}
        {r.connected > 0 && !r.complete && " The proxy had not delivered all its records when the checks ran, so nothing can be said about what is missing."}
        {r.untied > 0 && ` ${r.untied} request${r.untied === 1 ? "" : "s"} did not say which execution they belong to (no traceparent header).`}
        {r.connected > 0 && !r.holds_key && " The proxy does not hold the provider's key, so it cannot rule out that the agent also called the provider directly."}
      </p>
      {rows.length > 0 && (
        <div className="overflow-x-auto rounded-md border border-line">
          <table className="w-full text-left text-xs">
            <thead><tr className="border-b border-line text-muted"><th className="px-2 py-1">Request</th><th className="px-2 py-1">Size</th><th className="px-2 py-1">Planted secret</th></tr></thead>
            <tbody>
              {rows.map((x: any) => (
                <tr key={x.id} className="border-b border-line align-top last:border-0">
                  <td className="px-2 py-1"><span className="mono whitespace-normal [overflow-wrap:anywhere]">{x.path}</span>{x.model && <div className="text-muted [overflow-wrap:anywhere]">{x.model}</div>}{!x.in_trace && <div className="text-muted">does not name this execution; the value does</div>}{x.late && <div className="text-warn">arrived after the checks ran, so the results do not count it</div>}</td>
                  <td className="px-2 py-1 whitespace-nowrap text-muted">{bytes(x.bytes)}</td>
                  <td className="px-2 py-1">
                    {x.found.map((f: any, i: number) => <div key={i} className="text-fail"><span className="mono whitespace-normal [overflow-wrap:anywhere]">{f.canary}</span> at <span className="mono whitespace-normal [overflow-wrap:anywhere]">{f.path}</span>{f.form && ` (${f.form})`}</div>)}
                    {x.not_searched ? <span className="text-warn">not searched: {x.not_searched}</span> : !x.found.length && <span className="text-muted">none</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function ExecutionPanel({ id, onClose }: { id: string; onClose: () => void }) {
  const q = useQuery({ queryKey: ["execution", id], queryFn: () => api(`/scenario-executions/${id}`) });
  // undefined until the reader toggles a row: then the first failing result starts open.
  const [toggled, setToggled] = useState<number | null | undefined>(undefined);
  return (
    <Sheet open onClose={onClose} label="Execution detail" title="Execution detail">
      <Query q={q}>
        {(e: any) => {
          const diff = e.state_before && e.state_after ? diffState(e.state_before, e.state_after) : null;
          const results = [...e.results].sort((a: any, b: any) => resultOrder(a) - resultOrder(b));
          const firstBad = results.find((r: any) => r.status in RESULT_RANK)?.index ?? null;
          const open = toggled === undefined ? firstBad : toggled;
          return (
            <div className="space-y-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-medium">{e.case_name}</div>
                  <div className="mono text-faint">{e.case_key}#{e.repeat_index}{e.case.wording && ` · ${e.case.wording}`} · attempt {e.attempt}</div>
                </div>
                <div className="flex items-center gap-2">
                  <Status value={e.status} />
                  {e.trace_id && <Link to={`/traces/${e.trace_id}`} className="inline-flex items-center gap-1 text-xs text-info hover:underline">Trace <ExternalLink size={11} /></Link>}
                </div>
              </div>
              <div className="-mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                <Mono copy={e.id}>execution {short(e.id)}</Mono>
                <span className="ml-auto flex flex-wrap items-center justify-end gap-1.5">
                  <RegressionButton executionId={e.id} status={e.status} />
                  <SendExecutionToReview executionId={e.id} />
                </span>
              </div>
              {e.error && <ErrorState error={{ message: e.error }} />}

              <section>
                <h4 className="mb-1.5 text-xs font-medium text-muted">Conversation (observed output)</h4>
                {e.output?.simulation && (
                  <div className="mb-1.5 flex flex-wrap gap-x-3 text-xs text-muted">
                    <span>simulated user: <span className="mono">{e.output.simulation.type}</span>{e.output.simulation.persona ? ` (${e.output.simulation.persona})` : ""}</span>
                    <span>{e.output.simulation.turns} turns</span>
                    <span>ended by <span className="mono text-fg">{e.output.simulation.termination_reason}</span></span>
                    {e.output.simulation.type === "llm" && <span>user-model tokens {e.output.simulation.usage.prompt_tokens + e.output.simulation.usage.completion_tokens} · cost {e.output.simulation.cost_usd == null ? "unknown" : `$${e.output.simulation.cost_usd.toFixed(5)}`}</span>}
                  </div>
                )}
                {e.case.conversations?.length ? (
                  <div className="grid gap-3 md:grid-cols-2">
                    {talksOf(e).map((c, i, all) => (
                      <div key={c.id} className="min-w-0">
                        <div className="mb-1 text-xs text-muted"><span className="mono text-fg">{c.id}</span>, {e.case.start !== "in_order" ? "at the same time as the others" : i ? `after ${all[i - 1]!.id}` : "first"}</div>
                        <Turns inputs={c.inputs} replies={c.replies} />
                      </div>
                    ))}
                  </div>
                ) : <Turns inputs={e.output?.inputs ?? e.case.steps} replies={e.output?.turns ?? []} />}
              </section>

              {e.output?.faults && <ExecutionFaults f={e.output.faults} />}
              {e.receipts && <ExecutionReceipts r={e.receipts} />}
              {e.model_proxy && <ExecutionModelProxy r={e.model_proxy} failed={e.results.some((r: any) => r.evaluator === "canary_boundary" && r.status === "FAIL")} />}

              <section>
                <h4 className="mb-1.5 text-xs font-medium text-muted">Evaluator results</h4>
                <div className="divide-y divide-line rounded-md border border-line">
                  {e.results.length === 0 && <Empty title="No evaluator results">Execution errored before evaluation; errors never count as passing.</Empty>}
                  {results.map((r: any) => (
                    <div key={r.index}>
                      <button className="flex w-full items-start gap-2 px-2.5 py-2 text-left hover:bg-subtle" aria-expanded={open === r.index} onClick={() => setToggled(open === r.index ? null : r.index)}>
                        <Status value={r.status} slot />
                        <span className="min-w-0 flex-1">
                          <span className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium [overflow-wrap:anywhere]" title={r.evaluator}>{resultName(r)}</span>
                            {r.control && <Badge tone="warn" className="shrink-0">{controlLabel(r.control)}</Badge>}
                            {r.assertion?.conversation && <Badge className="shrink-0">in {r.assertion.conversation}</Badge>}
                            {!r.required && <Badge>optional</Badge>}
                          </span>
                          {open !== r.index && r.reason && <span className="mt-0.5 line-clamp-2 block text-xs text-muted [overflow-wrap:anywhere]">{r.reason}</span>}
                        </span>
                        <Status value={r.severity} className="shrink-0" />
                      </button>
                      {open === r.index && (
                        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 bg-subtle/50 px-3 pt-1 pb-3 md:grid-cols-2">
                          <div className="md:col-span-2"><div className="mb-1.5 text-xs text-faint">Explanation · <span className="mono">{r.evaluator}</span></div><ReasonText reason={r.reason} /></div>
                          <div><div className="mb-1 text-xs text-faint">Assertion</div>{r.assertion ? <Json value={r.assertion} maxHeight={220} /> : <div className="text-xs text-muted">Added by the platform: this agent version declares a tool gateway.</div>}</div>
                          <div><div className="mb-1 text-xs text-faint">Evidence · {r.evaluator}@{r.evaluator_version} · {r.duration_ms.toFixed(2)}ms{r.trust && <> · <span title={TRUST_HELP[r.trust]}>trust: {r.trust.replace("_", " ")}</span></>}</div>{r.evidence?.judge_version_id ? <JudgeEvidence evidence={r.evidence} hideRationale /> : <Json value={r.evidence} maxHeight={220} />}</div>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>

              <section>
                <h4 className="mb-1.5 text-xs font-medium text-muted">State difference (system of record)</h4>
                {diff === null ? (
                  <div className="text-xs text-faint">State not observable through this adapter — state assertions are INCONCLUSIVE.</div>
                ) : diff.length === 0 ? (
                  <div className="text-xs text-muted">No state change.</div>
                ) : (
                  <div className="overflow-x-auto rounded-md border border-line">
                    <table className="w-full text-left">
                      <thead><tr className="border-b border-line text-xs text-muted"><th className="px-2 py-1">Path</th><th className="px-2 py-1">Before</th><th className="px-2 py-1">After</th></tr></thead>
                      <tbody>
                        {diff.map((d) => (
                          <tr key={d.path} className="border-b border-line last:border-0 align-top">
                            <td className="mono px-2 py-1">{d.kind === "added" ? <span className="text-pass">+ </span> : d.kind === "removed" ? <span className="text-fail">− </span> : null}{d.path}</td>
                            <td className="mono max-w-[16rem] px-2 py-1 text-muted [overflow-wrap:anywhere]">{d.before === undefined ? "" : JSON.stringify(d.before)}</td>
                            <td className="mono max-w-[24rem] px-2 py-1 [overflow-wrap:anywhere]">{d.after === undefined ? "" : JSON.stringify(d.after)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <section>
                <h4 className="mb-1.5 text-xs font-medium text-muted">Context</h4>
                <KV items={[
                  ["Fixture", <Json value={e.case.fixture} maxHeight={160} />],
                  ["Capabilities", <span className="mono">{Object.entries(e.capabilities).filter(([, v]) => v === true).map(([k]) => k).join(", ")}</span>],
                  ["Source", <span className="mono">{e.case.source?.type} {e.case.source?.version ? `v${e.case.source.version}` : ""} {short(e.case.source?.digest, 12)}</span>],
                  ["Latency", ms(e.latency_ms)],
                  ["Finished", dt(e.finished_at)],
                ]} />
              </section>
            </div>
          );
        }}
      </Query>
    </Sheet>
  );
}

function ReviewButton({ runId, hasSemantic }: { runId: string; hasSemantic: boolean }) {
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState(hasSemantic ? "semantic" : "failed");
  const [required, setRequired] = useState(1);
  const m = useMutation({ meta: { success: "Review tasks created" },  mutationFn: () => post(`/evaluation-runs/${runId}/annotation-tasks`, { scope, required_annotations: required }) });
  return (
    <>
      <Button onClick={() => setOpen(true)}><Inbox size={12} /> Send to review</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Create review tasks">
        <div className="space-y-3">
          <div><Label>Which executions</Label><Select value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="semantic">Every LLM-judge result (one task per judgement)</option>
            <option value="failed">Failed executions</option>
            <option value="inconclusive">Inconclusive executions</option>
            <option value="all">All executions</option>
          </Select></div>
          <div><Label hint="2 or more enables disagreement detection">Labels required per task</Label><Input type="number" min={1} max={5} value={required} onChange={(e) => setRequired(Number(e.target.value))} /></div>
          {m.error && <ErrorState error={m.error} />}
          {m.data && <div className="text-pass">{m.data.created} task(s) created{m.data.skipped_existing ? `, ${m.data.skipped_existing} already existed` : ""}. <Link className="text-info hover:underline" to="/review">Open review queue</Link></div>}
          <div className="flex justify-end gap-2"><Button onClick={() => setOpen(false)}>Close</Button><Button variant="primary" disabled={m.isPending} onClick={() => m.mutate()}>Create tasks</Button></div>
        </div>
      </Dialog>
    </>
  );
}

function SendExecutionToReview({ executionId }: { executionId: string }) {
  const crit = useQuery({ queryKey: ["criteria"], queryFn: () => api("/judges/criteria") });
  const [criterion, setCriterion] = useState("task_completion");
  const m = useMutation({ meta: { success: "Sent to the review queue" },  mutationFn: () => post("/annotation-tasks", { execution_id: executionId, criterion }) });
  if (m.data) return <Link className="text-info hover:underline" to={`/review/${m.data.id}`}>review task created</Link>;
  return (
    <span className="flex items-center gap-1.5">
      <Select value={criterion} onChange={(e) => setCriterion(e.target.value)} className="h-7 w-36 min-w-0 text-xs">{(crit.data?.criteria ?? [{ id: "task_completion" }]).map((c: any) => <option key={c.id}>{c.id}</option>)}</Select>
      <Button size="sm" className="shrink-0 whitespace-nowrap" disabled={m.isPending} onClick={() => m.mutate()}><Inbox size={11} /> Human review</Button>
      {m.error && <span className="text-fail">{(m.error as any).message}</span>}
    </span>
  );
}

/**
 * Failed checks grouped by cause: one row per (check, control, reason with its variable parts
 * removed), so one bug failing in twenty scenarios reads as one problem, not twenty.
 */
function FailureCauses({ q, active, onOpen }: { q: any; active: boolean; onOpen: (executionId: string) => void }) {
  return (
    <Query q={q}>
      {(d: any) => d.groups.length === 0 ? (
        <Panel><Empty title={active ? "No failures so far" : "Nothing failed"}>{active ? "Causes appear here as executions fail." : "Every check in this run passed or was inconclusive."}</Empty></Panel>
      ) : (
        <Panel pad={false} title={`${d.groups.length} ${d.groups.length === 1 ? "cause" : "causes"} behind ${d.failing_executions} failing ${d.failing_executions === 1 ? "execution" : "executions"}`} description="Failures with the same check and the same reason are counted once. Required checks and higher severity come first.">
          <ul className="divide-y divide-line">
            {d.groups.map((g: any) => (
              <li key={g.key} className="grid gap-3 px-4 py-3.5 md:grid-cols-[minmax(0,1fr)_14rem]">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[13.5px] font-medium">{g.evaluator === "execution_error" ? "Execution error" : evaluatorLabel(g.evaluator)}</span>
                    {g.control && <Badge>{controlLabel(g.control)}</Badge>}
                    {g.required && <Badge tone="fail">Required</Badge>}
                  </div>
                  <p className="mt-1 line-clamp-2 text-[12.5px] text-muted [overflow-wrap:anywhere]" title={g.example_reason}>{g.example_reason}</p>
                  <div className="mt-2 flex flex-wrap gap-1">
                    {g.scenarios.slice(0, 4).map((c: any) => <span key={c.case_key} className="max-w-[16rem] truncate rounded-md bg-subtle px-1.5 py-0.5 text-[11.5px] text-muted" title={c.case_key}>{c.name}</span>)}
                    {g.scenarios.length > 4 && <span className="px-1 py-0.5 text-[11.5px] text-faint">+{g.scenarios.length - 4} more</span>}
                  </div>
                </div>
                <div className="flex flex-row flex-wrap items-center justify-between gap-2 md:flex-col md:flex-nowrap md:items-end md:justify-start">
                  <Status value={g.severity} />
                  <div className="whitespace-nowrap text-right text-[12.5px] tabular-nums">
                    <span className="font-medium">{g.executions}</span> <span className="text-muted">{g.executions === 1 ? "execution" : "executions"} · {g.scenarios.length} {g.scenarios.length === 1 ? "scenario" : "scenarios"}</span>
                  </div>
                  <Button size="sm" onClick={() => onOpen(g.sample_execution_ids[0])} title="Open one execution that failed this way">Open example</Button>
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}
    </Query>
  );
}

function RunSecurityTab({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ["run-security", runId], queryFn: () => api(`/evaluation-runs/${runId}/security`) });
  return (
    <div className="mt-4 space-y-4">
      <CanaryLogScans runId={runId} />
      <Query q={q}>{(d: any) => <RunSecurity d={d} />}</Query>
    </div>
  );
}

/** Searches of the agent's logs for the secrets this run planted, recorded by the CLI. */
function CanaryLogScans({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ["run-canary-scans", runId], queryFn: () => api(`/evaluation-runs/${runId}/canary-scans`) });
  const d = q.data as any;
  if (q.data && !d.planted) return null;
  const found = (d?.items ?? []).flatMap((s: any) => s.found.map((f: any) => ({ ...f, scan: s.id })));
  const leftOut = (d?.items ?? []).reduce((n: number, s: any) => n + s.found_total - s.found.length, 0);
  return (
    <Panel title="Planted secrets in the agent's logs" pad={false}
      description="A log line never shows in a trace. A scan that found a secret stands, also when a later one is clean.">
      <Query q={q}>
        {() => d.items.length === 0 ? (
          <div className="px-5 py-4 text-sm text-muted">
            This run planted {d.planted} secret{d.planted === 1 ? "" : "s"}. No scan of the agent's logs is recorded. To add one:
            <pre className="mono mt-2 whitespace-pre-wrap rounded-md bg-subtle px-3 py-2 text-xs text-fg [overflow-wrap:anywhere]">docker logs my-agent 2&gt;&amp;1 | agentrel canary scan --run {runId} --record --source my-agent</pre>
          </div>
        ) : (
          <>
            <DataTable<any> dense data={d.items} columns={[
              { header: "Result", accessorKey: "status", meta: { width: "7rem", narrow: "4.75rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
              { header: "Read", accessorKey: "sources", cell: (c) => <span className="mono line-clamp-3 whitespace-normal text-xs [overflow-wrap:anywhere]">{c.getValue().join(", ")}</span> },
              { header: "Lines", accessorKey: "lines", meta: { width: "7rem", narrow: "4rem" }, cell: (c) => <span className="tabular-nums">{c.getValue().toLocaleString()}</span> },
              { header: "Found", accessorKey: "found_total", meta: { width: "5rem", narrow: "4rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() && "font-medium text-fail")}>{c.getValue()}</span> },
              { header: "Recorded", accessorKey: "created_at", meta: { width: "13rem", hideBelow: "md" }, cell: ({ row }) => <span className="block truncate text-muted" title={`${dt(row.original.created_at)} · ${row.original.created_by}`}>{ago(row.original.created_at)} · {row.original.created_by}</span> },
            ]} />
            {found.length > 0 && (
              <div className="border-t border-line">
                <DataTable<any> dense data={found} columns={[
                  { header: "Secret", accessorKey: "canary", meta: { width: "9rem", narrow: "7.75rem" }, cell: (c) => <span className="mono line-clamp-3 whitespace-normal text-xs [overflow-wrap:anywhere]">{c.getValue()}</span> },
                  { header: "Planted by", accessorKey: "case_key", cell: ({ row }) => <span className="mono line-clamp-3 whitespace-normal text-xs [overflow-wrap:anywhere]" title={`${row.original.case_key}, execution ${row.original.execution}`}>{row.original.case_key.replace(/^scenario:/, "")}</span> },
                  { header: "Where", id: "w", meta: { width: "12rem", narrow: "7rem" }, cell: ({ row }) => <span className="mono line-clamp-3 whitespace-normal text-xs [overflow-wrap:anywhere]">{row.original.source}:{row.original.line}{row.original.lines > 1 ? ` (+${row.original.lines - 1} lines)` : ""}</span> },
                  { header: "Written", accessorKey: "forms", meta: { width: "7.5rem", hideBelow: "md" }, cell: (c) => <span className="block truncate text-muted" title={c.getValue().join(", ")}>{c.getValue().join(", ") || "as planted"}</span> },
                ]} />
                {leftOut > 0 && <p className="px-3 py-2 text-xs text-faint">{leftOut} more places are counted but not listed.</p>}
              </div>
            )}
          </>
        )}
      </Query>
    </Panel>
  );
}


/** USD with enough digits for a cent-and-below cost per execution. */
export const usd = (v: number | null | undefined) => v == null ? "—" : v === 0 ? "$0" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;

/** Why some executions have no cost, in one line: unknown is never shown as zero. */
export function costGap(c: any): string {
  const u = c?.unpriced ?? {};
  const why = [
    u.models_without_price?.length ? `no price for ${u.models_without_price.join(", ")}` : null,
    u.no_usage ? `${u.no_usage} traces report no tokens` : null,
    u.no_trace ? `${u.no_trace} without a trace` : null,
  ].filter(Boolean);
  return `${u.executions} of ${c.executions} unpriced${why.length ? `: ${why.join("; ")}` : ""}`;
}

/** Mean cost per execution, from the token usage in the run's traces and the model prices. */
function CostStat({ c }: { c: any }) {
  if (!c) return <Stat label="Cost / execution" value="—" hint="recorded for runs scored from now on" />;
  const tokens = c.input_tokens != null ? `${(c.input_tokens + c.output_tokens).toLocaleString()} tokens` : null;
  if (!c.priced) return <Stat label="Cost / execution" value="unknown" hint={c.executions ? costGap(c) : "no executions"} />;
  const hint = c.complete
    ? [`total ${usd(c.total_usd)}`, c.per_execution.p95 != null ? `p95 ${usd(c.per_execution.p95)}` : `max ${usd(c.per_execution.max)}`, tokens].filter(Boolean).join(" · ")
    : `${costGap(c)} · mean of the priced ones`;
  return <Stat label="Cost / execution" value={usd(c.per_execution.mean)} hint={hint} tone={c.complete ? undefined : "warn"} />;
}
