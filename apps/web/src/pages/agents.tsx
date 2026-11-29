import { useQuery } from "@tanstack/react-query";
import { PlayIcon as Play, PlusIcon as Plus, RobotIcon } from "@phosphor-icons/react";
import { NewVersionDialog, RegisterAgentDialog } from "../components/AgentDialogs";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { RunDialog } from "../components/RunDialog";
import { Button, DataTable, Empty, Json, KV, Mono, PageHeader, Panel, Progress, Query, Select, Status, Tabs } from "../components/ui";
import { api } from "../lib/api";
import { ago, dt, pct, short } from "../lib/format";

export function AgentsPage() {
  const [risk, setRisk] = useState("");
  const q = useQuery({ queryKey: ["agents", risk], queryFn: () => api(`/agents${risk ? `?risk=${risk}` : ""}`) });
  const nav = useNavigate();
  const [register, setRegister] = useState(false);
  return (
    <>
      <PageHeader
        title="Agents"
        subtitle="Registered agents and their immutable versions."
        actions={
          <>
            <Select value={risk} onChange={(e) => setRisk(e.target.value)} className="w-36" aria-label="Risk level">
              <option value="">All risk levels</option>
              {["low", "medium", "high", "critical"].map((r) => <option key={r}>{r}</option>)}
            </Select>
            <Button variant="primary" onClick={() => setRegister(true)}><Plus size={13} weight="bold" /> Register agent</Button>
          </>
        }
      />
      {register && <RegisterAgentDialog onClose={() => setRegister(false)} />}
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => rows.length === 0 && !risk ? (
            <Empty title="No agents yet" icon={RobotIcon}>
              Register the agent you want to test: give it a name, then point the platform at its HTTP endpoint or SDK server.
              <div className="mt-3"><Button variant="primary" onClick={() => setRegister(true)}><Plus size={13} weight="bold" /> Register agent</Button></div>
            </Empty>
          ) : (
            <DataTable
              data={rows}
              empty="No agents match this risk level."
              onRowClick={(a: any) => nav(`/agents/${a.id}`)}
              columns={[
                { header: "Agent", accessorKey: "name", cell: ({ row }) => <div><div className="font-medium">{row.original.name}</div><div className="mono text-faint">{row.original.slug}</div></div> },
                { header: "Type", accessorKey: "agent_type" },
                { header: "Framework", accessorKey: "framework" },
                { header: "Risk", accessorKey: "risk_level", cell: (c) => <Status value={c.getValue()} slot="md" /> },
                { header: "Owner", accessorKey: "team" },
                { header: "Versions", accessorKey: "version_count" },
                { header: "Latest", accessorKey: "latest_version", cell: (c) => <span className="mono">{c.getValue() ?? "—"}</span> },
                { header: "Last run", id: "run", cell: ({ row }) => <Status value={row.original.last_run?.status} /> },
                { header: "Release", accessorKey: "release_status", cell: (c) => <Status value={c.getValue()} slot="lg" /> },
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
  const runs = useQuery({ queryKey: ["runs", "agent", id], queryFn: () => api(`/evaluation-runs?agent_id=${id}`), enabled: tab === "evaluations" || tab === "overview" });
  const releases = useQuery({ queryKey: ["releases", "agent", id], queryFn: () => api(`/releases?agent_id=${id}`), enabled: tab === "releases" });
  const nav = useNavigate();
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
                  <Button onClick={() => setNewVersion(true)}><Plus size={13} weight="bold" /> New version</Button>
                  <Button variant="primary" disabled={!a.versions.length} onClick={() => setRunOpen(true)}><Play size={13} /> Run evaluation</Button>
                </>
              }
            />
            {newVersion && <NewVersionDialog agent={a} onClose={() => setNewVersion(false)} onCreated={(vid) => setVersionId(vid)} />}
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
                    { header: "Version", accessorKey: "version", cell: (c) => <span className="mono font-medium">{c.getValue()}</span> },
                    { header: "Agent config", accessorKey: "agent_config", cell: (c) => <span className="mono text-muted">{JSON.stringify(c.getValue())}</span> },
                    { header: "Digest", accessorKey: "artifact_digest", cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
                    { header: "Notes", accessorKey: "notes" },
                    { header: "Created", accessorKey: "created_at", cell: (c) => ago(c.getValue()) },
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
                    <DataTable data={d.items} empty="No evaluation runs" onRowClick={(r: any) => nav(`/runs/${r.id}`)} columns={[
                      { header: "Version", id: "v", cell: ({ row }) => <span className="mono">{row.original.agent_version?.version}</span> },
                      { header: "Suite / dataset", id: "s", cell: ({ row }) => row.original.suite?.slug ?? `${row.original.dataset_version?.dataset} v${row.original.dataset_version?.version}` },
                      { header: "Status", accessorKey: "status", cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                      { header: "Progress", id: "p", cell: ({ row }) => <div className="w-32"><Progress counts={row.original.progress} total={row.original.total_executions} /></div> },
                      { header: "Pass rate", accessorKey: "pass_rate", cell: (c) => pct(c.getValue()) },
                      { header: "Critical", accessorKey: "critical_failures" },
                      { header: "Created", accessorKey: "created_at", cell: (c) => ago(c.getValue()) },
                    ]} />
                  )}
                </Query>
              </Panel>
            )}
            {tab === "releases" && (
              <Panel pad={false}>
                <Query q={releases}>
                  {(rows: any[]) => (
                    <DataTable data={rows} empty="No releases" onRowClick={(r: any) => nav(`/releases/${r.id}`)} columns={[
                      { header: "Release", accessorKey: "name" },
                      { header: "Version", id: "v", cell: ({ row }) => <span className="mono">{row.original.agent_version?.version}</span> },
                      { header: "Policy", id: "p", cell: ({ row }) => <span className="mono">{row.original.policy?.slug} v{row.original.policy?.version}</span> },
                      { header: "Decision", id: "d", cell: ({ row }) => <Status value={row.original.decision?.decision} /> },
                      { header: "Created", accessorKey: "created_at", cell: (c) => ago(c.getValue()) },
                    ]} />
                  )}
                </Query>
              </Panel>
            )}
            {runOpen && <RunDialog open onClose={() => setRunOpen(false)} versions={a.versions} defaultVersion={version?.id} />}
          </>
        );
      }}
    </Query>
  );
}
