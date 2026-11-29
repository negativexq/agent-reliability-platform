import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircleIcon as CheckCircle2, PlusIcon as Plus } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { RuleTable } from "./releases";
import { Badge, Button, DataTable, ErrorState, Json, Label, Mono, PageHeader, Panel, Query, Status, Tabs, Textarea, Slot } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";

const TEMPLATE = `id: my-policy
name: My policy
risk_level: medium
required_suites: [functional]
quality:
  task_success_rate: {min: 0.95}
critical_constraints:
  unauthorized_actions: {max: 0, control: unauthorized_action}
evidence:
  minimum_repeats: 3
  require_complete_traces: true
release:
  require_human_review: false
`;

export function PoliciesPage() {
  const q = useQuery({ queryKey: ["policies"], queryFn: () => api("/policies") });
  const nav = useNavigate();
  const [creating, setCreating] = useState(false);
  const [initial, setInitial] = useState(TEMPLATE);
  const templates = useQuery({ queryKey: ["policy-templates"], queryFn: () => api("/policy-templates"), enabled: creating });
  return (
    <>
      <PageHeader title="Policies" subtitle="Versioned policy-as-code. Declarative rules only; evaluated deterministically." actions={<Button variant="primary" onClick={() => setCreating(true)}><Plus size={13} /> New policy</Button>} />
      {creating ? (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted">Start from:</span>
            <Button size="sm" variant={initial === TEMPLATE ? "primary" : undefined} onClick={() => setInitial(TEMPLATE)}>Blank</Button>
            {((templates.data as any[]) ?? []).map((t) => (
              <Button key={t.risk_level} size="sm" variant={initial === t.yaml ? "primary" : undefined} onClick={() => setInitial(t.yaml)}>{t.risk_level} risk template</Button>
            ))}
            <span className="text-xs text-faint">Risk-based starting points; thresholds are illustrative defaults, not universal standards.</span>
          </div>
          <PolicyEditor initial={initial} onDone={(id) => (id ? nav(`/policies/${id}`) : setCreating(false))} />
        </>
      ) : (
        <Panel pad={false}>
          <Query q={q}>
            {(rows: any[]) => (
              <DataTable data={rows} empty="No policies" onRowClick={(p: any) => nav(`/policies/${p.id}`)} columns={[
                { header: "Policy", accessorKey: "name", cell: ({ row }) => <div><div className="font-medium">{row.original.name}</div><div className="mono text-faint">{row.original.slug}</div></div> },
                { header: "Risk level", accessorKey: "risk_level", cell: (c) => <Status value={c.getValue()} slot="md" /> },
                { header: "Version", accessorKey: "latest_version", cell: (c) => <span className="mono">v{c.getValue()}</span> },
                { header: "Required suites", id: "s", cell: ({ row }) => <span className="flex flex-wrap gap-1">{(row.original.latest?.definition.required_suites ?? []).map((s: string) => <Badge key={s}>{s}</Badge>)}</span> },
                { header: "Human review", id: "h", cell: ({ row }) => (row.original.latest?.definition.release.require_human_review ? "required" : "—") },
                { header: "Updated", id: "u", cell: ({ row }) => ago(row.original.latest?.created_at) },
              ]} />
            )}
          </Query>
        </Panel>
      )}
    </>
  );
}

