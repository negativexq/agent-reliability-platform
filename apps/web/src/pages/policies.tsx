import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus } from "@phosphor-icons/react";
import { type ReactNode, useState } from "react";
import { DefinitionEditor } from "../components/forms";
import { ApprovalBadge, PolicyApproval } from "../components/PolicyApproval";
import { BLANK_POLICY, normalizePolicy, PolicyForm, policyYaml, type Policy } from "../components/PolicyForm";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { RuleTable } from "./releases";
import { Badge, Button, DataTable, FilterChips, ErrorState, Json, Label, Mono, PageHeader, Panel, Query, Status, Tabs, Slot } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";
import { useTab, withParam } from "../lib/useTab";


export function PoliciesPage() {
  const q = useQuery({ queryKey: ["policies"], queryFn: () => api("/policies") });
  const nav = useNavigate();
  const [creating, setCreating] = useState(false);
  const [initial, setInitial] = useState<{ key: string; def: Policy }>({ key: "blank", def: BLANK_POLICY });
  const templates = useQuery({ queryKey: ["policy-templates"], queryFn: () => api("/policy-templates"), enabled: creating });
  const [picked, setPicked] = useState("blank");
  // The choice switches at once; the template's definition follows when the server has read it.
  const pick = async (key: string) => {
    setPicked(key);
    if (key === "blank") { setInitial({ key, def: BLANK_POLICY }); return; }
    const t = ((templates.data as any[]) ?? []).find((x) => x.risk_level === key);
    const r = t ? await post("/policies/validate", { yaml: t.yaml }) : null;
    if (r?.valid) setInitial({ key, def: { ...r.definition, id: "", name: "" } });
  };
  return (
    <>
      <PageHeader title="Policies" subtitle="The rules a release must meet before it can ship." actions={!creating && <Button variant="primary" onClick={() => setCreating(true)}><Plus size={13} /> New policy</Button>} />
      {creating ? (
        <>
          <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted">Start from</span>
            <FilterChips label="Start from" value={picked} onChange={pick}
              options={["blank", ...((templates.data as any[]) ?? []).map((t) => t.risk_level as string)]}
              render={(k) => (k === "blank" ? "Blank" : `${k[0]!.toUpperCase()}${k.slice(1)} risk template`)} />
            <span className="text-xs text-faint">Thresholds in templates are illustrative starting points, not universal standards.</span>
            <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setCreating(false)}>Cancel</Button>
          </div>
          <PolicyEditor key={initial.key} initial={initial.def} isNew onDone={(id) => (id ? nav(`/policies/${id}`) : setCreating(false))} />
        </>
      ) : (
        <Panel pad={false}>
          <Query q={q}>
            {(rows: any[]) => (
              <DataTable data={rows} empty="No policies" rowHref={(p: any) => `/policies/${p.id}`} columns={[
                { header: "Policy", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><div className="mono truncate text-faint">{row.original.slug}</div></div> },
                { header: "Risk level", accessorKey: "risk_level", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
                { header: "Version", accessorKey: "latest_version", meta: { width: "10rem", hideBelow: "lg" }, cell: ({ row }) => <span className="flex items-center gap-2"><span className="mono">v{row.original.latest_version}</span><ApprovalBadge approval={row.original.latest?.approval} /></span> },
                { header: "Required suites", id: "s", meta: { width: "14rem" }, cell: ({ row }) => <span className="flex flex-wrap gap-1">{(row.original.latest?.definition.required_suites ?? []).map((s: string) => <Badge key={s}>{s}</Badge>)}</span> },
                { header: "Human review", id: "h", meta: { width: "8rem", hideBelow: "xl" }, cell: ({ row }) => (row.original.latest?.definition.release.require_human_review ? "required" : "—") },
                { header: "Updated", id: "u", meta: { width: "6.5rem", hideBelow: "xl" }, cell: ({ row }) => <span className="whitespace-nowrap">{ago(row.original.latest?.created_at)}</span> },
              ]} />
            )}
          </Query>
        </Panel>
      )}
    </>
  );
}

