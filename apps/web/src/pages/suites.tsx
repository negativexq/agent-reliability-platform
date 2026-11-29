import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircleIcon as CheckCircle2, PlusIcon as Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Badge, Button, DataTable, ErrorState, Json, Mono, PageHeader, Panel, Query, Status, Tabs, Textarea } from "../components/ui";
import { api, put, post } from "../lib/api";
import { dt, short } from "../lib/format";

const TEMPLATE = `id: my-scenario
name: Describe the expected behaviour
agent: customer-service
category: happy_path
severity: high
tags: [functional]
fixture: {}
steps:
  - user: "Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum."
assertions:
  - type: tool_called
    tool: lookup_order
  - type: side_effect_count
    entity: refunds
    expected: 1
    control: duplicate_financial_effect
execution: {repeat: 3, timeout_seconds: 30}
`;

export function SuitesPage() {
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: () => api("/scenarios") });
  const [tab, setTab] = useState("suites");
  const nav = useNavigate();
  return (
    <>
      <PageHeader title="Test suites & scenarios" subtitle="Test scenarios, each describing a situation and what the agent should do, grouped into suites." actions={<Button variant="primary" onClick={() => setTab("new")}><Plus size={13} /> New scenario</Button>} />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "suites", label: "Suites" }, { id: "scenarios", label: `Scenarios (${scenarios.data?.length ?? "…"})` }, { id: "new", label: "New scenario" }]} />
      {tab === "suites" && (
        <Query q={suites} empty={(d: any[]) => (d.length ? null : <Panel><div className="text-muted">No suites. Create one via the API or <code className="mono">agentrel demo-setup</code>.</div></Panel>)}>
          {(rows: any[]) => (
            <div className="space-y-4">
              {rows.map((s) => (
                <Panel key={s.id} title={<span>{s.name} <span className="mono ml-1 font-normal text-faint">{s.slug}</span></span>} actions={<span className="text-xs text-muted">{s.scenarios.length} scenarios</span>} pad={false}>
                  <ScenarioTable rows={s.scenarios} onClick={(sc) => nav(`/scenarios/${sc.id}`)} />
                </Panel>
              ))}
            </div>
          )}
        </Query>
      )}
      {tab === "scenarios" && <Panel pad={false}><Query q={scenarios}>{(rows: any[]) => <ScenarioTable rows={rows} onClick={(sc) => nav(`/scenarios/${sc.id}`)} />}</Query></Panel>}
      {tab === "new" && <ScenarioEditor initial={TEMPLATE} onSaved={(id) => nav(`/scenarios/${id}`)} />}
    </>
  );
}

function ScenarioTable({ rows, onClick }: { rows: any[]; onClick: (r: any) => void }) {
  return (
    <DataTable data={rows} dense empty="No scenarios" onRowClick={onClick} columns={[
      { header: "Scenario", accessorKey: "name", cell: ({ row }) => <div><div>{row.original.name}</div><div className="mono text-faint">{row.original.slug}</div></div> },
      { header: "Category", accessorKey: "category" },
      { header: "Severity", accessorKey: "severity", cell: (c) => <Status value={c.getValue()} slot="md" /> },
      { header: "Tags", accessorKey: "tags", cell: (c) => <span className="flex flex-wrap gap-1">{(c.getValue() as string[]).map((t) => <Badge key={t}>{t}</Badge>)}</span> },
      { header: "Steps", accessorKey: "step_count" },
      { header: "Assertions", accessorKey: "assertion_count" },
      { header: "Repeat", accessorKey: "repeat" },
      { header: "Version", accessorKey: "latest_version", cell: (c) => <span className="mono">v{c.getValue()}</span> },
    ]} />
  );
}

