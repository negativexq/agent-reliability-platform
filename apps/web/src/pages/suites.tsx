import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { DefinitionEditor } from "../components/forms";
import { BLANK_SCENARIO, normalizeScenario, ScenarioForm, scenarioYaml, type Scenario } from "../components/ScenarioForm";
import { Badge, Button, cx, DataTable, Json, Mono, PageHeader, Panel, Query, Status, Tabs } from "../components/ui";
import { api, put, post } from "../lib/api";
import { dt, short } from "../lib/format";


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
      {tab === "new" && <ScenarioEditor initial={BLANK_SCENARIO} onSaved={(id) => nav(`/scenarios/${id}`)} />}
    </>
  );
}

function ScenarioTable({ rows, onClick }: { rows: any[]; onClick: (r: any) => void }) {
  return (
    <DataTable data={rows} dense empty="No scenarios" onRowClick={onClick} columns={[
      { header: "Scenario", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint"><span className="mono">{row.original.slug}</span> · {row.original.category}</div></div> },
      { header: "Severity", accessorKey: "severity", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
      { header: "Tags", accessorKey: "tags", meta: { width: "11rem" }, cell: (c) => <span className="flex flex-wrap gap-1">{(c.getValue() as string[]).map((t) => <Badge key={t}>{t}</Badge>)}</span> },
      { header: "Steps", accessorKey: "step_count", meta: { width: "4.5rem" } },
      { header: "Assertions", accessorKey: "assertion_count", meta: { width: "6.5rem" } },
      { header: "Repeat", accessorKey: "repeat", meta: { width: "5rem" } },
      { header: "Version", accessorKey: "latest_version", meta: { width: "5.5rem" }, cell: (c) => <span className="mono">v{c.getValue()}</span> },
    ]} />
  );
}

function ScenarioEditor({ initial, onSaved, existingId }: { initial: Scenario; onSaved: (id: string) => void; existingId?: string }) {
  const [value, setValue] = useState<Scenario>(initial);
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Scenario saved" },
    mutationFn: (yaml: string) => (existingId ? post(`/scenarios/${existingId}/versions`, { yaml }) : put("/scenarios", { yaml })),
    onSuccess: (r) => { qc.invalidateQueries(); onSaved(r.id); },
  });
  return (
    <DefinitionEditor value={value} onChange={setValue} yamlOf={scenarioYaml} normalize={normalizeScenario} validatePath="/scenarios/validate"
      render={() => <ScenarioForm value={value} onChange={setValue} isNew={!existingId} />}
      onSave={(yaml) => save.mutate(yaml)} saving={save.isPending} saveError={save.error}
      saveLabel={existingId ? "Save new version" : "Create scenario"} />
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
                      { header: "Type", accessorKey: "type", meta: { width: "11rem" }, cell: ({ row }) => <div className="min-w-0"><div className="mono truncate" title={row.original.type}>{row.original.type}</div>{row.original.control && <div className="font-mono text-[11.5px] [overflow-wrap:anywhere] text-warn">{row.original.control}</div>}</div> },
                      { header: "Parameters", id: "p", cell: ({ row }) => { const { type, severity, control, required, description, ...rest } = row.original; return (
                        <dl className="space-y-2 py-1 whitespace-normal">
                          {Object.entries(rest).map(([k, val]) => (
                            <div key={k} className="min-w-0">
                              <dt className="mb-0.5 text-[11px] text-faint">{k.replace(/_/g, " ")}</dt>
                              <dd><ParamValue value={val} /></dd>
                            </div>
                          ))}
                        </dl>
                      ); } },
                      { header: "Severity", id: "s", meta: { width: "6.5rem" }, cell: ({ row }) => <Status value={row.original.severity ?? v.definition.severity} /> },
                    ]} />
                  </Panel>
                  <Panel title="Fixture"><Json value={v.definition.fixture} /></Panel>
                </div>
              </div>
            )}
            {tab === "edit" && <ScenarioEditor initial={s.versions[0].definition} existingId={s.id} onSaved={() => setTab("history")} />}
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

/** One assertion parameter: lists and maps as chips, scalars as plain mono text. */
function ParamValue({ value }: { value: unknown }) {
  const chip = "inline-flex max-w-full items-baseline gap-1 rounded-md border border-line bg-subtle px-1.5 py-px font-mono text-[11.5px] [overflow-wrap:anywhere]";
  const scalar = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));
  if (Array.isArray(value) && value.every((v) => v === null || typeof v !== "object")) {
    if (!value.length) return <span className="text-[12px] text-faint">none</span>;
    return <div className="flex flex-wrap gap-1">{value.map((v, i) => <span key={i} className={chip}>{scalar(v)}</span>)}</div>;
  }
  if (value && typeof value === "object" && !Array.isArray(value) && Object.values(value).every((v) => v === null || typeof v !== "object")) {
    return (
      <div className="flex flex-wrap gap-1">
        {Object.entries(value).map(([k, v]) => <span key={k} className={chip}><span className="text-faint">{k}</span><span className="text-fg">{scalar(v)}</span></span>)}
      </div>
    );
  }
  if (value && typeof value === "object") return <pre className="font-mono text-[11.5px] [overflow-wrap:anywhere] whitespace-pre-wrap text-muted">{JSON.stringify(value, null, 2)}</pre>;
  return <span className={cx("font-mono text-[12px] [overflow-wrap:anywhere]", typeof value === "string" ? "text-fg" : "text-info")}>{scalar(value)}</span>;
}
