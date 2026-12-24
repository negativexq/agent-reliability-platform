import { type Phase, ProgressDialog, type Step } from "../components/ProgressDialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowsClockwiseIcon as ArrowsClockwise, CaretLeftIcon as ChevronLeft, CaretRightIcon as ChevronRight, DownloadSimpleIcon as Download, PlusIcon as Plus, ProhibitIcon as Prohibit, ShieldWarningIcon as ShieldAlert, ShieldCheckIcon as ShieldCheck, ShieldIcon as ShieldQuestion } from "@phosphor-icons/react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Button, cx, DataTable, Dialog, Empty, ErrorState, FilterChips, Json, KV, Sheet, Label, Mono, PageHeader, Panel, Query, Select, Status, Textarea,
} from "../components/ui";
import { ApiError, api, post } from "../lib/api";
import { metricLabel } from "../lib/evaluators";
import { ApprovalBadge } from "../components/PolicyApproval";
import { testHref } from "../components/TestApproval";
import { ReleaseDeployments } from "./deployments";
import { EvidenceGaps } from "../components/EvidenceGaps";
import { ToolDrift } from "../components/ToolDrift";
import { ComponentsPanel } from "../components/ComponentsPanel";
import { ago, download, dt, pct, short, versionLabel } from "../lib/format";

