import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { DefinitionEditor } from "../components/forms";
import { BLANK_SCENARIO, normalizeScenario, ScenarioForm, scenarioYaml, type Scenario } from "../components/ScenarioForm";
import { ApprovalBadge } from "../components/PolicyApproval";
import { TestApproval } from "../components/TestApproval";
import { Badge, Button, cx, DataTable, Dialog, ErrorState, Input, Json, Label, Mono, PageHeader, Panel, Query, Select, Sheet, Status, Tabs, Textarea } from "../components/ui";
import { api, put, post } from "../lib/api";
import { dt, short } from "../lib/format";
import { useTab } from "../lib/useTab";


export function SuitesPage() {
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: () => api("/scenarios") });
  const [tab, setTab] = useTab(["suites", "scenarios", "new"]);
  const [suiteDialog, setSuiteDialog] = useState<null | { suite?: any }>(null);
  // the suite whose approval is open is in the address, so a refused deployment can lead to it
  const [params, setParams] = useSearchParams();
  const review = params.get("review");
  const setReview = (id: string | null) => setParams((p) => { if (id) p.set("review", id); else p.delete("review"); return p; }, { replace: true });
  const reviewed = (suites.data as any[] | undefined)?.find((s) => s.id === review);
  const nav = useNavigate();
  return (
    <>
      <PageHeader title="Test suites & scenarios" subtitle="Test scenarios, each describing a situation and what the agent should do, grouped into suites." actions={<><Button onClick={() => setSuiteDialog({})}><Plus size={13} /> New suite</Button><Button variant="primary" onClick={() => setTab("new")}><Plus size={13} /> New scenario</Button></>} />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "suites", label: "Suites" }, { id: "scenarios", label: `Scenarios (${scenarios.data?.length ?? "…"})` }, { id: "new", label: "New scenario" }]} />
      {tab === "suites" && (
        <Query q={suites} empty={(d: any[]) => (d.length ? null : (
          <Panel>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="text-muted">No suites yet. A suite is the set of scenarios an evaluation run tests an agent version against.</div>
              <Button variant="primary" onClick={() => setSuiteDialog({})}><Plus size={13} /> New suite</Button>
            </div>
          </Panel>
        ))}>
          {(rows: any[]) => (
            <div className="space-y-4">
              {rows.map((s) => (
                <Panel key={s.id} title={<span className="flex flex-wrap items-center gap-x-2 gap-y-1"><span>{s.name}</span><span className="mono font-normal text-faint">{s.slug}</span><ApprovalBadge approval={s.approval} /></span>} actions={<span className="flex items-center gap-3 max-md:flex-col max-md:items-end max-md:gap-1.5"><span className="text-xs text-muted max-md:hidden">{s.scenarios.length} {s.scenarios.length === 1 ? "scenario" : "scenarios"}</span><Button size="sm" onClick={() => setReview(s.id)} aria-label={`Approval of ${s.name}`}>Approval</Button><Button size="sm" onClick={() => setSuiteDialog({ suite: s })}>Choose scenarios</Button></span>} pad={false}>
                  <ScenarioTable rows={s.scenarios} onClick={(sc) => nav(`/scenarios/${sc.id}`)} />
                </Panel>
              ))}
            </div>
          )}
        </Query>
      )}
      {tab === "scenarios" && <Panel pad={false}><Query q={scenarios}>{(rows: any[]) => <ScenarioTable rows={rows} onClick={(sc) => nav(`/scenarios/${sc.id}`)} />}</Query></Panel>}
      {tab === "new" && <ScenarioEditor initial={BLANK_SCENARIO} onSaved={(id) => nav(`/scenarios/${id}`)} />}
      <Sheet open={!!reviewed} onClose={() => setReview(null)} label="Suite approval" title={reviewed?.name} subtitle={<span className="mono">{reviewed?.slug}</span>}>
        {reviewed && <TestApproval path={`/test-suites/${reviewed.id}`} />}
      </Sheet>
      {suiteDialog && <SuiteDialog suite={suiteDialog.suite} scenarios={scenarios.data ?? []} onClose={() => setSuiteDialog(null)} />}
    </>
  );
}

const suiteSlug = (s: string) => s.toLowerCase().normalize("NFKD").replace(/[^\w\s-]/g, "").trim().replace(/[\s_]+/g, "-").replace(/-+/g, "-").slice(0, 64);