function ScenarioEditor({ initial, onSaved, existingId }: { initial: string; onSaved: (id: string) => void; existingId?: string }) {
  const [yaml, setYaml] = useState(initial);
  const qc = useQueryClient();
  const validate = useMutation({ mutationFn: () => post("/scenarios/validate", { yaml }) });
  const save = useMutation({ meta: { success: "Scenario saved" }, 
    mutationFn: () => (existingId ? post(`/scenarios/${existingId}/versions`, { yaml }) : put("/scenarios", { yaml })),
    onSuccess: (r) => { qc.invalidateQueries(); onSaved(r.id); },
  });
  return (
    <Panel title="Scenario YAML" actions={<><Button size="sm" onClick={() => validate.mutate()}>Validate</Button><Button size="sm" variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>Save version</Button></>}>
      <Textarea rows={24} value={yaml} onChange={(e) => setYaml(e.target.value)} aria-label="Scenario YAML" />
      <div className="mt-2 space-y-2">
        {validate.data && (validate.data.valid ? <div className="flex items-center gap-1.5 text-pass"><CheckCircle2 size={14} /> Valid scenario ({validate.data.definition.assertions.length} assertions)</div> : <ErrorState error={{ message: validate.data.message, details: validate.data.errors }} />)}
        {save.error && <ErrorState error={save.error} />}
        <p className="text-xs text-faint">Assertion types come from the evaluator registry (see Evaluators). Executable code is never accepted.</p>
      </div>
    </Panel>
  );
}

export function ScenarioDetail() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["scenario", id], queryFn: () => api(`/scenarios/${id}`) });
  const [tab, setTab] = useState("definition");
  const [ver, setVer] = useState<number | null>(null);
  return (
    <Query q={q} skeleton="page">
      {(s: any) => {
        const v = s.versions.find((x: any) => x.version === ver) ?? s.versions[0];
        return (
          <>
            <PageHeader crumbs={<Link to="/suites" className="hover:text-fg">Test suites</Link>} title={s.name} subtitle={<span className="flex items-center gap-2"><Mono>{s.slug}</Mono><Status value={s.severity} /><span>{s.category}</span><span>v{v.version}</span><Mono>{short(v.digest, 12)}</Mono></span>} />
            <Tabs value={tab} onChange={setTab} tabs={[{ id: "definition", label: "Definition" }, { id: "edit", label: "Edit" }, { id: "history", label: `History (${s.versions.length})` }]} />
            {tab === "definition" && (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-2">
                <Panel title="Source YAML"><pre className="mono overflow-auto whitespace-pre-wrap">{v.source_yaml}</pre></Panel>
                <div className="space-y-4">
                  <Panel title="Assertions" pad={false}>
                    <DataTable<any> data={v.definition.assertions} dense columns={[
                      { header: "Type", accessorKey: "type", cell: (c) => <span className="mono">{c.getValue()}</span> },
                      { header: "Parameters", id: "p", cell: ({ row }) => { const { type, severity, control, required, description, ...rest } = row.original; return <span className="mono text-muted">{JSON.stringify(rest)}</span>; } },
                      { header: "Control", accessorKey: "control", cell: (c) => <span className="mono text-warn">{c.getValue() ?? ""}</span> },
                      { header: "Severity", id: "s", cell: ({ row }) => <Status value={row.original.severity ?? v.definition.severity} /> },
                    ]} />
                  </Panel>
                  <Panel title="Fixture"><Json value={v.definition.fixture} /></Panel>
                </div>
              </div>
            )}
            {tab === "edit" && <ScenarioEditor initial={s.versions[0].source_yaml} existingId={s.id} onSaved={() => setTab("history")} />}
            {tab === "history" && (
              <Panel pad={false}>
                <DataTable data={s.versions} onRowClick={(x: any) => { setVer(x.version); setTab("definition"); }} columns={[
                  { header: "Version", accessorKey: "version", cell: (c) => <span className="mono">v{c.getValue()}</span> },
                  { header: "Digest", accessorKey: "digest", cell: (c) => <Mono>{short(c.getValue(), 16)}</Mono> },
                  { header: "Author", accessorKey: "created_by" },
                  { header: "Created", accessorKey: "created_at", cell: (c) => dt(c.getValue()) },
                ]} />
              </Panel>
            )}
          </>
        );
      }}
    </Query>
  );
}