export function ReleasesPage() {
  const q = useQuery({ queryKey: ["releases"], queryFn: () => api("/releases") });
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHeader title="Releases" subtitle="Agent versions waiting to ship, with the checks that decide whether they can." actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus size={13} /> New release</Button>} />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable data={rows} empty="No releases yet" rowHref={(r: any) => `/releases/${r.id}`} columns={[
              { header: "Release", accessorKey: "name", meta: { width: "12rem" }, cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><Mono>{short(row.original.id)}</Mono></div> },
              { header: "Agent", id: "a", meta: { width: "12rem", hideBelow: "md" }, cell: ({ row }) => <div className="min-w-0"><div className="truncate">{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span></div><div className="mono truncate text-[11.5px] text-faint" title={row.original.artifact_digest}>{short(row.original.artifact_digest, 12)}</div></div> },
              { header: "Policy", id: "p", meta: { width: "9rem", hideBelow: "xl" }, cell: ({ row }) => <span className="mono block truncate" title={`${row.original.policy?.slug} v${row.original.policy?.version}`}>{row.original.policy?.slug} v{row.original.policy?.version}</span> },
              { header: "Decision", id: "d", meta: { width: "8.5rem" }, cell: ({ row }) => <Status value={row.original.decision?.decision ?? "not evaluated"} /> },
              { header: "Reason", id: "r", meta: { hideBelow: "lg" }, cell: ({ row }) => <span className="block truncate text-muted" title={row.original.decision?.reason}>{row.original.decision?.reason}</span> },
              { header: "Created", accessorKey: "created_at", meta: { width: "6rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      {open && <NewRelease onClose={() => setOpen(false)} />}
    </>
  );
}

function NewRelease({ onClose }: { onClose: () => void }) {
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const policies = useQuery({ queryKey: ["policies"], queryFn: () => api("/policies") });
  const [agentId, setAgentId] = useState("");
  const agent = useQuery({ queryKey: ["agent", agentId], queryFn: () => api(`/agents/${agentId}`), enabled: !!agentId });
  const [versionId, setVersionId] = useState("");
  const runs = useQuery({ queryKey: ["runs", "av", versionId], queryFn: () => api(`/evaluation-runs?agent_version_id=${versionId}&limit=50`), enabled: !!versionId });
  const baselineRuns = useQuery({ queryKey: ["runs", "agent", agentId, "completed"], queryFn: () => api(`/evaluation-runs?agent_id=${agentId}&status=completed&limit=50`), enabled: !!agentId });
  const [policyVersion, setPolicyVersion] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [baseline, setBaseline] = useState("");
  const nav = useNavigate();
  const qc = useQueryClient();
  const create = useMutation({ meta: { success: "Release created" }, 
    mutationFn: async () => {
      const rel = await post("/releases", { agent_version_id: versionId, policy_version_id: policyVersion, evaluation_run_ids: picked, baseline_run_id: baseline || null });
      await post(`/releases/${rel.id}/evaluate`);
      return rel;
    },
    onSuccess: (rel) => { qc.invalidateQueries(); nav(`/releases/${rel.id}`); },
  });
  return (
    <Dialog open onClose={onClose} title="New release candidate" wide>
      <div className="space-y-3">
        <div className="grid grid-cols-3 gap-3">
          <div><Label>Agent</Label>
            <Select value={agentId} onChange={(e) => { setAgentId(e.target.value); setVersionId(""); setPicked([]); }}>
              <option value="">Select…</option>
              {(agents.data ?? []).map((a: any) => <option key={a.id} value={a.id}>{a.slug}</option>)}
            </Select></div>
          <div><Label>Version</Label>
            <Select value={versionId} onChange={(e) => { setVersionId(e.target.value); setPicked([]); }} disabled={!agent.data}>
              <option value="">Select…</option>
              {(agent.data?.versions ?? []).map((v: any) => <option key={v.id} value={v.id}>{versionLabel(v)}</option>)}
            </Select></div>
          <div><Label>Policy version</Label>
            <Select value={policyVersion} onChange={(e) => setPolicyVersion(e.target.value)}>
              <option value="">Select…</option>
              {(policies.data ?? []).map((p: any) => <option key={p.id} value={p.latest.id}>{p.slug} v{p.latest_version} ({p.risk_level})</option>)}
            </Select></div>
        </div>
        <div>
          <Label hint="runs of the selected version">Evidence: evaluation runs</Label>
          <div className="max-h-56 overflow-y-auto rounded-md border border-line">
            {!versionId ? <div className="p-3 text-muted">Select a version first.</div> : (runs.data?.items ?? []).length === 0 ? <div className="p-3 text-muted">No runs for this version.</div> : (
              runs.data.items.map((r: any) => {
                // Only a finished run is evidence: a cancelled or still running one would be refused.
                const usable = r.status === "completed";
                return (
                  <label key={r.id} title={usable ? undefined : `This run is ${r.status}, so it cannot be used as evidence.`} className={cx("flex items-center gap-2 border-b border-line px-3 py-1.5 last:border-0", usable ? "cursor-pointer hover:bg-subtle" : "cursor-not-allowed opacity-55")}>
                    <input type="checkbox" disabled={!usable} checked={picked.includes(r.id)} onChange={() => setPicked((p) => (p.includes(r.id) ? p.filter((x) => x !== r.id) : [...p, r.id]))} />
                    <Status value={r.status} slot />
                    <span className="min-w-0 truncate" title={r.name}>{r.name}</span>
                    <span className="shrink-0 text-faint">{r.suite?.slug ?? r.dataset_version?.dataset}</span>
                    {r.target?.environment && <span className="shrink-0 text-info" title={`Ran against the ${r.target.environment} deployment of ${r.target.artifact_digest}`}>{r.target.environment} deployment</span>}
                    {r.pass_rate != null && <span className="shrink-0 text-muted">pass {pct(r.pass_rate)}</span>}<span className="ml-auto shrink-0 text-faint">{ago(r.created_at)}</span>
                  </label>
                );
              })
            )}
          </div>
        </div>
        <div><Label hint="optional, for regression rules">Baseline run</Label>
          <Select value={baseline} onChange={(e) => setBaseline(e.target.value)}>
            <option value="">None</option>
            {(baselineRuns.data?.items ?? []).filter((r: any) => r.agent_version?.id !== versionId).map((r: any) => <option key={r.id} value={r.id}>{r.name} — {r.agent_version?.version} · {r.suite?.slug ?? r.dataset_version?.dataset} · {ago(r.created_at)}</option>)}
          </Select></div>
        {create.error && <ErrorState error={create.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!versionId || !policyVersion || !picked.length || create.isPending} onClick={() => create.mutate()}>Create & evaluate</Button>
        </div>
      </div>
    </Dialog>
  );
}

/** A run by its name (its id when the name is not known), linking to the run. */
function RunLink({ id, name }: { id: string; name?: string }) {
  return name
    ? <Link className="block truncate text-info hover:underline" to={`/runs/${id}`} title={`${name} · ${id}`}>{name}</Link>
    : <Link className="mono text-info hover:underline" to={`/runs/${id}`}>{short(id)}</Link>;
}

const ORDER: Record<string, number> = { FAIL: 0, MISSING_EVIDENCE: 1, INCONCLUSIVE: 2, PASS: 3, NOT_APPLICABLE: 4 };

const RULE_TONE: Record<string, { bar: string; row: string; text: string }> = {
  FAIL: { bar: "bg-fail", row: "bg-fail/[0.04]", text: "text-fail" },
  MISSING_EVIDENCE: { bar: "bg-warn", row: "bg-warn/[0.04]", text: "text-warn" },
  INCONCLUSIVE: { bar: "bg-warn", row: "", text: "text-warn" },
  PASS: { bar: "bg-pass", row: "", text: "text-fg" },
  NOT_APPLICABLE: { bar: "bg-line-strong", row: "", text: "text-muted" },
};

/** Value cell for expected / actual: one or two lines, full value on hover. */
function RuleValue({ label, v, tone }: { label: string; v: unknown; tone?: string }) {
  // A flat mapping (control → trust level, say) reads better as "key value" pairs than as JSON.
  const flat = v != null && typeof v === "object" && !Array.isArray(v)
    && Object.values(v).every((x) => typeof x === "string" || typeof x === "number");
  const text = flat
    ? Object.entries(v as Record<string, string | number>).map(([k, x]) => `${k} ${typeof x === "string" ? x.replace(/_/g, " ") : x}`).join(", ")
    : fmt(v);
  return (
    <div className="min-w-0">
      <div className="text-[11px] text-faint">{label}</div>
      <div className={cx("mono line-clamp-2 text-[12px] break-all", tone ?? "text-muted")} title={text.length > 40 ? text : undefined}>{text}</div>
    </div>
  );
}

const STATUS_MEANING: Record<string, string> = {
  FAIL: "The evidence violates this rule. A failing critical rule blocks the release; other failures send it to review or block it, depending on the policy.",
  MISSING_EVIDENCE: "The platform could not find the evidence this rule needs, so it cannot pass. Missing evidence is never treated as a pass.",
  INCONCLUSIVE: "The rule could not be decided from this evidence: a check gave no verdict, the baseline is not comparable, or a human review is still pending.",
  PASS: "The evidence satisfies this rule.",
  NOT_APPLICABLE: "This rule does not apply to this release.",
};

/** Somebody took back what was decided about this artifact (ADR-0037): who, why, and where it still runs. */
function WithdrawalNote({ w }: { w: any }) {
  return (
    <div className={cx("mb-4 rounded-lg border p-4", w.signed_off ? "border-line bg-subtle/45" : "border-fail/30 bg-fail/5")}>
      <div className="font-semibold">{w.signed_off ? "Withdrawn before, and let through again" : "This artifact was withdrawn"}</div>
      <div className="mt-0.5 [overflow-wrap:anywhere]">{w.reason}</div>
      <div className="mt-1 text-xs text-muted">{w.by} · {dt(w.at)}</div>
      <p className="mt-2 text-[12.5px] text-muted">{w.signed_off
        ? "A reviewer signed it off after that. Decisions from before the withdrawal stay void."
        : "Every decision about it until then is void, in every release of it. Evaluate a release again to ask for a new one: it needs a reviewer, whatever the policy says."}</p>
      {!w.signed_off && w.serving.length > 0 && (
        <p className="mt-2 text-[12.5px] text-warn">Still serving in {w.serving.map((s: any, i: number) => <span key={s.id}>{i > 0 && ", "}<Link className="underline" to={`/deployments/${s.id}`}>{s.environment}</Link></span>)}. Withdrawing stops nothing that runs: roll it back there.</p>
      )}
    </div>
  );
}

function WithdrawDialog({ release: r, onClose, onDone }: { release: any; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const save = useMutation({ meta: { success: "Artifact withdrawn" }, mutationFn: () => post(`/releases/${r.id}/withdraw`, { reason: reason.trim() }), onSuccess: onDone });
  return (
    <Dialog open onClose={onClose} title="Withdraw this artifact">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (reason.trim()) save.mutate(); }}>
        <p>Takes back every decision about <Mono>{short(r.artifact_digest, 16)}</Mono> until now, in every release of it. It cannot be undone; a reviewer can let the artifact through again after a new evaluation.</p>
        <ul className="list-disc space-y-1 pl-5 text-muted">
          <li>No environment with a release gate accepts it.</li>
          <li>Its signed decisions stop counting for whoever checks them with a new list of withdrawals.</li>
          <li>What runs now keeps running. Roll it back separately.</li>
        </ul>
        <div><Label>Reason</Label><Textarea rows={3} aria-label="Reason" placeholder="What is wrong with it" value={reason} onChange={(e) => setReason(e.target.value)} /><p className="mt-1 text-xs text-faint">Kept in the audit log. It is not in the signed list.</p></div>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button type="submit" variant="danger" disabled={!reason.trim() || save.isPending}>Withdraw</Button></div>
      </form>
    </Dialog>
  );
}

const BANNER_TONE: Record<string, string> = {
  FAIL: "border-fail/30 bg-fail/5",
  MISSING_EVIDENCE: "border-warn/30 bg-warn/5",
  INCONCLUSIVE: "border-warn/30 bg-warn/5",
  PASS: "border-pass/30 bg-pass/5",
};

function ValueBlock({ label, v, tone }: { label: string; v: unknown; tone?: string }) {
  const isObj = v != null && typeof v === "object";
  return (
    <div className="min-w-0 rounded-lg border border-line bg-subtle/40 p-3">
      <div className="text-[12px] text-faint">{label}</div>
      {isObj
        ? <div className="mt-1.5"><Json value={v} maxHeight={240} /></div>
        : <div className={cx("mono mt-1 text-[15px] font-semibold break-all", tone ?? "text-fg")}>{fmt(v)}</div>}
    </div>
  );
}

/** Rate with its confidence interval against the policy threshold (expected like ">= 0.95"). */
function RateEvidence({ ev: raw, expected }: { ev: any; expected: unknown }) {
  // a policy that counts confidence over scenarios: draw that interval, not the Wilson one
  const bySc = raw.by_scenario?.ci_low != null ? raw.by_scenario : null;
  const ev = bySc ? { ...raw, ci_low: bySc.ci_low, ci_high: bySc.ci_high } : raw;
  const thr = typeof expected === "string" ? Number(expected.replace(/[^0-9.]/g, "")) : NaN;
  const pctOf = (x: number) => `${Math.max(0, Math.min(1, x)) * 100}%`;
  const ok = !Number.isNaN(thr) && ev.ci_low >= thr;
  return (
    <div className="rounded-lg border border-line p-4">
      <div className="flex items-baseline justify-between gap-3">
        <div><span className="text-[22px] font-semibold tabular-nums">{pct(ev.rate, 1)}</span><span className="ml-2 text-[12.5px] text-muted">{ev.successes}/{ev.n} succeeded</span></div>
        <span className="text-[12px] text-muted">{bySc ? `95% CI over ${bySc.scenarios} scenarios` : "95% Wilson CI"} {pct(ev.ci_low, 1)} – {pct(ev.ci_high, 1)}</span>
      </div>
      <div className="relative mt-4 h-2 rounded-full bg-subtle">
        <div className={cx("absolute inset-y-0 rounded-full opacity-35", ok ? "bg-pass" : "bg-fail")} style={{ left: pctOf(ev.ci_low), width: `calc(${pctOf(ev.ci_high)} - ${pctOf(ev.ci_low)})` }} />
        <div className={cx("absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-panel", ok ? "bg-pass" : "bg-fail")} style={{ left: pctOf(ev.rate) }} />
        {!Number.isNaN(thr) && (
          <div className="absolute -top-1.5 -bottom-1.5 w-0.5 -translate-x-1/2 bg-fg" style={{ left: pctOf(thr) }}>
            <span className={cx("absolute top-full mt-1 text-[11px] whitespace-nowrap text-muted", thr > 0.85 ? "right-0" : thr < 0.15 ? "left-0" : "-translate-x-1/2")}>threshold {pct(thr, 0)}</span>
          </div>
        )}
      </div>
      <p className="mt-7 text-[12px] text-muted">{ok ? "Even the lower bound of the interval clears the threshold." : "The rate, or the lower bound of its interval, is below the threshold."}</p>
    </div>
  );
}

function EvidenceView({ rule }: { rule: any }) {
  const ev = rule.evidence ?? {};
  const entries = Object.entries(ev);
  if (!entries.length) return <p className="text-[12.5px] text-faint">No additional evidence was recorded for this rule.</p>;
  const isRate = typeof ev.rate === "number" && typeof ev.ci_low === "number" && typeof ev.n === "number";
  const rest = entries.filter(([k]) => !isRate || !["rate", "ci_low", "ci_high", "n", "successes", "by_scenario"].includes(k));
  return (
    <div className="space-y-3">
      {isRate && <RateEvidence ev={ev} expected={rule.expected} />}
      {rest.length > 0 && (
        <dl className="divide-y divide-line rounded-lg border border-line">
          {rest.map(([k, v]) => (
            <div key={k} className="grid grid-cols-[minmax(0,140px)_minmax(0,1fr)] gap-3 px-3 py-2.5">
              <dt className="mono text-[12px] text-faint">{k}</dt>
              <dd className="min-w-0 text-[13px]">
                {Array.isArray(v) && v.every((x) => typeof x !== "object")
                  ? <div className="flex flex-wrap gap-1">{v.map((x, i) => <span key={i} className="mono rounded bg-subtle px-1.5 py-0.5 text-[12px]">{String(x)}</span>)}</div>
                  : v != null && typeof v === "object" ? <Json value={v} maxHeight={200} /> : <span className="mono break-all">{String(v)}</span>}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function RuleSheet({ rules, index, onIndex, onClose }: { rules: any[]; index: number | null; onIndex: (i: number) => void; onClose: () => void }) {
  const r = index == null ? null : rules[index];
  return (
    <Sheet
      open={!!r}
      onClose={onClose}
      label="Policy rule"
      title={r ? metricLabel(r.rule) : ""}
      subtitle={r && <span className="inline-flex flex-wrap items-center gap-2"><Status value={r.status} /><span>{r.category} · {r.severity}</span><span className="mono text-faint">{r.rule}</span></span>}
    >
      {r && (
        <div className="space-y-6">
          <div className={cx("rounded-lg border p-3.5 text-[13px] leading-relaxed", BANNER_TONE[r.status] ?? "border-line bg-subtle/40")}>
            <p className="font-medium text-fg">{r.explanation}</p>
            <p className="mt-1 text-[12.5px] text-muted">{STATUS_MEANING[r.status] ?? ""}</p>
          </div>
          <section>
            <h3 className="mb-2 text-[13px] font-semibold">Expected and actual</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <ValueBlock label="Expected (policy)" v={r.expected} />
              <ValueBlock label="Actual (evidence)" v={r.actual} tone={r.status === "FAIL" ? "text-fail" : undefined} />
            </div>
          </section>
          <section>
            <h3 className="mb-2 text-[13px] font-semibold">Evidence</h3>
            <EvidenceView rule={r} />
          </section>
          <details className="group rounded-lg border border-line">
            <summary className="cursor-pointer list-none px-3 py-2.5 text-[12.5px] font-medium text-muted hover:text-fg">Raw rule result (JSON)</summary>
            <div className="border-t border-line p-3"><Json value={r} maxHeight={360} /></div>
          </details>
          <div className="flex items-center justify-between gap-2 border-t border-line pt-4">
            <Button size="sm" onClick={() => onIndex(index! - 1)} disabled={index === 0}><ChevronLeft size={12} /> Previous rule</Button>
            <span className="text-[12px] tabular-nums text-faint">{index! + 1} / {rules.length}</span>
            <Button size="sm" onClick={() => onIndex(index! + 1)} disabled={index === rules.length - 1}>Next rule <ChevronRight size={12} /></Button>
          </div>
        </div>
      )}
    </Sheet>
  );
}

/** Policy rule results as a responsive list: result, rule, expected vs actual, explanation. Click a row for details. */
export function RuleTable({ rules }: { rules: any[] }) {
  const sorted = useMemo(() => [...rules].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9)), [rules]);
  const [open, setOpen] = useState<number | null>(null);
  if (!sorted.length) return <Empty title="No rules match this filter" />;
  return (
    <>
    <ul className="divide-y divide-line">
      {sorted.map((r, i) => {
        const t = RULE_TONE[r.status] ?? RULE_TONE.NOT_APPLICABLE!;
        return (
          <li
            key={r.rule}
            role="button"
            tabIndex={0}
            aria-label={`${r.rule}: ${r.status}. Show details`}
            onClick={() => setOpen(i)}
            onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(i); } }}
            className={cx("group relative grid cursor-pointer grid-cols-[minmax(0,1fr)] gap-x-5 gap-y-2 py-3 pr-10 pl-5 transition-colors hover:bg-subtle/60 focus-visible:bg-subtle/60 focus-visible:outline-offset-[-2px] md:grid-cols-[minmax(170px,1fr)_minmax(0,1.15fr)] 2xl:grid-cols-[minmax(190px,0.9fr)_minmax(0,1fr)_minmax(0,1.3fr)]", t.row, open === i && "bg-info/5")}
          >
            <span className={cx("absolute inset-y-2 left-0 w-[3px] rounded-r", t.bar)} aria-hidden />
            <ChevronRight size={14} className="absolute top-1/2 right-3.5 -translate-y-1/2 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-fg" aria-hidden />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <Status value={r.status} />
                <span className="text-[11.5px] text-faint">{r.category} · {r.severity}</span>
              </div>
              <div className="mt-1 text-[13.5px] font-semibold text-fg">{metricLabel(r.rule)}</div>
              <div className="mono text-[11.5px] break-all text-faint">{r.rule}</div>
            </div>
            <div className="grid min-w-0 grid-cols-2 gap-3 rounded-lg border border-line bg-panel/70 px-3 py-2">
              <RuleValue label="Expected" v={r.expected} />
              <RuleValue label="Actual" v={r.actual} tone={r.status === "FAIL" ? "font-semibold text-fail" : "text-fg"} />
            </div>
            <p className="line-clamp-3 min-w-0 text-[12.5px] leading-snug text-muted md:col-span-2 2xl:col-span-1 2xl:self-center">{r.explanation}</p>
          </li>
        );
      })}
    </ul>
    <RuleSheet rules={sorted} index={open} onIndex={setOpen} onClose={() => setOpen(null)} />
    </>
  );
}

/** Checklist panel with a result summary bar and filters (issues first). */
function PolicyChecklist({ rules }: { rules: any[] }) {
  const count = (s: string) => rules.filter((r) => r.status === s).length;
  const fail = count("FAIL"), missing = count("MISSING_EVIDENCE"), inc = count("INCONCLUSIVE"), pass = count("PASS"), na = count("NOT_APPLICABLE");
  const issues = fail + missing + inc;
  const [filter, setFilter] = useState<"issues" | "passed" | "all">(issues ? "issues" : "all");
  const shown = rules.filter((r) => filter === "all" || (filter === "passed" ? r.status === "PASS" || r.status === "NOT_APPLICABLE" : r.status !== "PASS" && r.status !== "NOT_APPLICABLE"));
  const seg = [[fail, "bg-fail"], [missing + inc, "bg-warn"], [pass, "bg-pass"]] as const;
  return (
    <Panel
      title="Policy checklist"
      description={`${rules.length} rules · ${pass} passed${na ? ` · ${na} not applicable` : ""}${fail ? ` · ${fail} failed` : ""}${missing ? ` · ${missing} missing evidence` : ""}${inc ? ` · ${inc} inconclusive` : ""}`}
      actions={<FilterChips label="Rule filter" options={["issues", "passed", "all"] as const} value={filter} onChange={setFilter} render={(f) => <>{f}<span className="tabular-nums opacity-70">{f === "issues" ? issues : f === "passed" ? rules.length - issues : rules.length}</span></>} />}
      pad={false}
    >
      <div className="flex h-1.5 w-full overflow-hidden bg-subtle" aria-hidden>
        {seg.map(([n, c], i) => (n ? <div key={i} className={c} style={{ width: `${(n / Math.max(1, rules.length)) * 100}%` }} /> : null))}
      </div>
      <RuleTable rules={shown} />
    </Panel>
  );
}

function fmt(v: unknown) {
  if (v == null) return "—";
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : v.toFixed(3);
  return typeof v === "string" ? v : JSON.stringify(v);
}

const BANNER: Record<string, { icon: any; cls: string; text: string }> = {
  PASS: { icon: ShieldCheck, cls: "border-pass/30 bg-pass/5 text-pass", text: "Release approved for this exact artifact" },
  BLOCK: { icon: ShieldAlert, cls: "border-fail/30 bg-fail/5 text-fail", text: "Release blocked" },
  REVIEW: { icon: ShieldQuestion, cls: "border-warn/30 bg-warn/5 text-warn", text: "Human review required" },
  INCONCLUSIVE: { icon: ShieldQuestion, cls: "border-warn/30 bg-warn/5 text-warn", text: "Insufficient evidence for a decision" },
};

function EvaluateDialog({ ev, release, onClose, onRetry }: { ev: { prev: any; result?: any; error?: unknown }; release: any; onClose: () => void; onRetry: () => void }) {
  const d = ev.result;
  const rules: any[] = d?.rule_results ?? [];
  const n = (s: string) => rules.filter((x) => x.status === s).length;
  const phase: Phase = ev.error ? "failure" : !d ? "running" : d.decision === "PASS" ? "success" : d.decision === "REVIEW" ? "warning" : "failure";
  const runs = release.evaluation_run_ids?.length ?? 0;
  const ruleCount = rules.length || release.decision?.rule_results?.length;
  const why = ev.error ? (ev.error instanceof Error ? ev.error.message : String(ev.error)) : undefined;
  const unsigned = ev.error instanceof ApiError && ev.error.code === "signer_unavailable"; // decided, and not recorded
  const steps: Step[] = [
    { label: `Collect evidence from ${runs} evaluation run${runs === 1 ? "" : "s"}`, state: d || unsigned ? "done" : ev.error ? "fail" : "active", detail: unsigned ? undefined : why },
    { label: <>Apply policy <span className="mono">{release.policy?.slug} v{release.policy?.version}</span>{ruleCount ? ` (${ruleCount} rules)` : ""}</>, state: d || unsigned ? "done" : ev.error ? "skip" : "active", detail: d ? [["PASS", "passed"], ["NOT_APPLICABLE", "not applicable"], ["FAIL", "failed"], ["MISSING_EVIDENCE", "missing evidence"], ["INCONCLUSIVE", "inconclusive"]].filter(([s]) => n(s!) > 0).map(([s, l]) => `${n(s!)} ${l}`).join(" · ") : undefined },
    { label: "Record an immutable decision bound to the artifact", state: unsigned ? "fail" : ev.error ? "skip" : d ? "done" : "active", detail: unsigned ? why : d?.evidence_digest ? <>evidence <span className="mono">{short(d.evidence_digest, 16)}</span></> : undefined },
  ];
  const headline = ev.error ? "Evaluation failed" : !d ? "Evaluating release…" : d.decision === "PASS" ? "PASS · approved" : d.decision === "REVIEW" ? "REVIEW · needs a human" : "BLOCK · release blocked";
  const changed = d && ev.prev && ev.prev.decision !== d.decision;
  return (
    <ProgressDialog open onClose={onClose} title="Re-evaluate release" phase={phase} headline={headline}
      subline={!d && !ev.error ? `${release.agent?.slug}@${release.agent_version?.version} against its release policy` : d?.reason}
      steps={steps}
      actions={(d || ev.error) && <Button onClick={onRetry}><ArrowsClockwise size={13} /> Evaluate again</Button>}
    >
      {d && (
        <div className={cx("rounded-lg border px-3 py-2.5 text-[12.5px]", changed ? "border-info/30 bg-info/5 text-fg" : "border-line bg-subtle/40 text-muted")}>
          {ev.prev ? (changed ? <>Decision changed from <Status value={ev.prev.decision} /> to <Status value={d.decision} />.</> : <>Same decision as before (<Status value={d.decision} />); the evidence did not change the outcome.</>) : <>First decision for this release.</>}
        </div>
      )}
    </ProgressDialog>
  );
}

export function ReleaseDetail() {
  const { id } = useParams();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["release", id], queryFn: () => api(`/releases/${id}`) });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const [comment, setComment] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["release", id] });
  // Re-evaluation is synchronous; the dialog stays up at least briefly so the result reads as an answer.
  const [ev, setEv] = useState<null | { prev: any; started: number; result?: any; error?: unknown }>(null);
  const [withdrawing, setWithdrawing] = useState(false);
  const evaluate = useMutation({
    mutationFn: () => post(`/releases/${id}/evaluate`),
    onSuccess: (dec) => {
      const wait = Math.max(0, 900 - (Date.now() - (ev?.started ?? Date.now())));
      setTimeout(() => { setEv((e) => e && { ...e, result: dec }); refresh(); }, wait);
    },
    onError: (error) => setEv((e) => e && { ...e, error }),
  });
  const startEvaluate = (r: any) => { setEv({ prev: r.decision, started: Date.now() }); evaluate.mutate(); };
  const review = useMutation({ meta: { success: "Review recorded", errorToast: true },  mutationFn: (verdict: string) => post(`/releases/${id}/reviews`, { verdict, comment }), onSuccess: () => { setComment(""); refresh(); } });
  const exportEvidence = async () => download(`release-${id}-evidence.json`, await api(`/releases/${id}/evidence`));
  const exportAttestation = async (d: any) => download(`release-${id}-${String(d.decision).toLowerCase()}.intoto.json`, await api(`/releases/${id}/attestation?decision_id=${d.id}`));
  return (
    <Query q={q} skeleton="page">
      {(r: any) => {
        const d = r.decision;
        const b = d ? BANNER[d.decision]! : null;
        return (
          <>
            <PageHeader
              crumbs={<Link to="/releases" className="hover:text-fg">Releases</Link>}
              title={r.name}
              subtitle={<span className="flex flex-wrap items-center gap-3"><Link className="hover:text-fg" to={`/agents/${r.agent?.id}`}>{r.agent?.slug}<span className="mono">@{r.agent_version?.version}</span></Link><Status value={r.agent?.risk_level} /><span>created by {r.created_by} · {ago(r.created_at)}</span></span>}
              actions={<>
                {d && ["reviewer", "admin"].includes(me.data?.role) && (!r.withdrawal || r.withdrawal.signed_off) && <Button onClick={() => setWithdrawing(true)}><Prohibit size={13} /> Withdraw…</Button>}
                <Button onClick={() => startEvaluate(r)} disabled={evaluate.isPending}><ArrowsClockwise size={13} /> Re-evaluate</Button>
                <Button onClick={exportEvidence} disabled={!d}><Download size={13} /> Evidence</Button>
                <Button onClick={() => exportAttestation(d)} disabled={!d?.attestation} title={d && !d.attestation ? "This decision is not signed: the platform had no attestation key, or could not reach it, when it decided." : "The decision signed as an in-toto statement. Check it with agentrel attestation verify."}><Download size={13} /> Attestation</Button>
              </>}
            />
            {withdrawing && <WithdrawDialog release={r} onClose={() => setWithdrawing(false)} onDone={() => { setWithdrawing(false); refresh(); }} />}
            {r.withdrawal && <WithdrawalNote w={r.withdrawal} />}
            {review.error && <div className="mb-3"><ErrorState error={review.error} /></div>}
            {ev && <EvaluateDialog ev={ev} release={r} onClose={() => setEv(null)} onRetry={() => startEvaluate(r)} />}
            {b && d && (
              <div className={cx("mb-4 flex items-start gap-3 rounded-lg border p-4", b.cls)}>
                <b.icon size={22} className="mt-0.5 shrink-0" />
                <div className="min-w-0">
                  <div className="text-base font-semibold">{d.decision} — {b.text}</div>
                  <div className="mt-0.5 text-fg">{d.reason}</div>
                  <div className="mt-1 text-xs text-muted">Decided {dt(d.created_at)} {d.rule_results.some((x: any) => x.rule === "not_withdrawn") ? "by a person" : "by the deterministic policy engine"} · evidence <Mono copy={d.evidence_digest}>{short(d.evidence_digest, 16)}</Mono> · {d.attestation ? <>signed with key <Mono copy={d.attestation.key_id}>{d.attestation.key_id}</Mono></> : "not signed"}</div>
                </div>
              </div>
            )}
            {!d && <Panel className="mb-4"><div className="text-muted">Not evaluated yet. Click Re-evaluate.</div></Panel>}
            <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
              <div className="min-w-0 space-y-4">
                {d && <PolicyChecklist rules={d.rule_results} />}
                {d && <EvidenceGaps gaps={d.completeness} />}
                <ToolDrift releaseId={r.id} hasBaseline={!!r.baseline_run_id} />
                <ComponentsPanel releaseId={r.id} />
              </div>
              <div className="space-y-4">
                <Panel title="Candidate">
                  <KV items={[
                    ["Artifact digest", <Mono copy={r.artifact_digest}>{short(r.artifact_digest, 16)}</Mono>],
                    ["Version digest", <span className={cx("mono", r.artifact_digest === r.agent_version?.artifact_digest ? "text-pass" : "text-fail")}>{short(r.agent_version?.artifact_digest, 16)}</span>],
                    ["Policy", <span className="flex flex-wrap items-center gap-x-2 gap-y-1"><Link className="mono hover:text-fg" to={`/policies/${r.policy?.id}?version=${r.policy?.version}`}>{r.policy?.slug} v{r.policy?.version}</Link><ApprovalBadge approval={r.policy?.approval} /></span>],
                    ...(r.tests?.length ? [["Tests", <span className="flex min-w-0 flex-col gap-1">{r.tests.map((t: any) => <span key={`${t.run_id}-${t.kind}-${t.version_id ?? ""}`} className="flex flex-wrap items-center gap-x-2 gap-y-1"><Link className="mono hover:text-fg [overflow-wrap:anywhere]" to={testHref(t)}>{t.name}</Link><ApprovalBadge approval={t.problem ? null : t.approval} /></span>)}</span>] as [string, React.ReactNode]] : []),
                    ["Evaluation runs", <span className="flex min-w-0 flex-col gap-0.5">{r.evaluation_run_ids.map((x: string) => <RunLink key={x} id={x} name={r.run_names?.[x]} />)}</span>],
                    ["Baseline run", r.baseline_run_id ? <RunLink id={r.baseline_run_id} name={r.run_names?.[r.baseline_run_id]} /> : "—"],
                  ]} />
                </Panel>
                <ReleaseDeployments release={r} />
                <Panel title="Human review">
                  {r.reviews.length === 0 && <div className="mb-2 text-muted">No reviews.</div>}
                  <ul className="mb-3 space-y-1.5">
                    {r.reviews.map((v: any) => <li key={v.id} className="flex items-start gap-2"><Status value={v.verdict} slot /><div><div>{v.reviewer} <span className="text-faint">· {ago(v.created_at)}</span></div>{v.comment && <div className="text-muted">{v.comment}</div>}</div></li>)}
                  </ul>
                  {d?.decision === "REVIEW" && me.data && me.data.email === r.created_by ? (
                    <p className="rounded-md border border-line bg-subtle/50 px-3 py-2 text-[12.5px] text-muted">You created this release, so another person with the reviewer role has to sign it off (separation of duties).</p>
                  ) : d?.decision === "REVIEW" ? (
                    <div className="space-y-2">
                      <Textarea rows={2} placeholder="Review comment" value={comment} onChange={(e) => setComment(e.target.value)} />
                      <div className="flex gap-2">
                        <Button variant="primary" onClick={() => review.mutate("approve")} disabled={review.isPending}>Approve</Button>
                        <Button variant="danger" onClick={() => review.mutate("reject")} disabled={review.isPending}>Reject</Button>
                      </div>
                      <p className="text-xs text-faint">Requires the reviewer role and a different person than the release creator. An approval is bound to this artifact and this exact evidence; new runs require a new review.</p>
                    </div>
                  ) : <p className="text-xs text-faint">Reviews are accepted only when the automated rules pass and the decision is REVIEW.</p>}
                </Panel>
                <Panel title="Decision history" pad={false}>
                  <ul className="divide-y divide-line">
                    {r.history.map((h: any) => <li key={h.id} className="flex items-center gap-2 px-3 py-1.5"><Status value={h.decision} slot /><span className="truncate text-muted">{h.reason}</span><span className="ml-auto shrink-0 text-xs text-faint">{ago(h.created_at)}</span></li>)}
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

