import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveIcon, ArrowCounterClockwiseIcon, HandPalmIcon, PencilSimpleIcon, PlayIcon as Play, PlusIcon as Plus, RobotIcon, TrashIcon } from "@phosphor-icons/react";
import { lazy, type ReactNode, Suspense, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AnsweringModels } from "../components/AnsweringModels";
import { PastStops, StopDialog, StoppedBanner, useStops } from "../components/AgentStop";
import { Button, confirmAction, cx, DataTable, Empty, FilterChips, Json, KV, Mono, PageHeader, Panel, Progress, Query, Select, Status, Tabs } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, pct, short, versionLabel } from "../lib/format";
import { useTab } from "../lib/useTab";

// Dialogs carry the form and validation libraries; load them when one is opened.
const RegisterAgentDialog = lazy(() => import("../components/AgentDialogs").then((m) => ({ default: m.RegisterAgentDialog })));
const EditAgentDialog = lazy(() => import("../components/AgentDialogs").then((m) => ({ default: m.EditAgentDialog })));
const NewVersionDialog = lazy(() => import("../components/AgentDialogs").then((m) => ({ default: m.NewVersionDialog })));
const RunDialog = lazy(() => import("../components/RunDialog").then((m) => ({ default: m.RunDialog })));
const PassRateTrend = lazy(() => import("../components/RunTrend").then((m) => ({ default: m.PassRateTrend })));

/** Holds the chart's place, so the cards below it stay where they are. */
const trendSkeleton = <div className="h-[290px] p-4 sm:h-60"><span className="skeleton block h-full rounded opacity-60" /></div>;

/** Whether a model proxy of the agent runs now, and what its calls of the last day lacked. */
function ModelProxyStatus({ agentId }: { agentId: string }) {
  const q = useQuery({ queryKey: ["model-proxy", agentId], queryFn: () => api(`/agents/${agentId}/model-proxy`), refetchInterval: 10_000 });
  if (q.isError && !q.data) return <span className="text-faint">Could not be read.</span>;
  if (!q.data) return (
    <div role="status" aria-label="Loading" className="space-y-0.5">
      <span className="flex h-[1lh] items-center"><span className="skeleton block h-3.5 w-28 rounded" /></span>
      <span className="flex h-[1lh] items-center text-[12px]"><span className="skeleton block h-3 w-[min(16rem,100%)] rounded opacity-60" /></span>
      <span className="flex h-[1lh] items-center text-[12px] sm:hidden"><span className="skeleton block h-3 w-3/4 rounded opacity-60" /></span>
    </div>
  );
  const s: any = q.data;
  const d = s.last_day;
  return (
    <div className="space-y-0.5">
      <div className={s.running ? "text-pass" : "text-warn"}>{s.running ? "Running" : s.seen_at ? `Not running, last seen ${ago(s.seen_at)}` : "Never connected"}</div>
      <div className="text-[12px] text-muted">
        {d.requests === 0 ? "No requests in the last 24 hours." : `${d.newest_only ? `The newest ${d.requests} requests` : `${d.requests} request${d.requests === 1 ? "" : "s"}`} in the last 24 hours, ${d.with_planted_value} with a planted secret.`}
        {d.without_trace > 0 && ` ${d.without_trace} did not say which execution they belong to: pass the traceparent header on.`}
        {d.not_searched > 0 && ` ${d.not_searched} could not be searched.`}
        {s.running > 0 && (s.holds_key ? " Only the proxy needs the provider's key." : " The agent sends the provider's key itself, so it can also call the provider directly.")}
      </div>
    </div>
  );
}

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
                { header: "Agent", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint">{row.original.stopped_at && <span className="font-medium text-fail" title={`Stopped ${dt(row.original.stopped_at)}`}><HandPalmIcon size={11} weight="fill" className="inline align-[-1px]" aria-hidden /> Stopped · </span>}<span className="mono">{row.original.slug}</span>{row.original.team && <span className="xl:hidden"> · {row.original.team}</span>} · {row.original.agent_type} · {row.original.framework}</div></div> },
                { header: "Risk", accessorKey: "risk_level", meta: { width: "8rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
                { header: "Team", accessorKey: "team", meta: { width: "11rem", hideBelow: "xl" }, cell: (c) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
                { header: "Versions", accessorKey: "version_count", meta: { width: "5.5rem", hideBelow: "xl" } },
                { header: "Latest", accessorKey: "latest_version", meta: { width: "6rem" }, cell: (c) => <span className="mono">{c.getValue() ?? "—"}</span> },
                { header: "Last run", id: "run", meta: { width: "10.5rem" }, cell: ({ row }) => <LastRun r={row.original.last_run} latest={row.original.latest_version} /> },
                { header: "Release", accessorKey: "release_status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
              ]}
            />
          )}
        </Query>
      </Panel>
    </>
  );
}

const isEmpty = (v: unknown) => v == null || (typeof v === "object" && Object.keys(v as object).length === 0);

