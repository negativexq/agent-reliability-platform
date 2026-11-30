import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveIcon, ArrowCounterClockwiseIcon, PlayIcon as Play, PlusIcon as Plus, RobotIcon, TrashIcon } from "@phosphor-icons/react";
import { lazy, Suspense, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Button, confirmAction, DataTable, Empty, FilterChips, Json, KV, Mono, PageHeader, Panel, Progress, Query, Select, Status, Tabs } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, pct, short } from "../lib/format";

// Dialogs carry the form and validation libraries; load them when one is opened.
const RegisterAgentDialog = lazy(() => import("../components/AgentDialogs").then((m) => ({ default: m.RegisterAgentDialog })));
const NewVersionDialog = lazy(() => import("../components/AgentDialogs").then((m) => ({ default: m.NewVersionDialog })));
const RunDialog = lazy(() => import("../components/RunDialog").then((m) => ({ default: m.RunDialog })));

export function AgentsPage() {
  const [risk, setRisk] = useState("");
  const [show, setShow] = useState<"active" | "archived">("active");
  const params = new URLSearchParams({ ...(risk ? { risk } : {}), ...(show === "archived" ? { archived: "true" } : {}) }).toString();
  const q = useQuery({ queryKey: ["agents", risk, show], queryFn: () => api(`/agents${params ? `?${params}` : ""}`) });
  const [register, setRegister] = useState(false);
  return (
    <>
      <PageHeader
        title="Agents"
        subtitle="The agents you test, and every version you have registered."
        actions={
          <>
            <FilterChips label="Show" options={["active", "archived"] as const} value={show} onChange={setShow} render={(v) => (v === "active" ? "Active" : "Archived")} />
            <Select value={risk} onChange={(e) => setRisk(e.target.value)} className="w-36" aria-label="Risk level">
              <option value="">All risk levels</option>
              {["low", "medium", "high", "critical"].map((r) => <option key={r}>{r}</option>)}
            </Select>
            <Button variant="primary" onClick={() => setRegister(true)}><Plus size={13} weight="bold" /> Register agent</Button>
          </>
        }
      />
      {register && <Suspense fallback={null}><RegisterAgentDialog onClose={() => setRegister(false)} /></Suspense>}
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => rows.length === 0 && !risk && show === "active" ? (
            <Empty title="No agents yet" icon={RobotIcon}>
              Register the agent you want to test: give it a name, then point the platform at its HTTP endpoint or SDK server.
              <div className="mt-3"><Button variant="primary" onClick={() => setRegister(true)}><Plus size={13} weight="bold" /> Register agent</Button></div>
            </Empty>
          ) : (
            <DataTable
              data={rows}
              empty={show === "archived" ? "No archived agents." : "No agents match this risk level."}
              rowHref={(a: any) => `/agents/${a.id}`}
              columns={[
                { header: "Agent", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint"><span className="mono">{row.original.slug}</span> · {row.original.agent_type} · {row.original.framework}</div></div> },
                { header: "Risk", accessorKey: "risk_level", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
                { header: "Owner", accessorKey: "team", meta: { width: "8rem" }, cell: (c) => <span className="block truncate">{c.getValue()}</span> },
                { header: "Versions", accessorKey: "version_count", meta: { width: "5.5rem" } },
                { header: "Latest", accessorKey: "latest_version", meta: { width: "6rem" }, cell: (c) => <span className="mono">{c.getValue() ?? "—"}</span> },
                { header: "Last run", id: "run", meta: { width: "6rem" }, cell: ({ row }) => <Status value={row.original.last_run?.status} /> },
                { header: "Release", accessorKey: "release_status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
              ]}
            />
          )}
        </Query>
      </Panel>
    </>
  );
}

export function AgentDetail() {
  const { id } = useParams();
  const [tab, setTab] = useState("overview");
  const [runOpen, setRunOpen] = useState(false);
  const [versionId, setVersionId] = useState<string>("");
  const [newVersion, setNewVersion] = useState(false);
  const q = useQuery({ queryKey: ["agent", id], queryFn: () => api(`/agents/${id}`) });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const isAdmin = (me.data as any)?.role === "admin";
  const qc = useQueryClient();
  const nav = useNavigate();
  const done = () => { qc.invalidateQueries({ queryKey: ["agents"] }); qc.invalidateQueries({ queryKey: ["agent", id] }); qc.invalidateQueries({ queryKey: ["agents-lite"] }); };
  const archive = useMutation({ meta: { success: "Agent archived", errorToast: true }, mutationFn: () => post(`/agents/${id}/archive`), onSuccess: done });
  const restore = useMutation({ meta: { success: "Agent restored", errorToast: true }, mutationFn: () => post(`/agents/${id}/restore`), onSuccess: done });
  const remove = useMutation({ meta: { success: "Agent deleted", errorToast: true }, mutationFn: () => api(`/agents/${id}`, { method: "DELETE" }), onSuccess: () => { done(); nav("/agents"); } });
  async function removeAgent(a: any) {
    if (a.versions.length === 0) {
      if (await confirmAction({ title: `Delete ${a.name}?`, body: "It has no versions yet, so nothing else refers to it. This cannot be undone.", confirmLabel: "Delete agent" })) remove.mutate();
    } else if (await confirmAction({ title: `Archive ${a.name}?`, body: `It disappears from agent lists and pickers. Its ${a.versions.length} version${a.versions.length > 1 ? "s" : ""}, runs and release decisions stay on record, and you can restore it any time.`, confirmLabel: "Archive agent", tone: "primary" })) archive.mutate();
  }
  const runs = useQuery({ queryKey: ["runs", "agent", id], queryFn: () => api(`/evaluation-runs?agent_id=${id}`), enabled: tab === "evaluations" || tab === "overview" });
  const releases = useQuery({ queryKey: ["releases", "agent", id], queryFn: () => api(`/releases?agent_id=${id}`), enabled: tab === "releases" });
  return (
    <Query q={q} skeleton="page">
      {(a: any) => {
        const version = a.versions.find((v: any) => v.id === versionId) ?? a.versions[0];
        return (
          <>
            <PageHeader
              crumbs={<Link to="/agents" className="hover:text-fg">Agents</Link>}
              title={a.name}
              subtitle={<span className="flex items-center gap-2"><Mono>{a.slug}</Mono><Status value={a.risk_level} /><span>{a.agent_type}</span><span className="text-faint">·</span><span>{a.team}</span></span>}
              actions={
                <>
                  {a.versions.length > 0 && (
                    <Select value={version?.id} onChange={(e) => setVersionId(e.target.value)} className="w-40" aria-label="Version">
                      {a.versions.map((v: any) => <option key={v.id} value={v.id}>v{v.version}</option>)}
                    </Select>
                  )}
                  {isAdmin && !a.archived_at && (
                    <Button variant="ghost" onClick={() => removeAgent(a)} disabled={archive.isPending || remove.isPending}>
                      {a.versions.length ? <><ArchiveIcon size={13} /> Archive</> : <><TrashIcon size={13} /> Delete</>}
                    </Button>
                  )}
                  <Button onClick={() => setNewVersion(true)}><Plus size={13} weight="bold" /> New version</Button>
                  <Button variant="primary" disabled={!a.versions.length} onClick={() => setRunOpen(true)}><Play size={13} /> Run evaluation</Button>
                </>
              }
            />
            {a.archived_at && (
              <div className="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-warn/30 bg-warn/8 px-4 py-2.5 text-[13px]" role="status">
                <ArchiveIcon size={15} className="text-warn" />
                <span>Archived {ago(a.archived_at)}. It is hidden from agent lists and pickers; its history stays on record.</span>
                {isAdmin && <Button size="sm" className="ml-auto" onClick={() => restore.mutate()} disabled={restore.isPending}><ArrowCounterClockwiseIcon size={12} /> Restore</Button>}
              </div>
            )}
            {newVersion && <Suspense fallback={null}><NewVersionDialog agent={a} onClose={() => setNewVersion(false)} onCreated={(vid) => setVersionId(vid)} /></Suspense>}
            <Tabs value={tab} onChange={setTab} tabs={[
              { id: "overview", label: "Overview" },
              { id: "versions", label: `Versions (${a.versions.length})` },
              { id: "contract", label: "Contract & tools" },
              { id: "evaluations", label: "Evaluations" },
              { id: "releases", label: "Releases" },
            ]} />
            {tab === "overview" && (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[1fr_1.4fr]">
                <Panel title="Agent">
                  <KV items={[
                    ["Description", a.description || "—"], ["Owner", a.owner], ["Domain", a.domain],
                    ["Framework", a.framework], ["Integration", a.integration_method],
                    ["Release status", <Status value={a.release_status} />], ["Created", dt(a.created_at)],
                  ]} />
                </Panel>
                {version ? (
                  <Panel title={<>Version <span className="mono">{version.version}</span></>}>
                    <KV items={[
                      ["Artifact digest", <Mono copy={version.artifact_digest}>{short(version.artifact_digest, 16)}</Mono>],
                      ["Model", <span className="mono">{version.model_identifier ?? "—"}</span>],
                      ["Prompt version", <span className="mono">{version.prompt_version ?? "—"}</span>],
                      ["Agent config", <span className="mono">{JSON.stringify(version.agent_config)}</span>],
                      ["Source commit", <span className="mono">{version.source_commit ?? "—"}</span>],
                      ["Capabilities", <span className="flex flex-wrap gap-1">{Object.entries(version.capabilities).map(([k, v]) => v === true ? <span key={k} className="mono rounded bg-subtle px-1">{k}</span> : null)}</span>],
                      ["Notes", version.notes || "—"], ["Created", `${dt(version.created_at)} by ${version.created_by}`],
                    ]} />
                  </Panel>
                ) : <Panel title="Versions">No versions yet.</Panel>}
              </div>
            )}
            {tab === "versions" && (
              <Panel pad={false}>
                <DataTable
                  data={a.versions}
                  onRowClick={(v: any) => { setVersionId(v.id); setTab("overview"); }}
                  columns={[
                    { header: "Version", accessorKey: "version", meta: { width: "7rem" }, cell: (c) => <span className="mono font-medium">{c.getValue()}</span> },
                    { header: "Agent config", accessorKey: "agent_config", cell: (c) => <span className="mono block truncate text-muted" title={JSON.stringify(c.getValue())}>{JSON.stringify(c.getValue())}</span> },
                    { header: "Digest", accessorKey: "artifact_digest", meta: { width: "9rem" }, cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
                    { header: "Notes", accessorKey: "notes", cell: (c) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
                    { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap">{ago(c.getValue())}</span> },
                  ]}
                />
              </Panel>
            )}
            {tab === "contract" && version && (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-2">
                <Panel title="Contract"><Json value={version.contract} /></Panel>
                <Panel title="Tool schemas"><Json value={version.tool_schemas} /></Panel>
                <Panel title="Adapter configuration" className="lg:col-span-2"><Json value={version.adapter_config} /></Panel>
              </div>
            )}
            {tab === "evaluations" && (
              <Panel pad={false}>
                <Query q={runs}>
                  {(d: any) => (
                    <DataTable data={d.items} empty="No evaluation runs" rowHref={(r: any) => `/runs/${r.id}`} columns={[
                      { header: "Version", id: "v", meta: { width: "6.5rem" }, cell: ({ row }) => <span className="mono">{row.original.agent_version?.version}</span> },
                      { header: "Suite / dataset", id: "s", cell: ({ row }) => <span className="block truncate">{row.original.suite?.slug ?? `${row.original.dataset_version?.dataset} v${row.original.dataset_version?.version}`}</span> },
                      { header: "Status", accessorKey: "status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                      { header: "Progress", id: "p", meta: { width: "10rem" }, cell: ({ row }) => <div className="w-32"><Progress counts={row.original.progress} total={row.original.total_executions} /></div> },
                      { header: "Pass rate", accessorKey: "pass_rate", meta: { width: "6.5rem" }, cell: (c) => pct(c.getValue()) },
                      { header: "Critical", accessorKey: "critical_failures", meta: { width: "5.5rem" } },
                      { header: "Created", accessorKey: "created_at", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap">{ago(c.getValue())}</span> },
                    ]} />
                  )}
                </Query>
              </Panel>
            )}
            {tab === "releases" && (
              <Panel pad={false}>
                <Query q={releases}>
                  {(rows: any[]) => (
                    <DataTable data={rows} empty="No releases" rowHref={(r: any) => `/releases/${r.id}`} columns={[
                      { header: "Release", accessorKey: "name", cell: (c) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
                      { header: "Version", id: "v", meta: { width: "6.5rem" }, cell: ({ row }) => <span className="mono">{row.original.agent_version?.version}</span> },
                      { header: "Policy", id: "p", meta: { width: "11rem" }, cell: ({ row }) => <span className="mono block truncate">{row.original.policy?.slug} v{row.original.policy?.version}</span> },
                      { header: "Decision", id: "d", cell: ({ row }) => <Status value={row.original.decision?.decision} /> },
                      { header: "Created", accessorKey: "created_at", cell: (c) => ago(c.getValue()) },
                    ]} />
                  )}
                </Query>
              </Panel>
            )}
            {runOpen && <Suspense fallback={null}><RunDialog open onClose={() => setRunOpen(false)} versions={a.versions} defaultVersion={version?.id} /></Suspense>}
          </>
        );
      }}
    </Query>
  );
}