/** Creates a suite, or changes which scenarios an existing one runs (name and slug are fixed once created). */
function SuiteDialog({ suite, scenarios, onClose }: { suite?: any; scenarios: any[]; onClose: () => void }) {
  const qc = useQueryClient();
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const [name, setName] = useState("");
  const [slug, setSlug] = useState<string | null>(null);
  const [description, setDescription] = useState("");
  const [agentId, setAgentId] = useState("");
  const [filter, setFilter] = useState("");
  const [picked, setPicked] = useState<Set<string>>(() => new Set((suite?.scenarios ?? []).map((x: any) => x.id)));
  const slugOf = (id?: string) => ((agents.data as any[]) ?? []).find((a) => a.id === id)?.slug;
  const agentSlug = slugOf(agentId);
  const effSlug = slug ?? suiteSlug(name);
  const slugOk = /^[a-z0-9][a-z0-9-]{1,63}$/.test(effSlug);
  const f = filter.trim().toLowerCase();
  const shown = scenarios.filter((x) => !f || `${x.name} ${x.slug} ${(x.tags ?? []).join(" ")} ${x.category} ${slugOf(x.agent_id) ?? ""}`.toLowerCase().includes(f));
  const toggle = (id: string) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const save = useMutation({ meta: { success: suite ? "Suite updated" : "Suite created" },
    mutationFn: () => suite
      ? put(`/test-suites/${suite.id}/scenarios`, { scenario_ids: [...picked] })
      : post("/test-suites", { slug: effSlug, name: name.trim(), description, agent_id: agentId || null, scenario_ids: [...picked] }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["suites"] }); qc.invalidateQueries({ queryKey: ["test-approval"] }); onClose(); },
  });
  return (
    <Dialog open onClose={onClose} title={suite ? `Scenarios in ${suite.name}` : "New suite"} wide>
      <div className="space-y-3">
        {!suite && (
          <>
            <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
              <div><Label>Name</Label><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Booking policy" autoFocus /></div>
              <div><Label hint="lowercase, used by the CLI">Slug</Label><Input className={cx("mono", effSlug && !slugOk && "border-fail")} value={effSlug} onChange={(e) => setSlug(e.target.value)} placeholder="booking-policy" /></div>
            </div>
            <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
              <div><Label hint="optional">Description</Label><Textarea rows={2} className="text-[13px]" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this suite proves before a release" /></div>
              <div>
                <Label hint="optional">Agent</Label>
                <Select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
                  <option value="">Any agent</option>
                  {((agents.data as any[]) ?? []).map((a) => <option key={a.id} value={a.id}>{a.name} ({a.slug})</option>)}
                </Select>
              </div>
            </div>
          </>
        )}
        <div>
          <div className="mb-1 flex items-end justify-between gap-3">
            <Label hint={`${picked.size} selected`}>Scenarios</Label>
            <span className="flex gap-2 text-[12px]">
              {agentSlug && <button type="button" className="font-medium text-brand hover:underline" onClick={() => setPicked(new Set(scenarios.filter((x) => x.agent_id === agentId).map((x) => x.id)))}>Select all for {agentSlug}</button>}
              <button type="button" className="font-medium text-brand hover:underline" onClick={() => setPicked((p) => new Set([...p, ...shown.map((x) => x.id)]))}>Select shown</button>
              <button type="button" className="font-medium text-muted hover:underline" onClick={() => setPicked(new Set())}>Clear</button>
            </span>
          </div>
          <Input aria-label="Filter scenarios" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filter by name, slug, tag or category" />
          <ul className="mt-2 max-h-72 overflow-y-auto rounded-lg border border-line" aria-label="Scenarios">
            {shown.map((x) => (
              <li key={x.id} className="border-b border-line last:border-b-0">
                <label className="flex cursor-pointer items-start gap-2.5 px-3 py-2 hover:bg-subtle/60">
                  <input type="checkbox" className="mt-0.5 accent-[var(--brand)]" checked={picked.has(x.id)} onChange={() => toggle(x.id)} />
                  <span className="min-w-0">
                    <span className="block truncate text-[13px]">{x.name}</span>
                    <span className="block truncate text-[11.5px] text-faint"><span className="mono">{x.slug}</span> · {x.category}{slugOf(x.agent_id) ? <> · <span className="mono">{slugOf(x.agent_id)}</span></> : null}</span>
                  </span>
                </label>
              </li>
            ))}
            {!shown.length && <li className="px-3 py-4 text-[13px] text-muted">{scenarios.length ? "No scenario matches the filter." : "No scenarios yet. Create one first in New scenario."}</li>}
          </ul>
        </div>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2 border-t border-line pt-3">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={save.isPending || (!suite && (!name.trim() || !slugOk))} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : suite ? "Save scenarios" : "Create suite"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

function ScenarioTable({ rows, onClick }: { rows: any[]; onClick: (r: any) => void }) {
  return (
    <DataTable data={rows} dense empty="No scenarios" onRowClick={onClick} columns={[
      { header: "Scenario", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint"><span className="mono">{row.original.slug}</span> · {row.original.category}</div></div> },
      { header: "Severity", accessorKey: "severity", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
      { header: "Tags", accessorKey: "tags", meta: { width: "11rem" }, cell: (c) => <span className="flex flex-wrap gap-1">{(c.getValue() as string[]).map((t) => <Badge key={t}>{t}</Badge>)}</span> },
      { header: "Steps", accessorKey: "step_count", meta: { width: "4.5rem" }, cell: (c) => (c.getValue() === 0 ? <span className="text-muted" title="A simulated user plays the conversation">sim</span> : c.row.original.conversation_count ? <span title={`${c.getValue()} messages in ${c.row.original.conversation_count} conversations ${c.row.original.start === "in_order" ? "one after the other" : "at once"}`}>{c.getValue() as number} <span className="text-muted">/ {c.row.original.conversation_count}</span></span> : c.getValue()) },
      { header: "Assertions", accessorKey: "assertion_count", meta: { width: "6.5rem" } },
      { header: "Repeat", accessorKey: "repeat", meta: { width: "5rem" }, cell: (c) => (c.row.original.wording_count > 1 ? <span title={`${c.getValue()} for each of ${c.row.original.wording_count} wordings`}>{c.getValue()} × {c.row.original.wording_count}</span> : c.getValue()) },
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
  const [tab, setTab] = useTab(["definition", "edit", "history"]);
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
              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-2">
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