/** A finished run is summed up by its result (pass rate, red when it had critical failures), not by a check. */
function LastRun({ r, latest }: { r: any; latest?: string | null }) {
  if (!r) return <span className="text-faint">never</span>;
  if (r.status !== "completed") return <Status value={r.status} />;
  return (
    <span className="flex items-baseline gap-2 whitespace-nowrap" title={`${r.critical_failures ?? 0} critical failure${r.critical_failures === 1 ? "" : "s"}`}>
      <span className={cx("tabular-nums font-medium", r.critical_failures ? "text-fail" : "text-fg")}>{pct(r.pass_rate)}</span>
      <span className="text-xs text-faint">{r.agent_version && r.agent_version !== latest ? <><span className="mono">{r.agent_version}</span> · </> : null}{ago(r.created_at)}</span>
    </span>
  );
}

/** The latest run of the selected version, so the agent page answers "how is it doing" first. */
function LatestEvaluation({ q, version, onRun }: { q: any; version: any; onRun?: () => void }) {
  const items: any[] = q.data?.items ?? [];
  // A cancelled run says nothing about the agent: show the latest one that ran (or is running).
  const ofVersion = items.filter((x) => x.agent_version?.id === version.id);
  const r = ofVersion.find((x) => x.status !== "cancelled" && x.status !== "cancelling") ?? ofVersion[0];
  const passed = r?.progress?.passed ?? 0;
  return (
    <Panel className="mb-4" pad={false}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3">
        <div className="min-w-0">
          <div className="text-xs text-muted">Latest evaluation of <span className="mono">{version.version}</span></div>
          {q.isLoading ? <div className="mt-0.5 flex h-[1lh] items-center"><span className="skeleton block h-3.5 w-48 rounded" /></div> : r ? (
            <Link to={`/runs/${r.id}`} className="mt-0.5 block truncate font-medium hover:underline" title={r.name}>{r.name}</Link>
          ) : (
            <div className="mt-0.5 text-muted">Not evaluated yet. Run its suite to see how it does.</div>
          )}
        </div>
        {q.isLoading && (
          <>
            {["Pass rate (conclusive)", "Critical failures", "Executions"].map((label) => (
              <div key={label}><div className="text-xs text-muted">{label}</div><div className="flex h-[1lh] items-center text-lg"><span className={cx("skeleton block h-5 rounded", label === "Executions" ? "w-[92px]" : "w-14")} /></div></div>
            ))}
            <div className="flex h-[1lh] items-center text-xs"><span className="skeleton block h-3 w-28 rounded opacity-60" /></div>
          </>
        )}
        {r && (r.status === "cancelled" || r.status === "cancelling") && <span className="text-[13px] text-muted">Cancelled before it finished; no complete result for this version yet.</span>}
        {r && r.status !== "cancelled" && r.status !== "cancelling" && (
          <>
            {r.status !== "completed" && <Status value={r.status} />}
            <div title="Passed executions out of those with a conclusive result; inconclusive ones are left out"><div className="text-xs text-muted">Pass rate (conclusive)</div><div className={cx("text-lg font-semibold tabular-nums", r.critical_failures ? "text-fail" : "text-fg")}>{pct(r.pass_rate)}</div></div>
            <div><div className="text-xs text-muted">Critical failures</div><div className={cx("text-lg font-semibold tabular-nums", r.critical_failures ? "text-fail" : "text-pass")}>{r.critical_failures ?? 0}</div></div>
            <div><div className="text-xs text-muted">Executions</div><div className="text-lg font-semibold tabular-nums">{passed}<span className="text-sm font-normal text-muted"> / {r.total_executions} passed</span></div></div>
            <div className="text-xs text-muted">{r.suite?.slug ? <>suite <span className="mono">{r.suite.slug}</span> · </> : null}{ago(r.created_at)}</div>
          </>
        )}
        <div className="ml-auto flex gap-2">
          {q.isLoading && <span className="skeleton block h-8 w-[84px] rounded-md opacity-60" />}
          {r && <Link to={`/runs/${r.id}`} className="inline-flex h-8 items-center rounded-md border border-line px-3 text-[13px] hover:bg-subtle">Open run</Link>}
          {!r && !q.isLoading && onRun && <Button variant="primary" onClick={onRun}><Play size={13} /> Run evaluation</Button>}
        </div>
      </div>
    </Panel>
  );
}