function PolicyEditor({ initial, onDone }: { initial: string; onDone: (policyId?: string) => void }) {
  const [yaml, setYaml] = useState(initial);
  const qc = useQueryClient();
  useEffect(() => setYaml(initial), [initial]);
  const validate = useMutation({ mutationFn: () => post("/policies/validate", { yaml }) });
  const save = useMutation({ meta: { success: "Policy version saved" }, 
    mutationFn: () => post("/policies", { yaml }),
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["policies"] });
      qc.invalidateQueries({ queryKey: ["policy"] });
      onDone(p.id);
    },
  });
  return (
    <Panel title="Policy YAML" actions={
      <>
        <Button size="sm" onClick={() => validate.mutate()}>Validate</Button>
        <Button size="sm" variant="primary" onClick={() => save.mutate()} disabled={save.isPending}>Save as new version</Button>
        <Button size="sm" variant="ghost" onClick={() => onDone()}>Close</Button>
      </>
    }>
      <Textarea rows={22} value={yaml} onChange={(e) => setYaml(e.target.value)} aria-label="Policy YAML" />
      <div className="mt-2 space-y-2">
        {validate.data && (validate.data.valid ? (
          <div className="flex items-center gap-1.5 text-pass"><CheckCircle2 size={14} /> Valid policy</div>
        ) : <ErrorState error={{ message: validate.data.message, details: validate.data.errors }} />)}
        {save.error && <ErrorState error={save.error} />}
        <p className="text-xs text-faint">Saving creates a new immutable version only when the definition changed. Historical release decisions keep referencing the version they used.</p>
      </div>
    </Panel>
  );
}

export function PolicyDetail() {
  const { id } = useParams();
  const [tab, setTab] = useState("rules");
  const q = useQuery({ queryKey: ["policy", id], queryFn: () => api(`/policies/${id}`) });
  return (
    <Query q={q} skeleton="page">
      {(p: any) => (
        <>
          <PageHeader crumbs={<Link to="/policies" className="hover:text-fg">Policies</Link>} title={p.name}
            subtitle={<span className="flex items-center gap-2"><Mono>{p.slug}</Mono><Status value={p.risk_level} /><span>v{p.latest_version}</span><Mono>{short(p.latest?.digest, 12)}</Mono></span>} />
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "rules", label: "Rules" }, { id: "edit", label: "Edit YAML" }, { id: "simulate", label: "Simulator" }, { id: "history", label: `History (${p.versions.length})` }]} />
          {tab === "rules" && <PolicyRules def={p.latest.definition} />}
          {tab === "edit" && <PolicyEditor initial={p.latest.source_yaml} onDone={() => setTab("rules")} />}
          {tab === "simulate" && <Simulator versionId={p.latest.id} />}
          {tab === "history" && (
            <Panel pad={false}>
              <DataTable data={p.versions} columns={[
                { header: "Version", accessorKey: "version", cell: (c) => <span className="mono">v{c.getValue()}</span> },
                { header: "Digest", accessorKey: "digest", cell: (c) => <Mono>{short(c.getValue(), 16)}</Mono> },
                { header: "Author", accessorKey: "created_by" },
                { header: "Created", accessorKey: "created_at", cell: (c) => dt(c.getValue()) },
              ]} />
            </Panel>
          )}
        </>
      )}
    </Query>
  );
}