function PolicyEditor({ initial, onDone, isNew }: { initial: Policy; onDone: (policyId?: string) => void; isNew?: boolean }) {
  const [value, setValue] = useState<Policy>(initial);
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Policy version saved" },
    mutationFn: (yaml: string) => post("/policies", { yaml }),
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["policies"] });
      qc.invalidateQueries({ queryKey: ["policy"] });
      onDone(p.id);
    },
  });
  return (
    <DefinitionEditor value={value} onChange={setValue} yamlOf={policyYaml} normalize={normalizePolicy} validatePath="/policies/validate"
      render={() => <PolicyForm value={value} onChange={setValue} isNew={isNew} />}
      onSave={(yaml) => save.mutate(yaml)} saving={save.isPending} saveError={save.error}
      saveLabel={isNew ? "Create policy" : "Save new version"} />
  );
}

export function PolicyDetail() {
  const { id } = useParams();
  const [tab, setTab] = useTab(["rules", "edit", "simulate", "history"]);
  const [params, setParams] = useSearchParams();
  const q = useQuery({ queryKey: ["policy", id], queryFn: () => api(`/policies/${id}`) });
  return (
    <Query q={q} skeleton="page">
      {(p: any) => {
        // `?version=` opens an older version: a release is decided under one, and that one is approved
        const shown = p.versions.find((v: any) => String(v.version) === params.get("version")) ?? p.versions[0];
        const old = shown.version !== p.latest_version;
        return (
        <>
          <PageHeader crumbs={<Link to="/policies" className="hover:text-fg">Policies</Link>} title={p.name}
            subtitle={<span className="flex flex-wrap items-center gap-2"><Mono>{p.slug}</Mono><Status value={p.risk_level} /><span>v{p.latest_version}</span><Mono>{short(p.latest?.digest, 12)}</Mono><ApprovalBadge approval={p.latest?.approval} /></span>} />
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "rules", label: "Rules" }, { id: "edit", label: "Edit" }, { id: "simulate", label: "Simulator" }, { id: "history", label: `History (${p.versions.length})` }]} />
          {tab === "rules" && (
            <>
              {old && (
                <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-line bg-subtle/50 px-4 py-2.5">
                  <span>You are reading version {shown.version}. The latest is version {p.latest_version}.</span>
                  <button className="text-info hover:underline" onClick={() => setParams((s) => withParam(s, "version", null), { replace: true })}>Show the latest</button>
                </div>
              )}
              <PolicyRules def={shown.definition} approval={<PolicyApproval key={shown.id} version={shown} versions={p.versions} />} />
            </>
          )}
          {tab === "edit" && <PolicyEditor initial={p.latest.definition} onDone={() => setTab("rules")} />}
          {tab === "simulate" && <Simulator versionId={p.latest.id} />}
          {tab === "history" && (
            <Panel pad={false}>
              <DataTable data={p.versions} rowHref={(v: any) => `/policies/${p.id}?version=${v.version}`} columns={[
                { header: "Version", accessorKey: "version", meta: { width: "5.5rem", narrow: "4.25rem" }, cell: (c) => <span className="mono">v{c.getValue()}</span> },
                { header: "Approval", id: "a", cell: ({ row }) => row.original.approval
                  ? <span className="flex min-w-0 items-center gap-2"><ApprovalBadge approval={row.original.approval} /><span className="min-w-0 truncate text-muted max-md:hidden" title={row.original.approval.reviewer}>{row.original.approval.reviewer}</span></span>
                  : <ApprovalBadge approval={null} /> },
                { header: "Digest", accessorKey: "digest", meta: { width: "11rem", hideBelow: "lg" }, cell: (c) => <Mono>{short(c.getValue(), 16)}</Mono> },
                { header: "Author", accessorKey: "created_by", meta: { hideBelow: "md" }, cell: (c) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
                { header: "Created", accessorKey: "created_at", meta: { width: "10.5rem" }, cell: (c) => <span className="whitespace-nowrap">{dt(c.getValue())}</span> },
              ]} />
            </Panel>
          )}
        </>
        );
      }}
    </Query>
  );
}