export function AgentDetail() {
  const { id } = useParams();
  const [tab, setTab] = useTab(["overview", "versions", "contract", "evaluations", "releases"]);
  const [runOpen, setRunOpen] = useState(false);
  const [versionId, setVersionId] = useState<string>("");
  const [newVersion, setNewVersion] = useState(false);
  const [editing, setEditing] = useState(false);
  const [stopping, setStopping] = useState(false);
  const stops = useStops(id);
  const q = useQuery({ queryKey: ["agent", id], queryFn: () => api(`/agents/${id}`) });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const isAdmin = (me.data as any)?.role === "admin";
  const lowRole = (me.data as any)?.role === "viewer";
  const canLetGoOn = isAdmin || (me.data as any)?.role === "reviewer";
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
              subtitle={<span className="flex items-center gap-2"><Mono>{a.slug}</Mono><Status value={a.risk_level} /><span>{a.agent_type}</span>{a.team && <><span className="text-faint">·</span><span>{a.team}</span></>}</span>}
              actions={
                <>
                  {a.versions.length > 0 && (
                    <Select value={version?.id} onChange={(e) => setVersionId(e.target.value)} className="w-56" aria-label="Version">
                      {a.versions.map((v: any) => <option key={v.id} value={v.id}>{versionLabel(v)}</option>)}
                    </Select>
                  )}
                  {!!me.data && !lowRole && !!stops.data?.gateways.length && !stops.data.active && (
                    <Button variant="danger" onClick={() => setStopping(true)}><HandPalmIcon size={13} /> Stop agent</Button>
                  )}
                  {isAdmin && !a.archived_at && (
                    <Button variant="ghost" onClick={() => removeAgent(a)} disabled={archive.isPending || remove.isPending}>
                      {a.versions.length ? <><ArchiveIcon size={13} /> Archive</> : <><TrashIcon size={13} /> Delete</>}
                    </Button>
                  )}
                  {!lowRole && !a.archived_at && <Button variant="ghost" onClick={() => setEditing(true)}><PencilSimpleIcon size={13} /> Edit</Button>}
                  {!a.archived_at && <>
                    <Button onClick={() => setNewVersion(true)}><Plus size={13} weight="bold" /> New version</Button>
                    <Button variant="primary" disabled={!a.versions.length} onClick={() => setRunOpen(true)}><Play size={13} /> Run evaluation</Button>
                  </>}
                </>
              }
            />
            {stops.data && <StoppedBanner agent={a} stops={stops.data} canLetGoOn={canLetGoOn} onLetGoOn={() => setStopping(true)} />}
            {stopping && <StopDialog agent={a} stop={stops.data?.active ?? null} onClose={() => setStopping(false)} />}
            {a.archived_at && (
              <div className="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-warn/30 bg-warn/8 px-4 py-2.5 text-[13px]" role="status">
                <ArchiveIcon size={15} className="text-warn" />
                <span>Archived {ago(a.archived_at)}. It is hidden from agent lists and pickers and takes no new runs, versions, releases or deployments; its history stays on record.</span>
                {isAdmin && <Button size="sm" className="ml-auto" onClick={() => restore.mutate()} disabled={restore.isPending}><ArrowCounterClockwiseIcon size={12} /> Restore</Button>}
              </div>
            )}
            {editing && <Suspense fallback={null}><EditAgentDialog agent={a} isAdmin={isAdmin} onClose={() => setEditing(false)} /></Suspense>}
            {newVersion && <Suspense fallback={null}><NewVersionDialog agent={a} onClose={() => setNewVersion(false)} onCreated={(vid) => setVersionId(vid)} /></Suspense>}
            <Tabs value={tab} onChange={setTab} tabs={[
              { id: "overview", label: "Overview" },
              { id: "versions", label: `Versions (${a.versions.length})` },
              { id: "contract", label: "Contract & tools" },
              { id: "evaluations", label: "Evaluations" },
              { id: "releases", label: "Releases" },
            ]} />
            {tab === "overview" && version && <LatestEvaluation q={runs} version={version} onRun={a.archived_at ? undefined : () => setRunOpen(true)} />}
            {tab === "overview" && (runs.isLoading || (runs.data?.items?.length ?? 0) > 0) && (
              <Panel className="mb-4" title="Pass rate over time" description="Finished runs of one suite, oldest to newest; runs with injected faults and mutants are left out." pad={false}>
                {runs.data ? <Suspense fallback={trendSkeleton}><PassRateTrend runs={runs.data.items} /></Suspense> : trendSkeleton}
              </Panel>
            )}
            {tab === "overview" && (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[1fr_1.4fr]">
                <Panel title="Agent">
                  <KV items={[
                    ["Description", a.description || "—"], ["Owner", a.owner || "—"], ["Team", a.team || "—"], ["Domain", a.domain || "—"],
                    ["Framework", a.framework || "—"], ["Integration", a.integration_method || "—"],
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
                      // last: it comes with its own request, so nothing below it can move
                      ...(version.adapter_config?.model_proxy ? [["Model proxy", <ModelProxyStatus key="mp" agentId={a.id} />] as [string, ReactNode]] : []),
                    ]} />
                  </Panel>
                ) : <Panel title="Versions">No versions yet.</Panel>}
              </div>
            )}
            {tab === "overview" && version && <AnsweringModels versionId={version.id} />}
            {tab === "overview" && stops.data && <PastStops past={stops.data.past} />}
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
                <Panel title="Contract">{isEmpty(version.contract) ? <p className="text-[13px] text-muted">No contract recorded for this version.</p> : <Json value={version.contract} />}</Panel>
                <Panel title="Tool schemas">{isEmpty(version.tool_schemas) ? <p className="text-[13px] text-muted">No tool schemas recorded for this version.</p> : <Json value={version.tool_schemas} />}</Panel>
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
