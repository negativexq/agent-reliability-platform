import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CaretRightIcon as ChevronRight, HeartbeatIcon as HeartPulse, LockSimpleIcon as Lock, RocketLaunchIcon as Rocket, HardDrivesIcon as Server, ArrowCounterClockwiseIcon as Undo2 } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Dialog, Empty, ErrorState, Json, KV, Label, Mono, PageHeader, Panel, Query, Select, Status, Textarea,
} from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";

const IN_FLIGHT = new Set(["CREATED", "EVALUATING", "APPROVED", "DEPLOYING", "DEPLOYED", "ROLLING_BACK"]);
const ROLE_RANK: Record<string, number> = { viewer: 0, engineer: 1, reviewer: 2, admin: 3 };

function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
}

function Serving({ d }: { d: any }) {
  if (!d) return <span className="text-faint">nothing deployed</span>;
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <Link to={`/deployments/${d.id}`} className="font-medium hover:underline">{d.agent?.slug}<span className="mono text-muted">@{d.agent_version?.version}</span></Link>
      <Status value={d.status} />
      {d.health_status !== "healthy" && d.status !== "HEALTHY" && <Status value={d.health_status} />}
      {d.kind === "rollback" && <Badge tone="warn">rollback</Badge>}
    </span>
  );
}

// ------------------------------------------------------------------------------ environments