function PolicyRules({ def, approval }: { def: any; approval: ReactNode }) {
  const rows: [string, string, string][] = [
    ...def.required_suites.map((s: string) => ["evidence", `required suite: ${s}`, "covered by executed scenarios"] as [string, string, string]),
    ...Object.entries(def.quality).map(([k, v]: any) => ["quality", k, `≥ ${v.min}${v.lower_bound_min != null ? ` (${v.interval === "scenario_bootstrap" ? "lower bound over scenarios" : "Wilson lower bound"} ≥ ${v.lower_bound_min})` : ""}`] as [string, string, string]),
    ...(def.consistency ? [["quality", "consistency", `pass^${def.consistency.k} ≥ ${def.consistency.min}`] as [string, string, string]] : []),
    ...Object.entries(def.critical_constraints).map(([k, v]: any) => ["critical", k, `≤ ${v.max} failures of control ${v.control ?? k}${v.min_cases > 1 ? `, checked in ≥ ${v.min_cases} scenarios` : ""}${v.cover?.length ? `, including ${v.cover.join(", ")}` : ""}`] as [string, string, string]),
    ...Object.entries(def.performance).map(([k, v]: any) => ["performance", k, `≤ ${v.max}`] as [string, string, string]),
    ...(def.regression.max_task_success_drop != null ? [["regression", "max_task_success_drop", `≤ ${def.regression.max_task_success_drop}${def.regression.require_baseline ? " (baseline required)" : ""}`] as [string, string, string]] : []),
    ...Object.entries(def.category_success_rate ?? {}).map(([k, v]: any) => ["quality", `category: ${k}`, `≥ ${v.min}${v.lower_bound_min != null ? ` (Wilson lower bound ≥ ${v.lower_bound_min})` : ""}`] as [string, string, string]),
    ...(def.security?.required_categories?.length ? [["security", "required categories", def.security.required_categories.map((c: string) => c.replaceAll("_", " ")).join(", ")] as [string, string, string]] : []),
    ...(def.security?.required_owasp_agentic?.length ? [["security", "OWASP agentic risks", def.security.required_owasp_agentic.join(", ")] as [string, string, string]] : []),
    ...Object.entries(def.security?.max_findings ?? {}).map(([k, v]: any) => ["security", `${k} findings`, `≤ ${v}`] as [string, string, string]),
    ...(def.security?.require_guardrail_policy ? [["security", "guardrail policy", "required"] as [string, string, string]] : []),
    ...(def.security?.require_canary_log_scan ? [["security", "canary log scan", "required, no planted secret found"] as [string, string, string]] : []),
    ...(def.security?.require_stable_tool_definitions ? [["security", "tool definitions", "unchanged under the version"] as [string, string, string]] : []),
    ...(def.judges?.require_calibration ? [["judges", "calibration", [def.judges.min_agreement != null && `agreement ≥ ${def.judges.min_agreement}`, def.judges.min_kappa != null && `κ ≥ ${def.judges.min_kappa}`, def.judges.max_false_pass_rate != null && `false passes ≤ ${def.judges.max_false_pass_rate}`, `${def.judges.min_items}+ labelled items`].filter(Boolean).join(", ")] as [string, string, string]] : []),
    ...(def.mutation?.required || def.mutation?.min_score != null ? [["mutation", "mutation run", `${def.mutation.required ? "required" : "optional"}${def.mutation.min_score != null ? `, mutants caught ≥ ${def.mutation.min_score}` : ""}`] as [string, string, string]] : []),
    ...Object.entries(def.mutation?.categories ?? {}).map(([k, v]: any) => ["mutation", `mutants: ${k}`, `caught ≥ ${v.min_score}`] as [string, string, string]),
    ["evidence", "minimum_repeats", `≥ ${def.evidence.minimum_repeats}`],
    ...(def.evidence.minimum_executions > 1 ? [["evidence", "minimum_executions", `≥ ${def.evidence.minimum_executions}`] as [string, string, string]] : []),
    ["evidence", "complete traces", def.evidence.require_complete_traces ? "required" : "optional"],
    ["evidence", "state verification", def.evidence.require_state_verification ? "required" : "optional"],
    ...(def.evidence.require_all_runs ? [["evidence", "runs of the version", "none left out"] as [string, string, string]] : []),
    ...(def.evidence.require_work_shown ? [["evidence", "done work", "shown for every tool that changes something"] as [string, string, string]] : []),
    ["release", "human review", def.release.require_human_review ? "required" : "not required"],
    ["release", "missing evidence", def.release.block_on_missing_required_evidence ? "BLOCK" : "INCONCLUSIVE"],
    ...(def.release.require_artifact_provenance ? [["release", "artifact provenance", "required"] as [string, string, string]] : []),
  ];
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <Panel title="Structured rules" pad={false} className="max-xl:order-2">
        <DataTable data={rows.map(([category, rule, expected]) => ({ category, rule, expected }))} dense columns={[
          { header: "Category", accessorKey: "category", meta: { width: "8.5rem" }, cell: (c) => <Slot size="md"><Badge tone={c.getValue() === "critical" ? "fail" : "neutral"}>{c.getValue()}</Badge></Slot> },
          { header: "Rule", accessorKey: "rule", meta: { width: "13rem" }, cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
          { header: "Requirement", accessorKey: "expected", cell: (c) => <span className="break-words">{c.getValue()}</span> },
        ]} />
      </Panel>
      <div className="max-xl:contents xl:space-y-4">
      <div className="max-xl:order-1">{approval}</div>
      <Panel title="Always enforced (integrity)" className="max-xl:order-3">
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
    </div>
  );
}

