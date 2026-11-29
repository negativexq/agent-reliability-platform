import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DownloadSimpleIcon as Download, PlusIcon as Plus, ShieldWarningIcon as ShieldAlert, ShieldCheckIcon as ShieldCheck, ShieldIcon as ShieldQuestion } from "@phosphor-icons/react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Button, cx, DataTable, Dialog, Empty, ErrorState, FilterChips, KV, Label, Mono, PageHeader, Panel, Query, Select, Status, Textarea,
} from "../components/ui";
import { api, post } from "../lib/api";
import { ReleaseDeployments } from "./deployments";
import { ago, download, dt, pct, short } from "../lib/format";

export function ReleasesPage() {
  const q = useQuery({ queryKey: ["releases"], queryFn: () => api("/releases") });
  const [open, setOpen] = useState(false);
  const nav = useNavigate();
  return (
    <>
      <PageHeader title="Releases" subtitle="Release candidates bound to an exact artifact digest and a policy version." actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus size={13} /> New release</Button>} />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable data={rows} empty="No releases yet" onRowClick={(r: any) => nav(`/releases/${r.id}`)} columns={[
              { header: "Release", accessorKey: "name", cell: ({ row }) => <div><div className="font-medium">{row.original.name}</div><Mono>{short(row.original.id)}</Mono></div> },
              { header: "Agent", id: "a", cell: ({ row }) => <span>{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span></span> },
              { header: "Artifact", accessorKey: "artifact_digest", cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
              { header: "Policy", id: "p", cell: ({ row }) => <span className="mono">{row.original.policy?.slug} v{row.original.policy?.version}</span> },
              { header: "Decision", id: "d", cell: ({ row }) => <Status value={row.original.decision?.decision ?? "not evaluated"} /> },
              { header: "Reason", id: "r", cell: ({ row }) => <span className="line-clamp-1 max-w-[360px] text-muted">{row.original.decision?.reason}</span> },
              { header: "Created", accessorKey: "created_at", cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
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
          <div><Label>Version (artifact)</Label>
            <Select value={versionId} onChange={(e) => { setVersionId(e.target.value); setPicked([]); }} disabled={!agent.data}>
              <option value="">Select…</option>
              {(agent.data?.versions ?? []).map((v: any) => <option key={v.id} value={v.id}>{v.version} · {short(v.artifact_digest, 8)}</option>)}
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
              runs.data.items.map((r: any) => (
                <label key={r.id} className="flex cursor-pointer items-center gap-2 border-b border-line px-3 py-1.5 last:border-0 hover:bg-subtle">
                  <input type="checkbox" checked={picked.includes(r.id)} onChange={() => setPicked((p) => (p.includes(r.id) ? p.filter((x) => x !== r.id) : [...p, r.id]))} />
                  <Status value={r.status} /><span>{r.suite?.slug ?? r.dataset_version?.dataset}</span>
                  <span className="text-muted">pass {pct(r.pass_rate)}</span><span className="ml-auto text-faint">{ago(r.created_at)}</span>
                </label>
              ))
            )}
          </div>
        </div>
        <div><Label hint="optional, for regression rules">Baseline run</Label>
          <Select value={baseline} onChange={(e) => setBaseline(e.target.value)}>
            <option value="">None</option>
            {(baselineRuns.data?.items ?? []).filter((r: any) => r.agent_version?.id !== versionId).map((r: any) => <option key={r.id} value={r.id}>{r.agent_version?.version} · {r.suite?.slug ?? r.dataset_version?.dataset} · {ago(r.created_at)}</option>)}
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
  const text = fmt(v);
  return (
    <div className="min-w-0">
      <div className="text-[11px] text-faint">{label}</div>
      <div className={cx("mono line-clamp-2 text-[12px] break-all", tone ?? "text-muted")} title={text.length > 40 ? text : undefined}>{text}</div>
    </div>
  );
}

/** Policy rule results as a responsive list: result, rule, expected vs actual, explanation. */
export function RuleTable({ rules }: { rules: any[] }) {
  const sorted = useMemo(() => [...rules].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9)), [rules]);
  if (!sorted.length) return <Empty title="No rules match this filter" />;
  return (
    <ul className="divide-y divide-line">
      {sorted.map((r) => {
        const t = RULE_TONE[r.status] ?? RULE_TONE.NOT_APPLICABLE!;
        return (
          <li key={r.rule} className={cx("relative grid grid-cols-[minmax(0,1fr)] gap-x-5 gap-y-2 py-3 pr-4 pl-5 md:grid-cols-[minmax(170px,1fr)_minmax(0,1.15fr)] 2xl:grid-cols-[minmax(190px,0.9fr)_minmax(0,1fr)_minmax(0,1.3fr)]", t.row)}>
            <span className={cx("absolute inset-y-2 left-0 w-[3px] rounded-r", t.bar)} aria-hidden />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <Status value={r.status} />
                <span className="text-[11.5px] text-faint">{r.category} · {r.severity}</span>
              </div>
              <div className="mono mt-1 text-[12.5px] font-semibold break-all text-fg">{r.rule}</div>
            </div>
            <div className="grid min-w-0 grid-cols-2 gap-3 rounded-lg border border-line bg-panel/70 px-3 py-2">
              <RuleValue label="Expected" v={r.expected} />
              <RuleValue label="Actual" v={r.actual} tone={r.status === "FAIL" ? "font-semibold text-fail" : "text-fg"} />
            </div>
            <p className="min-w-0 text-[12.5px] leading-snug text-muted md:col-span-2 2xl:col-span-1 2xl:self-center">{r.explanation}</p>
          </li>
        );
      })}
    </ul>
  );
}

/** Checklist panel with a result summary bar and filters (issues first). */
function PolicyChecklist({ rules }: { rules: any[] }) {
  const count = (s: string) => rules.filter((r) => r.status === s).length;
  const fail = count("FAIL"), missing = count("MISSING_EVIDENCE"), inc = count("INCONCLUSIVE"), pass = count("PASS");
  const issues = fail + missing + inc;
  const [filter, setFilter] = useState<"issues" | "passed" | "all">(issues ? "issues" : "all");
  const shown = rules.filter((r) => filter === "all" || (filter === "passed" ? r.status === "PASS" || r.status === "NOT_APPLICABLE" : r.status !== "PASS" && r.status !== "NOT_APPLICABLE"));
  const seg = [[fail, "bg-fail"], [missing + inc, "bg-warn"], [pass, "bg-pass"]] as const;
  return (
    <Panel
      title="Policy checklist"
      description={`${rules.length} rules · ${pass} passed${fail ? ` · ${fail} failed` : ""}${missing ? ` · ${missing} missing evidence` : ""}${inc ? ` · ${inc} inconclusive` : ""}`}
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

export function ReleaseDetail() {
  const { id } = useParams();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["release", id], queryFn: () => api(`/releases/${id}`) });
  const [comment, setComment] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["release", id] });
  const evaluate = useMutation({ meta: { success: "Release gate evaluated", errorToast: true },  mutationFn: () => post(`/releases/${id}/evaluate`), onSuccess: refresh });
  const review = useMutation({ meta: { success: "Review recorded", errorToast: true },  mutationFn: (verdict: string) => post(`/releases/${id}/reviews`, { verdict, comment }), onSuccess: () => { setComment(""); refresh(); } });
  const exportEvidence = async () => download(`release-${id}-evidence.json`, await api(`/releases/${id}/evidence`));
  return (
    <Query q={q}>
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
                <Button onClick={() => evaluate.mutate()} disabled={evaluate.isPending}>Re-evaluate</Button>
                <Button onClick={exportEvidence} disabled={!d}><Download size={13} /> Evidence</Button>
              </>}
            />
            {(evaluate.error || review.error) && <div className="mb-3"><ErrorState error={evaluate.error ?? review.error} /></div>}
            {b && d && (
              <div className={cx("mb-4 flex items-start gap-3 rounded-lg border p-4", b.cls)}>
                <b.icon size={22} className="mt-0.5 shrink-0" />
                <div className="min-w-0">
                  <div className="text-base font-semibold">{d.decision} — {b.text}</div>
                  <div className="mt-0.5 text-fg">{d.reason}</div>
                  <div className="mt-1 text-xs text-muted">Decided {dt(d.created_at)} by the deterministic policy engine · evidence <Mono copy={d.evidence_digest}>{short(d.evidence_digest, 16)}</Mono></div>
                </div>
              </div>
            )}
            {!d && <Panel className="mb-4"><div className="text-muted">Not evaluated yet. Click Re-evaluate.</div></Panel>}
            <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
              <div className="min-w-0 space-y-4">
                {d && <PolicyChecklist rules={d.rule_results} />}
              </div>
              <div className="space-y-4">
                <Panel title="Candidate">
                  <KV items={[
                    ["Artifact digest", <Mono copy={r.artifact_digest}>{short(r.artifact_digest, 16)}</Mono>],
                    ["Version digest", <span className={cx("mono", r.artifact_digest === r.agent_version?.artifact_digest ? "text-pass" : "text-fail")}>{short(r.agent_version?.artifact_digest, 16)}</span>],
                    ["Policy", <Link className="mono hover:text-fg" to={`/policies/${r.policy?.id}`}>{r.policy?.slug} v{r.policy?.version}</Link>],
                    ["Evaluation runs", <span className="flex flex-col">{r.evaluation_run_ids.map((x: string) => <Link key={x} className="mono text-info hover:underline" to={`/runs/${x}`}>{short(x)}</Link>)}</span>],
                    ["Baseline run", r.baseline_run_id ? <Link className="mono text-info hover:underline" to={`/runs/${r.baseline_run_id}`}>{short(r.baseline_run_id)}</Link> : "—"],
                  ]} />
                </Panel>
                <ReleaseDeployments release={r} />
                <Panel title="Human review">
                  {r.reviews.length === 0 && <div className="mb-2 text-muted">No reviews.</div>}
                  <ul className="mb-3 space-y-1.5">
                    {r.reviews.map((v: any) => <li key={v.id} className="flex items-start gap-2"><Status value={v.verdict} /><div><div>{v.reviewer} <span className="text-faint">· {ago(v.created_at)}</span></div>{v.comment && <div className="text-muted">{v.comment}</div>}</div></li>)}
                  </ul>
                  {d?.decision === "REVIEW" ? (
                    <div className="space-y-2">
                      <Textarea rows={2} placeholder="Review comment" value={comment} onChange={(e) => setComment(e.target.value)} className="font-sans" />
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
                    {r.history.map((h: any) => <li key={h.id} className="flex items-center gap-2 px-3 py-1.5"><Status value={h.decision} /><span className="truncate text-muted">{h.reason}</span><span className="ml-auto shrink-0 text-xs text-faint">{ago(h.created_at)}</span></li>)}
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