function PolicyRules({ def }: { def: any }) {
  const rows: [string, string, string][] = [
    ...def.required_suites.map((s: string) => ["evidence", `required suite: ${s}`, "covered by executed scenarios"] as [string, string, string]),
    ...Object.entries(def.quality).map(([k, v]: any) => ["quality", k, `≥ ${v.min}${v.lower_bound_min != null ? ` (Wilson lower bound ≥ ${v.lower_bound_min})` : ""}`] as [string, string, string]),
    ...Object.entries(def.critical_constraints).map(([k, v]: any) => ["critical", k, `≤ ${v.max} failures of control ${v.control ?? k}`] as [string, string, string]),
    ...Object.entries(def.performance).map(([k, v]: any) => ["performance", k, `≤ ${v.max}`] as [string, string, string]),
    ...(def.regression.max_task_success_drop != null ? [["regression", "max_task_success_drop", `≤ ${def.regression.max_task_success_drop}${def.regression.require_baseline ? " (baseline required)" : ""}`] as [string, string, string]] : []),
    ["evidence", "minimum_repeats", `≥ ${def.evidence.minimum_repeats}`],
    ["evidence", "complete traces", def.evidence.require_complete_traces ? "required" : "optional"],
    ["evidence", "state verification", def.evidence.require_state_verification ? "required" : "optional"],
    ["release", "human review", def.release.require_human_review ? "required" : "not required"],
    ["release", "missing evidence", def.release.block_on_missing_required_evidence ? "BLOCK" : "INCONCLUSIVE"],
  ];
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[1.4fr_1fr]">
      <Panel title="Structured rules" pad={false}>
        <DataTable data={rows.map(([category, rule, expected]) => ({ category, rule, expected }))} dense columns={[
          { header: "Category", accessorKey: "category", cell: (c) => <Slot size="md"><Badge tone={c.getValue() === "critical" ? "fail" : "neutral"}>{c.getValue()}</Badge></Slot> },
          { header: "Rule", accessorKey: "rule", cell: (c) => <span className="mono">{c.getValue()}</span> },
          { header: "Requirement", accessorKey: "expected" },
        ]} />
      </Panel>
      <Panel title="Always enforced (integrity)">
        <ul className="list-disc space-y-1 pl-4 text-muted">
          <li>Release artifact digest equals the evaluated agent version digest.</li>
          <li>Every evaluation run targets the release's agent version.</li>
          <li>Runs must be completed — cancelled, failed or partial runs never pass.</li>
          <li>Infrastructure / evaluator errors and inconclusive mandatory results prevent PASS.</li>
          <li>Any critical-severity failure blocks the release.</li>
          <li>Policy risk level must cover the agent's risk level.</li>
        </ul>
        <p className="mt-3 text-xs text-faint">Thresholds are illustrative defaults, not universal reliability standards.</p>
        <div className="mt-3"><Label>Parsed definition</Label><Json value={def} maxHeight={240} /></div>
      </Panel>
    </div>
  );
}

function Simulator({ versionId }: { versionId: string }) {
  const runs = useQuery({ queryKey: ["runs", "completed"], queryFn: () => api("/evaluation-runs?status=completed&limit=50") });
  const [picked, setPicked] = useState<string[]>([]);
  const sim = useMutation({ mutationFn: () => post("/policies/simulate", { policy_version_id: versionId, evaluation_run_ids: picked }) });
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[1fr_1.4fr]">
      <Panel title="Evaluation runs" actions={<Button size="sm" variant="primary" disabled={!picked.length || sim.isPending} onClick={() => sim.mutate()}>Preview decision</Button>} pad={false}>
        <Query q={runs}>
          {(d: any) => (
            <DataTable data={d.items} dense empty="No completed runs" selected={(r: any) => picked.includes(r.id)} onRowClick={(r: any) => setPicked((p) => (p.includes(r.id) ? p.filter((x) => x !== r.id) : [...p, r.id]))} columns={[
              { header: "", id: "c", cell: ({ row }) => <input type="checkbox" readOnly checked={picked.includes(row.original.id)} /> },
              { header: "Agent", id: "a", cell: ({ row }) => <span>{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span></span> },
              { header: "Suite", id: "s", cell: ({ row }) => row.original.suite?.slug ?? row.original.dataset_version?.dataset },
              { header: "Created", accessorKey: "created_at", cell: (c) => ago(c.getValue()) },
            ]} />
          )}
        </Query>
      </Panel>
      <Panel title="Decision preview (not recorded)">
        {sim.error && <ErrorState error={sim.error} />}
        {!sim.data && !sim.error && <div className="text-muted">Pick runs of one agent version and preview what the gate would decide.</div>}
        {sim.data && (
          <div className="space-y-3">
            <div className="flex items-center gap-2"><Status value={sim.data.decision} className="h-6 text-[13px]" /><span className="text-muted">{sim.data.reason}</span></div>
            <div className="overflow-hidden rounded-lg border border-line"><RuleTable rules={sim.data.rule_results} /></div>
          </div>
        )}
      </Panel>
    </div>
  );
}