function Simulator({ versionId }: { versionId: string }) {
  const runs = useQuery({ queryKey: ["runs", "completed"], queryFn: () => api("/evaluation-runs?status=completed&limit=50") });
  const [picked, setPicked] = useState<string[]>([]);
  const sim = useMutation({ mutationFn: () => post("/policies/simulate", { policy_version_id: versionId, evaluation_run_ids: picked }) });
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[1fr_1.4fr]">
      <Panel title="Evaluation runs" actions={<Button size="sm" variant="primary" disabled={!picked.length || sim.isPending} onClick={() => sim.mutate()}>Preview decision</Button>} pad={false}>
        <Query q={runs}>
          {(d: any) => (
            <DataTable data={d.items} dense empty="No completed runs" selected={(r: any) => picked.includes(r.id)} onRowClick={(r: any) => setPicked((p) => (p.includes(r.id) ? p.filter((x) => x !== r.id) : [...p, r.id]))} columns={[
              { header: "", id: "c", meta: { width: "3rem" }, cell: ({ row }) => <input type="checkbox" readOnly checked={picked.includes(row.original.id)} /> },
              { header: "Run", id: "a", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name ?? row.original.suite?.slug}</div><div className="truncate text-[11.5px] text-faint">{row.original.agent?.slug}<span className="mono">@{row.original.agent_version?.version}</span>{row.original.critical_failures ? <span className="text-fail"> · {row.original.critical_failures} critical</span> : null}</div></div> },
              { header: "Suite", id: "s", meta: { width: "10rem", hideBelow: "lg" }, cell: ({ row }) => <span className="block truncate">{row.original.suite?.slug ?? row.original.dataset_version?.dataset}</span> },
              { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap">{ago(c.getValue())}</span> },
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