export function EnvironmentsPage() {
  const envs = useQuery({ queryKey: ["environments"], queryFn: () => api("/environments"), refetchInterval: 4000 });
  const deps = useQuery({ queryKey: ["deployments"], queryFn: () => api("/deployments?limit=100"), refetchInterval: 4000 });
  const [deployTo, setDeployTo] = useState<string | null>(null);
  const nav = useNavigate();
  return (
    <>
      <PageHeader
        title="Environments"
        subtitle="Where agent versions run. Gated environments accept only an artifact whose release decision is PASS and that ran healthy in the previous environment."
        actions={<Button variant="primary" onClick={() => setDeployTo("")}><Rocket size={13} /> Deploy</Button>}
      />
      <Query q={envs} empty={(rows: any[]) => (rows.length ? null : <Panel><Empty title="No environments">An administrator creates environments and points each at a deployment target configured by the operator (<span className="mono">infra/deploy-targets.yaml</span>). The demo creates them with <span className="mono">agentrel demo-release-setup</span>.</Empty></Panel>)}>
        {(rows: any[]) => (
          <section className="dot-grid mb-5 overflow-x-auto rounded-xl border border-line bg-panel p-4 shadow-[var(--shadow-card)]" aria-label="Promotion pipeline">
            <div className="flex flex-wrap items-stretch gap-y-4">
              {rows.map((e, i) => (
                <div key={e.id} className="flex items-stretch">
                  {i > 0 && (
                    <div className="flex w-10 items-center" aria-hidden>
                      <span className="h-px flex-1 bg-line-strong" />
                      <span className="grid h-5 w-5 place-items-center rounded-full border border-line bg-panel text-faint"><ChevronRight size={12} /></span>
                      <span className="h-px flex-1 bg-line-strong" />
                    </div>
                  )}
                  <EnvCard env={e} onDeploy={() => setDeployTo(e.slug)} />
                </div>
              ))}
            </div>
          </section>
        )}
      </Query>
      <Panel title="Deployments" description="Every deployment request, refused or not, with the checks that decided it." pad={false}>
        <Query q={deps}>
          {(rows: any[]) => (
            <DataTable data={rows} empty="No deployments yet" onRowClick={(r: any) => nav(`/deployments/${r.id}`)} columns={[
              { header: "Environment", accessorKey: "environment", cell: (c) => <span className="font-medium">{c.getValue()}</span> },
              { header: "Agent", id: "a", cell: ({ row }) => <span>{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span></span> },
              { header: "Kind", accessorKey: "kind", cell: (c) => c.getValue() === "rollback" ? <Badge tone="warn">rollback</Badge> : <span className="text-muted">deploy</span> },
              { header: "Status", accessorKey: "status", cell: (c) => <Status value={c.getValue()} /> },
              { header: "Health", accessorKey: "health_status", cell: (c) => <Status value={c.getValue()} /> },
              { header: "Release", id: "r", cell: ({ row }) => row.original.release ? <span className="flex items-center gap-1.5"><span className="mono">{short(row.original.release.id)}</span><Status value={row.original.decision} /></span> : <span className="text-faint">—</span> },
              { header: "Artifact", accessorKey: "artifact_digest", cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
              { header: "Requested", id: "q", cell: ({ row }) => <span className="text-muted">{row.original.requested_by} · {ago(row.original.created_at)}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      {deployTo !== null && <DeployDialog env={deployTo || undefined} onClose={() => setDeployTo(null)} />}
    </>
  );
}

function envTone(env: any): string {
  const a = env.active;
  if (!a) return "bg-line-strong";
  if (a.status === "UNHEALTHY" || a.status === "FAILED") return "bg-fail";
  if (a.status === "HEALTHY") return "bg-pass";
  if (IN_FLIGHT.has(a.status)) return "bg-info";
  return "bg-faint";
}

function EnvCard({ env, onDeploy }: { env: any; onDeploy: () => void }) {
  const t = env.target;
  const a = env.active;
  return (
    <div className={cx("relative flex w-[248px] flex-col overflow-hidden rounded-xl border bg-panel shadow-[0_1px_3px_oklch(0.2_0.02_240/0.06)]", a?.status === "UNHEALTHY" ? "border-fail/40" : "border-line")}>
      <span className={cx("absolute inset-y-0 left-0 w-[3px]", envTone(env))} aria-hidden />
      <div className="flex items-start gap-2 px-4 pt-3.5">
        <Server size={14} className="mt-0.5 shrink-0 text-faint" />
        <Link to={`/environments/${env.slug}`} className="leading-snug font-semibold tracking-tight hover:underline">{env.name}</Link>
        <span className="mt-0.5 ml-auto shrink-0 text-xs text-faint">{env.kind}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-1 px-4">
        {env.gate === "release" ? <Badge tone="info"><Lock size={10} /> release gate</Badge> : <Badge>no gate</Badge>}
        {env.promote_from && <Badge>from {env.promote_from}</Badge>}
        <Badge>{env.required_role}+</Badge>
      </div>
      <div className="mx-4 mt-3 rounded-lg border border-line bg-subtle/50 px-3 py-2.5">
        {a ? (
          <>
            <Link to={`/deployments/${a.id}`} className="block truncate hover:underline">
              <span className="font-medium">{a.agent?.slug}</span>
            </Link>
            <div className="mt-0.5 flex items-center justify-between gap-2">
              <span className="mono text-[15px] font-semibold text-fg">{a.agent_version?.version}</span>
              <span className="flex items-center gap-1">
                <Status value={a.status} />
                {a.kind === "rollback" && <Badge tone="warn"><Undo2 size={10} /> rollback</Badge>}
              </span>
            </div>
            {a.health_status !== "healthy" && a.status !== "HEALTHY" && <div className="mt-1"><Status value={a.health_status} /></div>}
            <div className="mt-1.5 text-xs text-faint">since {ago(a.deployed_at)} · <span className="mono">{short(a.artifact_digest, 10)}</span></div>
          </>
        ) : (
          <div className="py-2 text-center text-[12.5px] text-faint">Nothing deployed</div>
        )}
      </div>
      <div className="mt-2.5 space-y-0.5 px-4 text-xs text-muted">
        {t.missing ? <span className="text-fail">Target {t.name} is not configured</span> : <div className="truncate">{t.name} · {t.adapter}{t.endpoint && <> · <span className="mono">{t.endpoint.replace("http://", "")}</span></>}</div>}
        {env.last && env.last.id !== a?.id && <div className="flex items-center gap-1">Last request <Link className="mono hover:underline" to={`/deployments/${env.last.id}`}>{env.last.agent_version?.version}</Link> <Status value={env.last.status} /></div>}
      </div>
      <div className="mt-auto px-4 pt-3 pb-3.5"><Button className="w-full" onClick={onDeploy} disabled={!!t.missing}><Rocket size={13} /> Deploy here</Button></div>
    </div>
  );
}

export function EnvironmentDetail() {
  const { slug } = useParams();
  const q = useQuery({ queryKey: ["environment", slug], queryFn: () => api(`/environments/${slug}`), refetchInterval: 4000 });
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  return (
    <Query q={q}>
      {(e: any) => (
        <>
          <PageHeader crumbs={<Link to="/environments" className="hover:text-fg">Environments</Link>} title={e.name}
            subtitle={<span className="flex flex-wrap items-center gap-2"><span>{e.kind}</span><Badge tone={e.gate === "release" ? "info" : "neutral"}>{e.gate === "release" ? "release gate" : "no gate"}</Badge>{e.promote_from && <span>promoted from {e.promote_from}</span>}<span>deploy role: {e.required_role}+</span><span>auto-rollback {e.auto_rollback ? "on" : "off"}</span></span>}
            actions={<Button variant="primary" onClick={() => setOpen(true)}><Rocket size={13} /> Deploy</Button>} />
          <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(300px,1fr)]">
            <Panel title="Deployment history" pad={false}>
              <DataTable data={e.deployments} empty="No deployments" onRowClick={(r: any) => nav(`/deployments/${r.id}`)} columns={[
                { header: "Version", id: "v", cell: ({ row }) => <span>{row.original.agent?.slug}<span className="mono text-faint">@{row.original.agent_version?.version}</span>{row.original.active && <Badge tone="pass" className="ml-1.5">serving</Badge>}</span> },
                { header: "Kind", accessorKey: "kind" },
                { header: "Status", accessorKey: "status", cell: (c) => <Status value={c.getValue()} /> },
                { header: "Decision", accessorKey: "decision", cell: (c) => <Status value={c.getValue()} /> },
                { header: "Artifact", accessorKey: "artifact_digest", cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
                { header: "When", accessorKey: "created_at", cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
              ]} />
            </Panel>
            <div className="space-y-4">
              <Panel title="Serving"><Serving d={e.active} />{e.active && <div className="mt-2"><Link className="text-info hover:underline" to={`/deployments/${e.active.id}`}>Open deployment →</Link></div>}</Panel>
              <Panel title="Target (operator configuration)">
                {e.target.missing ? <ErrorState error={new Error(`target ${e.target.name} is not configured on the server`)} /> : (
                  <KV items={[
                    ["Name", <span className="mono">{e.target.name}</span>],
                    ["Adapter", e.target.adapter],
                    ["Endpoint", e.target.endpoint ? <span className="mono">{e.target.endpoint}</span> : "not reachable by the platform"],
                    ["Health", e.target.health_observable ? "observed by the platform" : "not observable"],
                    ["Required labels", <span className="mono text-xs">{Object.entries(e.target.require_labels).map(([k, v]) => `${k}=${v}`).join(", ") || "—"}</span>],
                    ["Environment", <span className="mono text-xs">{e.target.env.join(", ") || "—"}</span>],
                    ["Secrets (by name)", <span className="mono text-xs">{e.target.secret_env.join(", ") || "—"}</span>],
                    ["Config ref", <Mono copy={e.target.config_ref}>{short(e.target.config_ref, 28)}</Mono>],
                  ]} />
                )}
              </Panel>
            </div>
          </div>
          {open && <DeployDialog env={e.slug} onClose={() => setOpen(false)} />}
        </>
      )}
    </Query>
  );
}

// ------------------------------------------------------------------------------ deploy dialog

export function DeployDialog({ env, release, onClose }: { env?: string; release?: any; onClose: () => void }) {
  const envs = useQuery({ queryKey: ["environments"], queryFn: () => api("/environments") });
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents"), enabled: !release });
  const me = useMe();
  const [envSlug, setEnvSlug] = useState(env ?? "");
  const [agentId, setAgentId] = useState(release?.agent?.id ?? "");
  const agent = useQuery({ queryKey: ["agent", agentId], queryFn: () => api(`/agents/${agentId}`), enabled: !!agentId && !release });
  const [versionId, setVersionId] = useState(release?.agent_version?.id ?? "");
  const releases = useQuery({ queryKey: ["releases", "agent", agentId], queryFn: () => api(`/releases?agent_id=${agentId}`), enabled: !!agentId && !release });
  const [releaseId, setReleaseId] = useState(release?.id ?? "");
  const [reason, setReason] = useState("");
  const nav = useNavigate();
  const qc = useQueryClient();
  const target = (envs.data ?? []).find((e: any) => e.slug === envSlug);
  const gated = target?.gate === "release";
  const versions = (agent.data?.versions ?? []) as any[];
  const version = versions.find((v) => v.id === versionId);
  const candidates = ((releases.data ?? []) as any[]).filter((r) => r.agent_version?.id === versionId);
  const lowRole = target && me.data && ROLE_RANK[me.data.role]! < ROLE_RANK[target.required_role]!;
  const submit = useMutation({
    mutationFn: () => post("/deployments", {
      environment: envSlug,
      reason,
      ...(gated || release ? { release_id: releaseId || release?.id } : { agent_version_id: versionId }),
    }),
    onSuccess: (d) => { qc.invalidateQueries(); nav(`/deployments/${d.id}`); },
  });
  const ready = envSlug && (release || (gated ? releaseId : versionId));
  return (
    <Dialog open onClose={onClose} title="Request deployment" wide>
      <div className="space-y-3">
        <div className="grid grid-cols-3 gap-3">
          <div><Label>Environment</Label>
            <Select value={envSlug} onChange={(e) => setEnvSlug(e.target.value)}>
              <option value="">Select…</option>
              {(envs.data ?? []).map((e: any) => <option key={e.id} value={e.slug}>{e.name} ({e.gate === "release" ? "gated" : "no gate"})</option>)}
            </Select></div>
          {release ? (
            <div className="col-span-2"><Label>Release</Label><div className="flex h-8 items-center gap-2">{release.name} <Status value={release.decision?.decision} /> <Mono>{short(release.artifact_digest, 12)}</Mono></div></div>
          ) : (
            <>
              <div><Label>Agent</Label>
                <Select value={agentId} onChange={(e) => { setAgentId(e.target.value); setVersionId(""); setReleaseId(""); }}>
                  <option value="">Select…</option>
                  {(agents.data ?? []).map((a: any) => <option key={a.id} value={a.id}>{a.slug}</option>)}
                </Select></div>
              <div><Label>Version</Label>
                <Select value={versionId} onChange={(e) => { setVersionId(e.target.value); setReleaseId(""); }} disabled={!agent.data}>
                  <option value="">Select…</option>
                  {versions.map((v) => <option key={v.id} value={v.id}>{v.version}{v.artifact?.type ? " · image" : " · not deployable"}</option>)}
                </Select></div>
            </>
          )}
        </div>
        {version && !version.artifact?.type && <p className="text-xs text-warn">This version has no bound image. The request will be recorded and blocked by the <span className="mono">artifact_bound</span> check.</p>}
        {!release && gated && versionId && (
          <div><Label hint="the gate uses the release's latest decision">Release (required by this environment)</Label>
            <Select value={releaseId} onChange={(e) => setReleaseId(e.target.value)}>
              <option value="">Select…</option>
              {candidates.map((r) => <option key={r.id} value={r.id}>{r.name} · {r.decision?.decision ?? "not evaluated"} · {ago(r.created_at)}</option>)}
            </Select>
            {candidates.length === 0 && <p className="mt-1 text-xs text-muted">No release candidate for this version. Create one on the Releases page first.</p>}
          </div>
        )}
        <div><Label hint="recorded with the deployment and in the audit log">Reason</Label>
          <Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} className="font-sans" placeholder="e.g. promote 5.1.1 after review" /></div>
        <p className="text-xs text-faint">The platform checks the request deterministically (release decision for this exact artifact, promotion order, image binding) and records the outcome either way. Only the worker talks to the deployment target.</p>
        {lowRole && <p className="text-xs text-warn">Deploying to {target.slug} requires the {target.required_role} role; your key is {me.data.role}.</p>}
        {submit.error && <ErrorState error={submit.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!ready || submit.isPending} onClick={() => submit.mutate()}>Request deployment</Button>
        </div>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------ deployment detail

const CHECK_TONE: Record<string, string> = { PASS: "text-pass", FAIL: "text-fail", REVIEW: "text-warn" };

export function DeploymentDetail() {
  const { id } = useParams();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["deployment", id],
    queryFn: () => api(`/deployments/${id}`),
    refetchInterval: (query) => (IN_FLIGHT.has((query.state.data as any)?.status) ? 1500 : 6000),
  });
  const [rbOpen, setRbOpen] = useState(false);
  const health = useMutation({ mutationFn: () => post(`/deployments/${id}/health-check`), onSuccess: () => setTimeout(() => qc.invalidateQueries({ queryKey: ["deployment", id] }), 1500) });
  return (
    <Query q={q}>
      {(d: any) => {
        const failed = (d.checks ?? []).filter((c: any) => c.status !== "PASS");
        const canRollback = d.active && ["DEPLOYED", "HEALTHY", "UNHEALTHY"].includes(d.status);
        return (
          <>
            <PageHeader
              crumbs={<><Link to="/environments" className="hover:text-fg">Environments</Link> / <Link to={`/environments/${d.environment}`} className="hover:text-fg">{d.environment}</Link></>}
              title={<span className="flex items-center gap-2">{d.kind === "rollback" ? "Rollback" : "Deployment"} {d.agent?.slug}<span className="mono text-muted">@{d.agent_version?.version}</span> <Status value={d.status} /></span>}
              subtitle={<span>{d.active ? "serving" : "not serving"} · requested by {d.requested_by} · {ago(d.created_at)}{d.reason && <> · “{d.reason}”</>}</span>}
              actions={<>
                <Button onClick={() => health.mutate()} disabled={!d.active || health.isPending}><HeartPulse size={13} /> Health check</Button>
                <Button variant="danger" onClick={() => setRbOpen(true)} disabled={!canRollback}><Undo2 size={13} /> Roll back</Button>
              </>}
            />
            {health.error && <div className="mb-3"><ErrorState error={health.error} /></div>}
            {d.status === "BLOCKED" && (
              <div className="mb-4 rounded-lg border border-fail/30 bg-fail/5 p-4 text-fail">
                <div className="text-base font-semibold">Deployment refused</div>
                <ul className="mt-1 space-y-0.5 text-fg">{failed.map((c: any) => <li key={c.check}><span className="mono">{c.check}</span>: {c.detail}</li>)}</ul>
              </div>
            )}
            {d.status === "REVIEW_REQUIRED" && (
              <div className="mb-4 rounded-lg border border-warn/30 bg-warn/5 p-4 text-warn">
                <div className="text-base font-semibold">Human review required</div>
                <div className="text-fg">The release decision is REVIEW. A reviewer approves it on the <Link className="underline" to={`/releases/${d.release?.id}`}>release page</Link>; then request the deployment again.</div>
              </div>
            )}
            {d.status === "FAILED" && <div className="mb-4"><ErrorState error={new Error(d.error ?? "deployment failed")} /></div>}
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,1fr)]">
              <div className="space-y-4">
                <Panel title="Deployment checks">
                  <ul className="space-y-1.5">
                    {(d.checks ?? []).map((c: any) => (
                      <li key={c.check} className="flex items-start gap-2">
                        <span className={cx("mono w-16 shrink-0 font-medium", CHECK_TONE[c.status])}>{c.status}</span>
                        <div><span className="mono">{c.check}</span> <span className="text-muted">— {c.detail}</span></div>
                      </li>
                    ))}
                  </ul>
                </Panel>
                <Panel title="Lifecycle" pad={false}>
                  <ol className="divide-y divide-line">
                    {(d.events ?? []).map((e: any) => (
                      <li key={e.id} className="flex items-start gap-3 px-3 py-1.5">
                        <span className="w-40 shrink-0 text-xs text-faint">{dt(e.at)}</span>
                        <span className="w-32 shrink-0"><Status value={e.to} /></span>
                        <span className="min-w-0 text-muted">{e.reason}<span className="text-faint"> · {e.actor}</span></span>
                      </li>
                    ))}
                  </ol>
                </Panel>
                {d.details && Object.keys(d.details).length > 0 && <Panel title="Adapter details"><Json value={d.details} maxHeight={280} /></Panel>}
              </div>
              <div className="space-y-4">
                <Panel title="What runs">
                  <KV items={[
                    ["Artifact (image id)", <Mono copy={d.artifact_digest}>{short(d.artifact_digest, 18)}</Mono>],
                    ["Image reference", <span className="mono text-xs">{d.artifact?.reference || "—"}</span>],
                    ["Target", <span className="mono">{d.target} ({d.adapter})</span>],
                    ["Config ref", <Mono copy={d.config_ref}>{short(d.config_ref, 26)}</Mono>],
                    ["Endpoint", d.endpoint ? <span className="mono">{d.endpoint}</span> : "—"],
                    ["Health", <span className="flex items-center gap-1.5"><Status value={d.health_status} />{d.health_checked_at && <span className="text-xs text-faint">{ago(d.health_checked_at)}</span>}</span>],
                    ["Deployed", d.deployed_at ? dt(d.deployed_at) : "—"],
                    ["Ended", d.ended_at ? dt(d.ended_at) : "—"],
                  ]} />
                </Panel>
                <Panel title="Authorization">
                  <KV items={[
                    ["Release", d.release ? <Link className="text-info hover:underline" to={`/releases/${d.release.id}`}>{d.release.name}</Link> : "— (ungated environment)"],
                    ["Decision", <Status value={d.decision} />],
                    ["Evidence digest", d.evidence_digest ? <Mono copy={d.evidence_digest}>{short(d.evidence_digest, 16)}</Mono> : "—"],
                    ["Previous", d.previous ? <Link className="hover:underline" to={`/deployments/${d.previous.id}`}>{d.previous.agent_version?.version} · {d.previous.status}</Link> : "—"],
                    ["Rollback of", d.rollback_of_id ? <Link className="mono text-info hover:underline" to={`/deployments/${d.rollback_of_id}`}>{short(d.rollback_of_id)}</Link> : "—"],
                  ]} />
                </Panel>
              </div>
            </div>
            {rbOpen && <RollbackDialog dep={d} onClose={() => setRbOpen(false)} />}
          </>
        );
      }}
    </Query>
  );
}

function RollbackDialog({ dep, onClose }: { dep: any; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const nav = useNavigate();
  const qc = useQueryClient();
  const cand = dep.rollback_candidate;
  const m = useMutation({
    mutationFn: () => post(`/deployments/${dep.id}/rollback`, { reason }),
    onSuccess: (d) => { qc.invalidateQueries(); onClose(); nav(`/deployments/${d.id}`); },
  });
  return (
    <Dialog open onClose={onClose} title={`Roll back ${dep.environment}`}>
      <div className="space-y-3">
        {cand ? (
          <p>Restores <span className="font-medium">{cand.agent?.slug}@{cand.agent_version?.version}</span> (<Mono>{short(cand.artifact_digest, 12)}</Mono>), the last artifact that served this environment healthy. Its release decision is checked again before anything runs.</p>
        ) : <p className="text-warn">There is no earlier healthy deployment with a different artifact in this environment.</p>}
        <p className="text-xs text-faint">Rolling back an agent does not undo refunds or other business operations it already performed, nor data migrations.</p>
        <div><Label>Reason</Label><Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} className="font-sans" /></div>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" disabled={!cand || reason.trim().length < 3 || m.isPending} onClick={() => m.mutate()}>Roll back</Button>
        </div>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------ on the release page

export function ReleaseDeployments({ release }: { release: any }) {
  const [open, setOpen] = useState(false);
  const deps = (release.deployments ?? []) as any[];
  return (
    <Panel title="Deployments" actions={<Button onClick={() => setOpen(true)}><Rocket size={13} /> Deploy…</Button>}>
      {deps.length === 0 ? <div className="text-muted">Not deployed. Gated environments require a PASS decision.</div> : (
        <ul className="space-y-1.5">
          {deps.map((d) => (
            <li key={d.id} className="flex items-center gap-2">
              <Link to={`/deployments/${d.id}`} className="font-medium hover:underline">{d.environment}</Link>
              <Status value={d.status} />{d.active && <Badge tone="pass">serving</Badge>}
              <span className="ml-auto text-xs text-faint">{ago(d.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
      {open && <DeployDialog release={release} onClose={() => setOpen(false)} />}
    </Panel>
  );
}
