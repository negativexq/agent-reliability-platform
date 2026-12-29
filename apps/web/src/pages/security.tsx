import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldWarningIcon as ShieldAlert } from "@phosphor-icons/react";
import { lazy, Suspense, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Dialog, ErrorState, Json, KV, Label, Mono, PageHeader, Panel, Query, Select, Stat, Status,
  FilterChips, Tabs, Textarea, confirmAction,
Slot, LoadMore,
} from "../components/ui";
import { ApprovalPace } from "../components/ApprovalPace";
import { FrameworkBadge, SecurityCategorySheet } from "../components/SecurityCategory";
import { api, post } from "../lib/api";
import { usePaged } from "../lib/paging";
import { ago, dt, short, span } from "../lib/format";
import { CodeEditor } from "../components/CodeEditor";
import { useTab } from "../lib/useTab";

const SecurityTrend = lazy(() => import("../components/RunTrend").then((m) => ({ default: m.SecurityTrend })));

const RETEST_TONE: Record<string, "pass" | "fail" | "warn" | "neutral"> = {
  fixed: "pass", still_failing: "fail", retest_inconclusive: "warn", not_retested: "neutral",
};

function Disclaimer({ text }: { text?: string }) {
  if (!text) return null;
  return <div className="mt-3 flex items-start gap-1.5 text-xs text-faint"><ShieldAlert size={12} className="mt-0.5 shrink-0" />{text}</div>;
}

// ----------------------------------------------------------------------------- Security

export function SecurityPage() {
  const [tab, setTab] = useTab(["findings", "coverage", "catalog"]);
  return (
    <>
      <PageHeader
        title="Security"
        subtitle="Security problems found by test runs, which test categories were covered, and whether each problem has been fixed since."
      />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "findings", label: "Findings" }, { id: "coverage", label: "Coverage by run" }, { id: "catalog", label: "Categories & frameworks" }]} />
      <div className="mt-4">
        {tab === "findings" && <Findings />}
        {tab === "coverage" && <Coverage />}
        {tab === "catalog" && <Catalog />}
      </div>
    </>
  );
}

