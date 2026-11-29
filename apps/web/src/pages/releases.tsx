import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DownloadSimpleIcon as Download, PlusIcon as Plus, ShieldWarningIcon as ShieldAlert, ShieldCheckIcon as ShieldCheck, ShieldIcon as ShieldQuestion } from "@phosphor-icons/react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Button, cx, DataTable, Dialog, ErrorState, KV, Label, Mono, PageHeader, Panel, Query, Select, Status, Textarea,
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

export function RuleTable({ rules }: { rules: any[] }) {
  const sorted = useMemo(() => [...rules].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9)), [rules]);
  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full text-left">
        <thead><tr className="border-b border-line text-xs text-muted"><th className="px-2.5 py-1.5">Result</th><th className="px-2.5 py-1.5">Rule</th><th className="px-2.5 py-1.5">Expected</th><th className="px-2.5 py-1.5">Actual</th><th className="px-2.5 py-1.5">Explanation</th></tr></thead>
        <tbody>
          {sorted.map((r) => (
            <tr key={r.rule} className={cx("border-b border-line align-top last:border-0", r.status === "FAIL" && "bg-fail/5")}>
              <td className="px-2.5 py-1.5"><Status value={r.status} /></td>
              <td className="px-2.5 py-1.5"><div className="mono">{r.rule}</div><div className="text-xs text-faint">{r.category} · {r.severity}</div></td>
              <td className="mono px-2.5 py-1.5 text-muted">{fmt(r.expected)}</td>
              <td className={cx("mono px-2.5 py-1.5", r.status === "FAIL" && "font-medium text-fail")}>{fmt(r.actual)}</td>
              <td className="px-2.5 py-1.5 text-muted">{r.explanation}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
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
        const blocking = (d?.rule_results ?? []).filter((x: any) => x.status === "FAIL");
        const missing = (d?.rule_results ?? []).filter((x: any) => x.status === "MISSING_EVIDENCE");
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
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(300px,1fr)]">
              <div className="space-y-4">
                {blocking.length > 0 && (
                  <Panel title={<span className="text-fail">Blocking rules ({blocking.length})</span>}>
                    <ul className="space-y-1.5">
                      {blocking.map((x: any) => <li key={x.rule}><span className="mono font-medium">{x.rule}</span> <span className="text-muted">expected {fmt(x.expected)}, actual <span className="text-fail">{fmt(x.actual)}</span> — {x.explanation}</span></li>)}
                    </ul>
                  </Panel>
                )}
                {missing.length > 0 && (
                  <Panel title={<span className="text-warn">Missing evidence ({missing.length})</span>}>
                    <ul className="space-y-1">{missing.map((x: any) => <li key={x.rule}><span className="mono">{x.rule}</span> <span className="text-muted">— {x.explanation}</span></li>)}</ul>
                  </Panel>
                )}
                {d && <Panel title="Policy checklist" pad={false}><div className="p-3"><RuleTable rules={d.rule_results} /></div></Panel>}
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