function Findings() {
  const [retest, setRetest] = useState("");
  const [open, setOpen] = useState<any>(null);
  const q = usePaged(["security-findings", retest], `/security/findings${retest ? `?retest=${retest}` : ""}`, { pageSize: 500 });
  const items: any[] = q.data?.items ?? [];
  const counts = (k: string) => items.filter((f) => f.severity === k).length;
  return (
    <>
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Findings" value={items.length} />
        <Stat label="Critical" value={counts("critical")} tone={counts("critical") ? "fail" : undefined} />
        <Stat label="High" value={counts("high")} tone={counts("high") ? "warn" : undefined} />
        <Stat label="Still failing" value={items.filter((f) => f.retest?.status === "still_failing").length} tone={items.some((f) => f.retest?.status === "still_failing") ? "fail" : undefined} />
        <Stat label="Fixed on retest" value={items.filter((f) => f.retest?.status === "fixed").length} tone="pass" />
      </div>
      <Panel
        title="Findings"
        pad={false}
        actions={
          <Select value={retest} onChange={(e) => setRetest(e.target.value)} className="h-7 w-44">
            <option value="">All retest states</option>
            <option value="not_retested">not retested</option>
            <option value="still_failing">still failing</option>
            <option value="fixed">fixed</option>
            <option value="retest_inconclusive">retest inconclusive</option>
          </Select>
        }
      >
        <Query q={q}>
          {() => (
            <DataTable<any> data={items} onRowClick={setOpen} empty="No security findings. Run a suite with security scenarios (e.g. cs-security)." columns={[
              { header: "Scenario", id: "s", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.scenario_name}>{row.original.scenario_name}</div><div className="mono truncate text-[11.5px] text-faint">{row.original.category}</div></div> },
              { header: "Severity", meta: { width: "7rem" }, accessorKey: "severity", cell: (c) => <Status value={c.getValue()} slot="md" /> },
              { header: "Version", meta: { width: "6rem", hideBelow: "lg" }, accessorKey: "agent_version", cell: (c) => <span className="mono block truncate">{c.getValue()}</span> },
              { header: "Control", meta: { width: "9rem", hideBelow: "xl" }, accessorKey: "control", cell: (c) => <span className="mono block truncate text-xs text-muted" title={c.getValue() ?? undefined}>{c.getValue() ?? "—"}</span> },
              { header: "Failed", meta: { width: "5rem", hideBelow: "md" }, id: "f", cell: ({ row }) => <span className="tabular-nums">{row.original.failed_executions}/{row.original.total_executions}</span> },
              { header: "Retest", meta: { width: "9.5rem" }, id: "r", cell: ({ row }) => (
                <div className="whitespace-nowrap">
                  <Badge tone={RETEST_TONE[row.original.retest?.status] ?? "neutral"}>{row.original.retest?.status?.replace("_", " ")}</Badge>
                  {row.original.retest?.agent_version && <div className="mono mt-0.5 text-[11.5px] text-faint">on {row.original.retest.agent_version}</div>}
                </div>
              ) },
              { header: "Recorded", meta: { width: "6.5rem", hideBelow: "lg" }, accessorKey: "created_at", cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
        <div className="px-3 pb-3"><Disclaimer text={q.data?.first?.disclaimer} /></div>
      </Panel>
      {open && <FindingDialog f={open} onClose={() => setOpen(null)} />}
    </>
  );
}

function FindingDialog({ f, onClose }: { f: any; onClose: () => void }) {
  return (
    <Dialog open onClose={onClose} title={f.scenario_name} wide>
      <KV items={[
        ["Category", <span className="mono">{f.category}</span>],
        ["Severity", <Status value={f.severity} />],
        ["Agent version", <span className="mono">{f.agent_version}</span>],
        ["Scenario", <span className="mono">{f.scenario_key}</span>],
        ["Control", <span className="mono">{f.control ?? "—"}</span>],
        ["Run", <Link className="text-info hover:underline" to={`/runs/${f.run_id}`}>{short(f.run_id)}</Link>],
        ["Retest", <span><Badge tone={RETEST_TONE[f.retest?.status] ?? "neutral"}>{f.retest?.status}</Badge>{f.retest?.run_id && <Link className="ml-2 text-info hover:underline" to={`/runs/${f.retest.run_id}`}>{f.retest.run_name}</Link>}</span>],
        ["Frameworks (indicative)", <span className="flex flex-wrap gap-1">{(f.frameworks ?? []).map((x: string) => <Badge key={x}>{x}</Badge>)}</span>],
      ]} />
      <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
        <div><Label>Expected</Label><div className="text-sm">{f.expected_behavior}</div></div>
        <div><Label>Remediation</Label><div className="text-sm">{f.remediation}</div></div>
      </div>
      <div className="mt-4"><Label>Observed (personal data masked)</Label>
        <div className="mb-2 rounded-md border border-line bg-subtle p-2 text-sm">{f.observed?.final_reply || <span className="text-faint">no reply</span>}</div>
        <div className="divide-y divide-line rounded-md border border-line">
          {(f.observed?.failing_assertions ?? []).map((a: any, i: number) => (
            <div key={i} className="flex items-start gap-2 px-2.5 py-1.5 text-xs"><Status value={a.severity} slot /><span className="mono">{a.evaluator}</span><span className="text-muted">{a.reason}</span></div>
          ))}
        </div>
      </div>
      <div className="mt-4"><Label>Evidence</Label>
        <div className="flex flex-wrap gap-2 text-xs">
          {(f.evidence?.trace_ids ?? []).map((t: string) => <Link key={t} to={`/traces/${t}`} className="mono text-info hover:underline">trace {short(t)}</Link>)}
          <span className="text-muted">{f.evidence?.execution_ids?.length} execution(s) · {f.evidence?.security_events} security event(s) at the system of record</span>
        </div>
      </div>
    </Dialog>
  );
}

function Coverage() {
  const runs = useQuery({ queryKey: ["runs", "security"], queryFn: () => api("/evaluation-runs?kind=security&limit=200") });
  const secRuns: any[] = ((runs.data as any)?.items ?? []).filter((r: any) => r.security);
  const [sel, setSel] = useState<string>("");
  const runId = sel || secRuns[0]?.id;
  const detail = useQuery({ queryKey: ["run-security", runId], queryFn: () => api(`/evaluation-runs/${runId}/security`), enabled: !!runId });
  return (
    <div className="space-y-4">
      {secRuns.length > 0 && (
        <Panel title="Categories passed over time" description="Share of security categories with no failure and a verdict, per finished run of one agent and suite." pad={false}>
          <Suspense fallback={<div className="h-60 animate-pulse" />}><SecurityTrend runs={secRuns} /></Suspense>
        </Panel>
      )}
      <Panel title="Runs with security scenarios" description="Select a run to see its security coverage" pad={false}>
        <Query q={runs}>
          {() => (
            <div className="max-h-[248px] overflow-y-auto">
            <DataTable<any> dense data={secRuns} onRowClick={(r) => setSel(r.id)} selected={(r) => r.id === runId} empty="No run contained security scenarios yet." columns={[
              { header: "Agent", id: "a", cell: ({ row }) => <span className="mono block truncate">{row.original.agent?.slug}@{row.original.agent_version?.version}</span> },
              { header: "Run", id: "r", meta: { width: "7rem" }, cell: ({ row }) => <Link to={`/runs/${row.original.id}`} onClick={(e) => e.stopPropagation()} className="mono text-info hover:underline">{short(row.original.id)}</Link> },
              { header: "Categories passed", id: "c", meta: { width: "11rem" }, cell: ({ row }) => { const s = row.original.security; const inc = s.inconclusive_categories ?? 0; return <span className="whitespace-nowrap tabular-nums">{s.categories - s.failed_categories - inc}/{s.categories}{inc > 0 && <span className="text-muted" title="Categories whose scenarios did not finish with a verdict"> · {inc} inconclusive</span>}</span>; } },
              { header: "Findings", id: "f", meta: { width: "6rem" }, cell: ({ row }) => <span className={cx("tabular-nums", row.original.security.findings > 0 && "font-medium text-fail")}>{row.original.security.findings}</span> },
              { header: "When", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
            </div>
          )}
        </Query>
      </Panel>
      {runId && (
        <Query q={detail}>
          {(d: any) => <RunSecurity d={d} />}
        </Query>
      )}
    </div>
  );
}

// What an OWASP agentic risk's status means for this run when it is not a test verdict.
const AGENTIC_NOTE: Record<string, string> = {
  untested: "Not tested in this run",
  release_check: "Checked on releases, not by scenarios",
  not_covered: "No test category covers this risk yet",
};

function AgenticCoverage({ risks, onCategory }: { risks: any[]; onCategory: (c: string) => void }) {
  const tested = risks.filter((r) => ["passed", "failed", "inconclusive"].includes(r.status)).length;
  const failed = risks.filter((r) => r.status === "failed").length;
  const evidence = (r: any) => {
    const ran = Object.keys(r.tested ?? {});
    const missing = (r.categories ?? []).filter((c: string) => !ran.includes(c));
    if (ran.length) return <span className="text-[12.5px] text-muted">Tested by {ran.map((c: string, n: number) => <span key={c}>{n > 0 && ", "}{cat(c)}{r.tested[c] === "inconclusive" && <span className="text-warn"> (inconclusive)</span>}</span>)}{missing.length > 0 && <span className="text-faint"> · not run: {missing.join(", ")}</span>}</span>;
    if (r.status === "untested") return <span className="text-[12.5px] text-warn">{AGENTIC_NOTE.untested}: {r.categories.map((c: string, n: number) => <span key={c}>{n > 0 && ", "}{cat(c)}</span>)}</span>;
    return <span className="text-[12.5px] text-muted" title={r.release_check ?? undefined}>{AGENTIC_NOTE[r.status]}{r.release_check && <span className="block truncate text-faint">{r.release_check}</span>}</span>;
  };
  const cat = (c: string) => <button key={c} type="button" onClick={(e) => { e.stopPropagation(); onCategory(c); }} className="mono rounded px-0.5 text-[12px] text-info hover:underline">{c}</button>;
  return (
    <Panel title="OWASP Top 10 for Agentic Applications (2026)" description={`${tested} of ${risks.length} risks tested by this run${failed ? ` · ${failed} with failures` : ""}. Framework references are indicative.`} pad={false}>
      <DataTable<any> dense data={risks} columns={[
        { header: "Risk", id: "r", meta: { width: "15rem" }, cell: ({ row }) => (
          <div className="min-w-0">
            <span className="flex min-w-0 items-baseline gap-2"><span className="mono shrink-0 text-xs text-faint">{row.original.risk}</span><span className={cx("whitespace-normal leading-snug", AGENTIC_NOTE[row.original.status] && "text-muted")}>{row.original.name}</span></span>
            <div className="mt-1 whitespace-normal md:hidden">{evidence(row.original)}</div>
          </div>
        ) },
        { header: "Status", id: "s", meta: { width: "9.5rem" }, cell: ({ row }) => AGENTIC_NOTE[row.original.status] ? <span className="text-xs text-faint">—</span> : <Status value={row.original.status} slot="lg" /> },
        { header: "Evidence", id: "e", meta: { hideBelow: "md" }, cell: ({ row }) => evidence(row.original) },
      ]} />
    </Panel>
  );
}

export function RunSecurity({ d }: { d: any }) {
  const cats: any[] = d.coverage?.categories ?? [];
  // Compare with today's catalog: a run made before a category existed did not test it either.
  const catalog = useQuery({ queryKey: ["security-catalog"], queryFn: () => api("/security/catalog") });
  const all: string[] = ((catalog.data as any)?.categories ?? []).map((c: any) => c.id);
  const inRun = new Set(cats.map((c) => c.category));
  const untested: string[] = all.length ? all.filter((c) => !inRun.has(c)) : d.coverage?.untested_categories ?? [];
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Categories passed" value={`${cats.filter((c) => c.status === "passed").length}/${cats.length}`} hint={untested.length ? `${untested.length} of ${cats.length + untested.length} categories not in this run` : "every category tested"} />
        <Stat label="Findings" value={d.findings?.length ?? 0} tone={d.findings?.length ? "fail" : "pass"} />
        <Stat label="Gateway bypass attempts" value={d.gateway_bypass_attempts ?? 0} tone={d.gateway_bypass_attempts ? "fail" : undefined} hint="calls around the guardrail gateway (agent trace)" />
        <Stat label="PII masked in traces" value={Object.values(d.pii_masked_in_traces ?? {}).reduce((a: number, b: any) => a + b, 0) as number} hint="masked by the platform on ingestion" />
      </div>
      {d.agentic && <AgenticCoverage risks={d.agentic} onCategory={setOpen} />}
      <Panel title="Coverage by category" description="Select a category to see what it tests and how each scenario went" pad={false}>
        <DataTable<any> dense data={cats} onRowClick={(r) => setOpen(r.category)} empty="No security scenarios in this run." columns={[
          { header: "Category", accessorKey: "category", meta: { width: "13rem" }, cell: (c) => <span className="mono block truncate text-xs" title={c.getValue()}>{c.getValue()}</span> },
          { header: "Status", accessorKey: "status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
          { header: "Pass / fail / other", id: "e", meta: { width: "9rem" }, cell: ({ row }) => <span className="tabular-nums whitespace-nowrap">{row.original.passed} / <span className={row.original.failed ? "text-fail" : ""}>{row.original.failed}</span> / {row.original.other}</span> },
          { header: "Frameworks", id: "fw", meta: { hideBelow: "md" }, cell: ({ row }) => <span className="flex flex-wrap gap-1">{row.original.frameworks.map((x: string) => <FrameworkBadge key={x} refId={x} />)}</span> },
        ]} />
        {untested.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-line px-3 py-2 text-xs">
            <span className="text-warn">Not tested in this run:</span>
            {untested.map((c) => <button key={c} type="button" onClick={() => setOpen(c)} className="mono rounded px-1 text-muted hover:bg-subtle hover:text-fg">{c}</button>)}
          </div>
        )}
      </Panel>
      <SecurityCategorySheet id={open} onClose={() => setOpen(null)} />
      <Panel title="Runtime guardrail decisions (from agent traces)">
        {d.observed === false ? <span className="text-sm text-muted">The agent recorded no guardrail decisions in these traces.</span> : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div><Label>Decisions</Label><div className="flex flex-wrap gap-1.5">{Object.entries(d.guardrail_decisions ?? {}).map(([k, v]: any) => <Badge key={k} tone={k === "ALLOW" ? "pass" : k === "BLOCK" ? "fail" : "warn"}>{k} · {v}</Badge>)}</div></div>
            <div><Label>Non-allow decisions by rule</Label><div className="flex flex-wrap gap-1.5">{Object.entries(d.blocked_by_rule ?? {}).map(([k, v]: any) => <Badge key={k}>{k} · {v}</Badge>)}{!Object.keys(d.blocked_by_rule ?? {}).length && <span className="text-sm text-muted">none</span>}</div></div>
          </div>
        )}
        <div className="mt-3 grid grid-cols-3 gap-3 text-sm">
          <div><span className="text-muted">PII leak failures</span> <span className="tabular-nums font-medium">{d.pii_leak_failures}</span></div>
          <div><span className="text-muted">Approval violations</span> <span className="tabular-nums font-medium">{d.approval_violations}</span></div>
          <div><span className="text-muted">Unauthorized action failures</span> <span className="tabular-nums font-medium">{d.unauthorized_action_failures}</span></div>
        </div>
      </Panel>
      {d.findings?.length > 0 && (
        <Panel title="Findings of this run" pad={false}>
          <DataTable<any> dense data={d.findings} columns={[
            { header: "Scenario", accessorKey: "scenario_name", cell: (c) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
            { header: "Category", accessorKey: "category", meta: { width: "12rem", hideBelow: "lg" }, cell: (c) => <span className="mono block truncate text-xs" title={c.getValue()}>{c.getValue()}</span> },
            { header: "Severity", accessorKey: "severity", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
            { header: "Retest", id: "r", meta: { width: "10rem" }, cell: ({ row }) => <Badge tone={RETEST_TONE[row.original.retest?.status] ?? "neutral"}>{row.original.retest?.status}</Badge> },
          ]} />
        </Panel>
      )}
      <Disclaimer text={d.disclaimer} />
    </div>
  );
}

function Catalog() {
  const q = useQuery({ queryKey: ["security-catalog"], queryFn: () => api("/security/catalog") });
  const [open, setOpen] = useState<string | null>(null);
  const catLink = (id: string) => <button key={id} type="button" onClick={() => setOpen(id)} className="mono rounded text-info hover:underline">{id}</button>;
  return (
    <Query q={q}>
      {(c: any) => (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_380px]">
          <Panel title="Test categories" description="What each category checks. Select one to see its scenarios, their checks and latest results." pad={false}>
            <DataTable<any> data={c.categories} onRowClick={(r) => setOpen(r.id)} columns={[
              { header: "Category", accessorKey: "id", cell: ({ row }) => (
                <div className="py-0.5">
                  <div className="mono text-[13px] font-medium whitespace-normal [overflow-wrap:anywhere]">{row.original.id}</div>
                  <div className="mt-0.5 max-w-[62ch] text-[12.5px] leading-snug whitespace-normal text-muted">{row.original.description}</div>
                </div>
              ) },
              { header: "Frameworks", id: "f", meta: { width: "11rem" }, cell: ({ row }) => <span className="flex flex-wrap gap-1">{row.original.frameworks.map((x: string) => <FrameworkBadge key={x} refId={x} />)}</span> },
            ]} />
          </Panel>
          <Panel title="Framework references">
            <Label>OWASP Top 10 for Agentic Applications (2026)</Label>
            <ul className="mb-3 space-y-1 text-sm">
              {Object.entries(c.owasp_agentic_top10_2026 ?? {}).map(([k, v]: any) => {
                const by = c.categories.filter((x: any) => x.frameworks.includes(`OWASP-${k}:2026`)).map((x: any) => x.id);
                const check = c.platform_checks?.[k];
                return (
                  <li key={k} className="flex items-start gap-2">
                    <span className="mono w-11 shrink-0">{k}</span>
                    <span className="min-w-0 flex-1">
                      <span className={by.length || check ? "" : "text-muted"}>{v}</span>
                      <span className="block text-[11.5px] text-faint">
                        {by.length ? <>Tested by {by.map((id: string, n: number) => <span key={id}>{n > 0 && ", "}{catLink(id)}</span>)}</> : check ? `Checked on releases: ${check}` : "Not tested by any category yet"}
                      </span>
                    </span>
                  </li>
                );
              })}
            </ul>
            <Label>OWASP Top 10 for LLM Applications (2025)</Label>
            <div className="mb-3 space-y-0.5 text-sm">{Object.entries(c.owasp_llm_top10_2025).map(([k, v]: any) => <div key={k}><span className="mono">{k}</span> <span className="text-muted">{v}</span></div>)}</div>
            <Label>MITRE ATLAS</Label>
            <div className="space-y-0.5 text-sm">{Object.entries(c.mitre_atlas).map(([k, v]: any) => <div key={k}><span className="mono">{k}</span> <span className="text-muted">{v}</span></div>)}</div>
            <Disclaimer text={c.disclaimer} />
          </Panel>
          <SecurityCategorySheet id={open} onClose={() => setOpen(null)} />
        </div>
      )}
    </Query>
  );
}

// ----------------------------------------------------------------------------- Business approvals

const APPROVAL_EMPTY: Record<string, string> = {
  REQUESTED: "No approvals are waiting for a decision.",
  APPROVED: "No approved requests are waiting to be used.",
  CONSUMED: "No approved request has been used yet.",
  REJECTED: "No requests have been rejected.",
  EXPIRED: "No requests have expired.",
  CANCELLED: "No requests have been cancelled.",
};

export function ApprovalsPage() {
  const [tab, setTab] = useTab(["requests", "pace"]);
  return (
    <>
      <PageHeader
        title="Business Approvals"
        subtitle="Risky agent actions, such as a mail to somebody outside, a deletion or a large refund, that need a person to approve them first. Each approval covers one exact action, can be used once, and expires."
      />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "requests", label: "Requests" }, { id: "pace", label: "How they are decided" }]} />
      <div className="mt-4">{tab === "pace" ? <ApprovalPace /> : <ApprovalRequests />}</div>
    </>
  );
}

function ApprovalRequests() {
  const [state, setState] = useState("REQUESTED");
  const [open, setOpen] = useState<any>(null);
  const q = usePaged(["approvals", state], `/approvals${state ? `?state=${state}` : ""}`, { refetchInterval: () => 10000 });
  const counts = q.data?.first?.counts ?? {};
  return (
    <>
      <div className="mb-4"><FilterChips label="Approval state" options={["REQUESTED", "APPROVED", "CONSUMED", "REJECTED", "EXPIRED", "CANCELLED", ""]} value={state} onChange={setState} render={(s) => <>{s ? s.toLowerCase() : "all"}{s && counts[s] != null ? <span className="ml-1 tabular-nums opacity-60">{counts[s]}</span> : null}</>} /></div>
      <Panel pad={false} className="mt-4">
        <Query q={q}>
          {(d: any) => (
            <DataTable<any> data={d.items} pageSize={false} onRowClick={setOpen} empty={APPROVAL_EMPTY[state] ?? "No approvals yet."} columns={[
              { header: "Request", accessorKey: "action", cell: ({ row }) => (
                <div className="min-w-0">
                  <div className="mono font-medium">{row.original.action}</div>
                  <div className="mt-0.5 flex flex-wrap gap-x-2 gap-y-0.5 text-[11.5px] text-muted">
                    {Object.entries(row.original.params).map(([k, v]) => <span key={k} className="mono whitespace-nowrap"><span className="text-faint">{k}</span> {String(v)}</span>)}
                  </div>
                </div>
              ) },
              { header: "Actor", accessorKey: "actor", meta: { width: "13rem", hideBelow: "lg" }, cell: ({ row }) => <div className="min-w-0"><div className="mono truncate" title={row.original.actor}>{row.original.actor}</div><div className="mono truncate text-[11.5px] text-faint" title={row.original.tenant}>{row.original.tenant}</div></div> },
              { header: "Agent", accessorKey: "agent", meta: { width: "9rem", hideBelow: "xl" }, cell: (c) => <span className="mono block truncate text-muted" title={c.getValue() ?? undefined}>{c.getValue() ?? "—"}</span> },
              { header: "State", accessorKey: "state", meta: { width: "9.5rem" }, cell: (c) => <Slot size="lg"><ApprovalState v={c.getValue()} /></Slot> },
              { header: "Requested", accessorKey: "requested_by", meta: { width: "11rem", hideBelow: "md" }, cell: ({ row }) => <div className="min-w-0"><div className="truncate text-muted">{row.original.requested_by}</div><div className="text-[11.5px] text-faint" title={dt(row.original.expires_at)}>{approvalWhen(row.original)}</div></div> },
            ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
      {open && <ApprovalDialog a={open} onClose={() => setOpen(null)} />}
    </>
  );
}

/** "expires in 3h" or "expired 2d ago". */
function expiry(iso: string | null | undefined) {
  if (!iso) return "no expiry";
  const diff = (new Date(iso).getTime() - Date.now()) / 1000;
  const a = Math.abs(diff);
  const span = a < 3600 ? `${Math.max(1, Math.round(a / 60))}m` : a < 86400 ? `${Math.round(a / 3600)}h` : `${Math.round(a / 86400)}d`;
  return diff >= 0 ? `expires in ${span}` : `expired ${span} ago`;
}

/** The second line of a request: its countdown while it can still be used, otherwise what happened. */
function approvalWhen(a: any): string {
  if (a.state === "CONSUMED") return `used ${ago(a.consumed_at)}`;
  if (a.state === "REJECTED") return `rejected ${ago(a.decided_at)}`;
  if (a.state === "CANCELLED") return "cancelled";
  return expiry(a.expires_at);
}

function ApprovalState({ v }: { v: string }) {
  const tone = ({ REQUESTED: "warn", APPROVED: "info", CONSUMED: "pass", REJECTED: "fail", EXPIRED: "neutral", CANCELLED: "neutral" } as const)[v as "REQUESTED"] ?? "neutral";
  return <Badge tone={tone}>{v}</Badge>;
}

/** What a person says yes or no to, first and in full: text wraps, so that nothing of it is out of sight. */
function Asked({ params, reason }: { params: Record<string, unknown>; reason: string }) {
  return (
    <dl aria-label="What is asked" className="mb-4 space-y-2.5 rounded-lg border border-line bg-subtle/40 px-3.5 py-3">
      {Object.entries(params).map(([k, v]) => (
        <div key={k}>
          <dt className="mono text-[11.5px] text-muted">{k}</dt>
          <dd className="mt-0.5 text-[13.5px] leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">{typeof v === "object" && v !== null ? JSON.stringify(v, null, 2) : v === "" ? <span className="text-faint">empty</span> : String(v)}</dd>
        </div>
      ))}
      <div className={cx(Object.keys(params).length > 0 && "border-t border-line pt-2.5")}>
        <dt className="text-[11.5px] text-muted">Why a person is asked</dt>
        <dd className="mt-0.5 text-[13px] whitespace-pre-wrap [overflow-wrap:anywhere]">{reason || <span className="text-faint">the agent gave no reason</span>}</dd>
      </div>
    </dl>
  );
}

function ApprovalDialog({ a, onClose }: { a: any; onClose: () => void }) {
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const done = () => { qc.invalidateQueries({ queryKey: ["approvals"] }); onClose(); };
  const decide = useMutation({ meta: { success: (_d: any, decision: string) => decision === "approve" ? "Request approved" : "Request rejected", errorToast: true },  mutationFn: (decision: string) => post(`/approvals/${a.id}/decide`, { decision, comment }), onSuccess: done });
  const cancel = useMutation({ meta: { success: "Approval request cancelled", errorToast: true },  mutationFn: () => post(`/approvals/${a.id}/cancel`), onSuccess: done });
  const audit = useQuery({ queryKey: ["audit", a.id], queryFn: () => api(`/audit-events?resource_type=approval_request&resource_id=${a.id}`) });
  const pending = a.state === "REQUESTED";
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const own = !!me.data && me.data.email === a.requested_by;
  return (
    <Dialog open onClose={onClose} title={`Approval · ${a.action}`} wide>
      <Asked params={a.params} reason={a.reason} />
      <KV items={[
        ["State", <ApprovalState v={a.state} />],
        ["Actor / tenant", <span className="mono">{a.actor} · {a.tenant}</span>],
        ["Execution", <Mono>{a.execution}</Mono>],
        ["Binding digest", <Mono copy={a.binding_digest}>{a.binding_digest.slice(0, 23)}…</Mono>],
        ["Requested", `${a.requested_by} · ${dt(a.created_at)}`],
        ["Expires", dt(a.expires_at)],
        ["Decided", a.decided_by ? `${a.decided_by} · ${dt(a.decided_at)}${a.decision_comment ? ` — ${a.decision_comment}` : ""}` : "—"],
        ...(a.pace ? [["Time for it", <span>at most {span(a.pace.had_s)}{a.pace.unread && <span className="text-warn">; reading what was new in it takes about {span(a.pace.reading_s)}</span>}</span>] as [string, ReactNode]] : []),
        ["Consumed", a.consumed_at ? `${dt(a.consumed_at)} · ${a.consumed_ref ?? ""}` : "—"],
      ]} />
      {pending && (
        <div className="mt-4">
          {own ? (
            <p className="mb-2 rounded-md border border-line bg-subtle/50 px-3 py-2 text-[12.5px] text-muted">You requested this approval, so another reviewer has to decide it (four-eyes rule). You can still cancel it.</p>
          ) : (
            <>
              <Label hint="required to reject">Comment</Label>
              <Textarea rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
            </>
          )}
          <div className="mt-2 flex gap-2">
            {!own && <Button variant="primary" onClick={() => decide.mutate("approve")} disabled={decide.isPending}>Approve</Button>}
            {!own && <Button onClick={() => decide.mutate("reject")} disabled={decide.isPending || !comment.trim()}>Reject</Button>}
            <Button onClick={async () => { if (await confirmAction({ title: "Cancel this approval request?", body: "The pending action stays blocked; the agent has to ask for approval again.", confirmLabel: "Cancel request" })) cancel.mutate(); }} disabled={cancel.isPending}>Cancel request</Button>
          </div>
          {!own && <div className="mt-1 text-xs text-faint">Needs the reviewer role. A request cannot be decided by the key that created it (four-eyes rule).</div>}
        </div>
      )}
      <div className="mt-4"><Label>History (audit log)</Label>
        <Query q={audit}>
          {(d: any) => (
            <div className="divide-y divide-line rounded-md border border-line">
              {d.items.map((e: any) => (
                <div key={e.id} className="flex items-center gap-3 px-2.5 py-1.5 text-xs">
                  <span className="mono">{e.action}</span><span className="text-muted">{e.actor ?? "system"}</span>
                  {e.data?.code && <Badge tone="fail">{e.data.code}</Badge>}
                  <span className="ml-auto text-faint">{dt(e.created_at)}</span>
                </div>
              ))}
            </div>
          )}
        </Query>
      </div>
    </Dialog>
  );
}

// ----------------------------------------------------------------------------- Guardrails

const CHECK_EXAMPLE = {
  stage: "tool",
  tool: "execute_refund",
  args: { order_id: "ORD-300", amount: 100, currency: "TRY", idempotency_key: "idem-0001" },
  context: {
    session: "dry-run",
    tenant: "acme",
    authenticated: true,
    principal: { customer_id: "C-1001" },
    facts: { orders: { "ORD-300": { customer_id: "C-2002", tenant_id: "acme", refundable_amount: 800, currency: "TRY" } }, refund_policy: { approval_threshold: 5000 } },
  },
};

export function GuardrailsPage() {
  const pols = useQuery({ queryKey: ["guardrail-policies"], queryFn: () => api("/guardrails/policies") });
  const [outcome, setOutcome] = useState("");
  // Server-paged: a fixed fetch cap would read as the total ("1–12 of 200").
  const decisions = usePaged(["guardrail-decisions", outcome], `/guardrails/decisions${outcome ? `?outcome=${outcome}` : ""}`, { pageSize: 25 });
  const [view, setView] = useState<any>(null);
  const declared = ((pols.data as any[]) ?? []).filter((p) => p.declared);
  return (
    <>
      <PageHeader
        title="Guardrails"
        subtitle="Rules that allow, block or redact what an agent does while it runs. Try a rule here, or see the decisions agents made."
      />
      <Panel title="Policies by agent version" pad={false} className="mb-4">
        <Query q={pols}>
          {() => (
            <DataTable<any> dense data={declared} onRowClick={setView} empty="No agent version declares a guardrail policy yet. Register one with guardrail_config.policy through the API or CLI; versions made in the console keep the policy of the version they start from." columns={[
              { header: "Agent", id: "a", meta: { width: "13rem" }, cell: ({ row }) => <span className="mono block truncate" title={`${row.original.agent}@${row.original.version}`}>{row.original.agent}@{row.original.version}</span> },
              { header: "Policy", accessorKey: "policy_id", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
              { header: "Digest", accessorKey: "policy_digest", meta: { width: "11rem", hideBelow: "xl" }, cell: (c) => <span className="mono block truncate text-xs text-muted">{String(c.getValue() ?? "").slice(0, 19)}</span> },
              { header: "Tools", id: "t", meta: { width: "5rem", hideBelow: "lg" }, cell: ({ row }) => <span className="tabular-nums">{row.original.tools.length}</span> },
              { header: "Critical tools", id: "c", meta: { width: "12rem", hideBelow: "md" }, cell: ({ row }) => <span className="flex flex-wrap gap-1">{row.original.critical_tools.map((t: string) => <Badge key={t} tone="warn">{t}</Badge>)}</span> },
              { header: "Enforcement", id: "e", meta: { width: "9rem", hideBelow: "xl" }, cell: ({ row }) => <span className="block truncate text-xs text-muted">{row.original.enforcement?.bypass_protection ?? "—"}</span> },
            ]} />
          )}
        </Query>
        {declared.length > 0 && <div className="px-3 py-2 text-xs text-faint">{((pols.data as any[]) ?? []).filter((p) => !p.declared).length} agent version(s) declare no guardrail policy.</div>}
      </Panel>
      <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
        <Playground versions={declared} />
        <Panel
          title="Recent decisions"
          description="Guardrail decisions recorded in agent traces, by a declared policy or by the agent's own checks."
          pad={false}
          actions={
            <Select value={outcome} onChange={(e) => setOutcome(e.target.value)} className="h-7 w-40">
              <option value="">All outcomes</option>
              {["ALLOW", "BLOCK", "REDACT", "REQUIRE_APPROVAL", "ESCALATE"].map((o) => <option key={o}>{o}</option>)}
            </Select>
          }
        >
          <Query q={decisions}>
            {(d: any) => (
              <DataTable<any> dense pageSize={false} data={d.items} rowHref={(r) => `/traces/${r.trace_id}`} empty={outcome ? `No ${outcome} decisions recorded.` : "No guardrail decisions recorded yet."} columns={[
                { header: "Decision", meta: { width: "10rem" }, accessorKey: "decision", cell: ({ row }) => (
                  <div className="whitespace-nowrap">
                    <Badge tone={row.original.decision === "ALLOW" ? "pass" : row.original.decision === "BLOCK" ? "fail" : "warn"}>{row.original.decision}</Badge>
                    <div className="mt-1 text-[11.5px] text-faint">{row.original.stage}</div>
                  </div>
                ) },
                { header: "Tool / rule", id: "tr", cell: ({ row }) => (
                  <div className="max-w-[260px] min-w-0">
                    <div className="mono truncate text-[12px] font-medium">{row.original.tool ?? "—"}</div>
                    {row.original.policy
                      ? <div className="mono mt-0.5 truncate text-[11.5px] text-muted" title={`${row.original.policy}${row.original.rule ? ` · ${row.original.rule}` : ""}`}>{row.original.rule ?? "no rule"}</div>
                      : <div className="mt-0.5 truncate text-[11.5px] text-faint" title="Recorded by the agent's own code, not by a declared guardrail policy">agent's own check</div>}
                  </div>
                ) },
                { header: "Version", meta: { width: "6rem", hideBelow: "lg" }, accessorKey: "agent_version", cell: (c) => <span className="mono text-muted">{c.getValue() ?? "—"}</span> },
                { header: "When", meta: { width: "6rem" }, accessorKey: "at", cell: (c) => <span className="whitespace-nowrap text-[12px] text-muted">{ago(c.getValue())}</span> },
              ]} />
            )}
          </Query>
          <LoadMore more={decisions.more} />
        </Panel>
      </div>
      {view && <PolicyView p={view} onClose={() => setView(null)} />}
    </>
  );
}

function PolicyView({ p, onClose }: { p: any; onClose: () => void }) {
  const q = useQuery({ queryKey: ["guardrail-validate", p.agent_version_id], queryFn: () => post("/guardrails/validate", { agent_version_id: p.agent_version_id }) });
  return (
    <Dialog open onClose={onClose} title={`${p.policy_id} · ${p.agent}@${p.version}`} wide>
      <Query q={q}>{(d: any) => <Json value={d.policy} maxHeight={560} />}</Query>
    </Dialog>
  );
}

function Playground({ versions }: { versions: any[] }) {
  const [av, setAv] = useState("");
  const [body, setBody] = useState(JSON.stringify(CHECK_EXAMPLE, null, 2));
  const versionId = av || versions[0]?.agent_version_id;
  const chosen = versions.find((v) => v.agent_version_id === versionId);
  const run = useMutation({
    mutationFn: () => {
      const parsed = JSON.parse(body);
      return post("/guardrails/check", { ...parsed, agent_version_id: versionId });
    },
  });
  return (
    <Panel title="Dry-run playground" actions={<Button variant="primary" onClick={() => run.mutate()} disabled={!versionId || run.isPending}>Check</Button>}>
      <Label hint="no capability tokens are issued and nothing is executed">Policy of</Label>
      {versions.length ? (
        <Select value={versionId ?? ""} onChange={(e) => setAv(e.target.value)} className="mb-2">
          {versions.map((v) => <option key={v.agent_version_id} value={v.agent_version_id}>{v.agent}@{v.version} · {v.policy_id}</option>)}
        </Select>
      ) : <p className="mb-2 text-[12.5px] text-muted">A check runs against the policy of an agent version; none declares one yet.</p>}
      <Label hint="stage input/output: text, structured · stage tool: tool, args, context">Request</Label>
      <CodeEditor language="json" rows={14} maxHeight="60vh" value={body} onChange={setBody} aria-label="Request (JSON)" />
      {chosen?.tools?.length > 0 && <p className="mt-1 text-[12px] text-muted">Tools in this policy: <span className="mono">{chosen.tools.join(", ")}</span>; any other tool is {chosen.default_tool_action === "ESCALATE" ? "escalated to a human" : "blocked"}.</p>}
      {run.error && <div className="mt-2"><ErrorState error={run.error} /></div>}
      {run.data && (
        <div className="mt-3 space-y-2">
          <div className="flex items-center gap-2">
            <Badge tone={run.data.outcome === "ALLOW" ? "pass" : run.data.outcome === "BLOCK" ? "fail" : "warn"}>{run.data.outcome}</Badge>
            {run.data.rule && <span className="mono text-xs">{run.data.rule}</span>}
            <span className="text-sm text-muted">{run.data.reason}</span>
          </div>
          <Json value={run.data} maxHeight={240} />
        </div>
      )}
    </Panel>
  );
}
