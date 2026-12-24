import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BuildingsIcon, CodeIcon, CubeIcon, FlaskIcon, GlobeHemisphereWestIcon, HeartbeatIcon as HeartPulse, LockSimpleIcon as Lock, LockSimpleOpenIcon as Unlock, RocketLaunchIcon as Rocket, HardDrivesIcon as Server, StackIcon, ArrowCounterClockwiseIcon as Undo2 } from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import { type ReactNode, useEffect, useState } from "react";
import { type Phase, ProgressDialog, type Step } from "../components/ProgressDialog";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Badge, Button, confirmAction, cx, DataTable, Dialog, Empty, ErrorState, Json, KV, Label, Mono, PageHeader, Panel, Query, Select, Status, Textarea, toast,
} from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt, short, versionLabel } from "../lib/format";
import { testHref } from "../components/TestApproval";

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
  const rows: any[] = (envs.data as any[]) ?? [];
  const serving = rows.filter((e) => e.active).length;
  const healthy = rows.filter((e) => e.active?.status === "HEALTHY").length;
  const attention = rows.filter((e) => ["UNHEALTHY", "FAILED"].includes(e.active?.status) || e.target?.missing).length;
  const inFlight = rows.filter((e) => e.last && ["CREATED", "EVALUATING", "APPROVED", "DEPLOYING", "ROLLING_BACK"].includes(e.last.status)).length;
  return (
    <>
      <PageHeader
        title="Environments"
        subtitle="Where agent versions run. Protected environments only accept a version that passed its release checks."
        actions={<Button variant="primary" onClick={() => setDeployTo("")}><Rocket size={13} /> Deploy</Button>}
      />
      <Query q={envs} empty={(r: any[]) => (r.length ? null : <Panel><Empty title="No environments">An administrator creates environments and points each at a deployment target configured by the operator (<span className="mono">infra/deploy-targets.yaml</span>). The demo creates them with <span className="mono">agentrel demo-release-setup</span>.</Empty></Panel>)}>
        {() => (
          <section className="mb-5 overflow-hidden rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]" aria-label="Promotion pipeline">
            <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
              <div>
                <h2 className="text-[14px] leading-5 font-semibold tracking-tight">Promotion pipeline</h2>
                <p className="mt-0.5 text-[12.5px] text-muted">An artifact moves left to right; each gate checks the release decision and the previous stage.</p>
              </div>
              <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                <Summary tone="pass" label="healthy" value={`${healthy}/${serving || 0}`} />
                <Summary tone="info" label="in progress" value={inFlight} />
                <Summary tone={attention ? "fail" : "neutral"} label="need attention" value={attention} />
              </div>
            </header>
            <div className="dot-grid p-4">
              <ol className="grid grid-cols-[repeat(auto-fit,minmax(196px,1fr))] gap-x-4 gap-y-5">
                {rows.map((e, i) => (
                  <li key={e.id} className="flex min-w-0 flex-col">
                    <StageRail env={e} index={i} last={i === rows.length - 1} />
                    <EnvCard env={e} onDeploy={() => setDeployTo(e.slug)} />
                  </li>
                ))}
              </ol>
            </div>
          </section>
        )}
      </Query>
      <Panel title="Deployments" description="Every deployment request, refused or not, with the checks that decided it." pad={false}>
        <Query q={deps}>
          {(r: any[]) => (
            <DataTable data={r} empty="No deployments yet" rowHref={(d: any) => `/deployments/${d.id}`} columns={[
              { header: "Environment", accessorKey: "environment", meta: { width: "10rem" }, cell: ({ row }) => {
                const k = kindStyle(rows.find((e) => e.slug === row.original.environment)?.kind);
                return <span className="inline-flex items-center gap-2 whitespace-nowrap font-medium"><span className={cx("grid h-6 w-6 place-items-center rounded-md", k.tile)}><k.icon size={13} weight="duotone" /></span>{row.original.environment}</span>;
              } },
              { header: "Version", id: "a", cell: ({ row }) => (
                <div className="min-w-0"><div className="flex items-center gap-1.5 whitespace-nowrap"><span className="mono font-medium">{row.original.agent_version?.version}</span>{row.original.kind === "rollback" && <Badge tone="warn"><Undo2 size={10} /> rollback</Badge>}</div><div className="truncate text-[11.5px] text-faint">{row.original.agent?.slug}</div></div>
              ) },
              { header: "Status", accessorKey: "status", meta: { width: "9rem" }, cell: ({ row }) => (
                <span className="inline-flex items-center gap-1.5 whitespace-nowrap"><Status value={row.original.status} />{row.original.active && row.original.health_status && row.original.health_status !== "healthy" && row.original.status !== "HEALTHY" && <Status value={row.original.health_status} />}</span>
              ) },
              { header: "Release", id: "r", meta: { width: "9.5rem" }, cell: ({ row }) => row.original.release ? <span className="inline-flex items-center gap-1.5 whitespace-nowrap"><Status value={row.original.decision} /><span className="mono text-faint">{short(row.original.release.id)}</span></span> : <span className="text-faint">no release</span> },
              { header: "Artifact", accessorKey: "artifact_digest", meta: { width: "9rem" }, cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
              { header: "Requested", id: "q", meta: { width: "10rem" }, cell: ({ row }) => (
                <div className="min-w-0 text-[12px] whitespace-nowrap"><div className="text-muted">{ago(row.original.created_at)}</div><div className="truncate text-faint" title={row.original.requested_by}>{row.original.requested_by}</div></div>
              ) },
            ]} />
          )}
        </Query>
      </Panel>
      {deployTo !== null && <DeployDialog env={deployTo || undefined} onClose={() => setDeployTo(null)} />}
    </>
  );
}

function Summary({ tone, label, value }: { tone: "pass" | "info" | "fail" | "neutral"; label: string; value: ReactNode }) {
  const dot = { pass: "bg-pass", info: "bg-info", fail: "bg-fail", neutral: "bg-line-strong" }[tone];
  return (
    <span className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-line bg-subtle/50 px-2.5">
      <span className={cx("h-1.5 w-1.5 rounded-full", dot)} aria-hidden />
      <span className="font-semibold tabular-nums text-fg">{value}</span>
      <span className="text-muted">{label}</span>
    </span>
  );
}

/** Visual identity per environment kind: icon and a tinted tile (kinds, not states). */
function kindStyle(kind?: string): { icon: Icon; tile: string } {
  switch (kind) {
    case "development": return { icon: CodeIcon, tile: "bg-cat-cyan/12 text-cat-cyan" };
    case "test": return { icon: FlaskIcon, tile: "bg-cat-violet/12 text-cat-violet" };
    case "staging": return { icon: StackIcon, tile: "bg-warn/12 text-warn" };
    case "production": return { icon: GlobeHemisphereWestIcon, tile: "bg-brand/10 text-brand dark:bg-brand/15" };
    case "onprem": return { icon: BuildingsIcon, tile: "bg-cat-pink/12 text-cat-pink" };
    default: return { icon: Server, tile: "bg-subtle text-muted" };
  }
}

function envState(env: any): { label: string; dot: string; text: string } {
  const a = env.active;
  if (env.target?.missing) return { label: "Target missing", dot: "bg-fail", text: "text-fail" };
  if (!a) return { label: "Idle", dot: "bg-line-strong", text: "text-faint" };
  if (a.status === "UNHEALTHY" || a.status === "FAILED") return { label: "Unhealthy", dot: "bg-fail", text: "text-fail" };
  if (a.status === "HEALTHY") return { label: "Healthy", dot: "bg-pass live-dot text-pass", text: "text-pass" };
  if (a.health_status === "not_observable") return { label: "Delivered", dot: "bg-info", text: "text-info" };
  if (IN_FLIGHT.has(a.status)) return { label: "In progress", dot: "bg-info", text: "text-info" };
  return { label: a.status.toLowerCase(), dot: "bg-faint", text: "text-muted" };
}

/** Stage marker above each card: number, state dot and a rail that runs to the next stage. */
function StageRail({ env, index, last }: { env: any; index: number; last: boolean }) {
  const st = envState(env);
  return (
    <div className="mb-2.5 flex items-center gap-2 pl-1" aria-hidden>
      <span className="grid h-5 min-w-5 place-items-center rounded-full border border-line-strong bg-panel px-1 text-[10.5px] font-semibold tabular-nums text-muted">{index + 1}</span>
      <span className={cx("h-2 w-2 shrink-0 rounded-full", st.dot)} />
      {!last && <span className="-mr-4 h-px flex-1 bg-gradient-to-r from-line-strong to-line-strong/40" />}
    </div>
  );
}

function EnvCard({ env, onDeploy }: { env: any; onDeploy: () => void }) {
  const t = env.target;
  const a = env.active;
  const k = kindStyle(env.kind);
  const st = envState(env);
  const gated = env.gate === "release";
  return (
    <article className={cx(
      "group flex flex-1 flex-col rounded-xl border bg-panel shadow-[0_1px_2px_oklch(0.2_0.02_240/0.05)] transition-[border-color,box-shadow] hover:border-line-strong hover:shadow-[0_6px_20px_-8px_oklch(0.2_0.02_240/0.18)]",
      st.text === "text-fail" ? "border-fail/40" : "border-line",
    )}>
      <header className="flex items-start gap-3 p-4 pb-3">
        <span className={cx("grid h-9 w-9 shrink-0 place-items-center rounded-lg", k.tile)}><k.icon size={18} weight="duotone" /></span>
        <div className="min-w-0 flex-1">
          <Link to={`/environments/${env.slug}`} className="block truncate text-[14px] leading-5 font-semibold tracking-tight hover:underline">{env.name}</Link>
          <div className={cx("mt-0.5 flex items-center gap-1.5 text-[12px] font-medium", st.text)}>
            <span className={cx("h-1.5 w-1.5 rounded-full", st.dot)} aria-hidden />{st.label}
          </div>
        </div>
      </header>

      <div className="mx-4 rounded-lg border border-line bg-subtle/45 px-3 py-3">
        {a ? (
          <>
            <div className="flex items-center justify-between gap-2 text-[12px] text-muted">
              <Link to={`/deployments/${a.id}`} className="truncate hover:text-fg hover:underline">{a.agent?.slug}</Link>
              {a.kind === "rollback" && <Badge tone="warn"><Undo2 size={10} /> rollback</Badge>}
            </div>
            <div className="mono mt-1 text-[22px] leading-7 font-semibold tracking-tight text-fg">{a.agent_version?.version}</div>
            <div className="mt-1.5 flex items-center justify-between gap-2 text-[11.5px] text-faint">
              <span className="whitespace-nowrap">since {ago(a.deployed_at)}</span>
              <span className="mono truncate">{short(a.artifact_digest, 10)}</span>
            </div>
          </>
        ) : (
          <div className="grid place-items-center gap-1 py-3 text-center">
            <CubeIcon size={18} className="text-faint" aria-hidden />
            <span className="text-[12.5px] text-faint">Nothing deployed yet</span>
          </div>
        )}
      </div>

      <dl className="space-y-1.5 px-4 pt-3 pb-4 text-[12px]">
        <div className="flex items-center justify-between gap-2">
          <dt className="text-faint">Gate</dt>
          <dd className={cx("inline-flex items-center gap-1 font-medium", gated ? "text-brand" : "text-muted")}>{gated ? <><Lock size={11} weight="bold" /> release PASS</> : <><Unlock size={11} /> none</>}</dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-faint">Policy</dt>
          <dd className="font-medium text-muted">{!gated ? "—" : env.require_approved_policy ? "approved only" : "any"}</dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-faint">Tests</dt>
          <dd className="font-medium text-muted">{!gated ? "—" : env.require_approved_tests ? "approved only" : "any"}</dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-faint">Promotes from</dt>
          <dd className="font-medium text-muted">{env.promote_from ?? "—"}</dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-faint">Deploy role</dt>
          <dd className="font-medium text-muted">{env.required_role}+</dd>
        </div>
        {env.last && env.last.id !== a?.id && (
          <div className="flex items-start justify-between gap-2">
            <dt className="shrink-0 text-faint">Last request</dt>
            <dd className="flex min-w-0 flex-wrap items-center justify-end gap-1"><Link className="mono hover:underline" to={`/deployments/${env.last.id}`}>{env.last.agent_version?.version}</Link><Status value={env.last.status} /></dd>
          </div>
        )}
      </dl>

      <footer className="mt-auto flex items-center gap-2 border-t border-line px-4 py-3">
        <span className="min-w-0 flex-1 truncate text-[11.5px] text-faint" title={t.missing ? undefined : `${t.name} · ${t.adapter}${t.endpoint ? ` · ${t.endpoint}` : ""}`}>
          {t.missing ? <span className="text-fail">Target {t.name} not configured</span> : <><span className="text-muted">{t.adapter}</span>{t.endpoint ? <> · <span className="mono">{t.endpoint.replace(/^https?:\/\//, "")}</span></> : <> · {t.name}</>}</>}
        </span>
        <Button size="sm" variant={a ? "default" : "primary"} onClick={onDeploy} disabled={!!t.missing}><Rocket size={12} /> Deploy</Button>
      </footer>
    </article>
  );
}

export function EnvironmentDetail() {
  const { slug } = useParams();
  const q = useQuery({ queryKey: ["environment", slug], queryFn: () => api(`/environments/${slug}`), refetchInterval: 4000 });
  const [open, setOpen] = useState(false);
  return (
    <Query q={q} skeleton="page">
      {(e: any) => (
        <>
          <PageHeader crumbs={<Link to="/environments" className="hover:text-fg">Environments</Link>} title={e.name}
            subtitle={<span className="flex flex-wrap items-center gap-2"><span>{e.kind}</span><Badge tone={e.gate === "release" ? "info" : "neutral"}>{e.gate === "release" ? "release gate" : "no gate"}</Badge>{e.promote_from && <span>promoted from {e.promote_from}</span>}<span>deploy role: {e.required_role}+</span><span>auto-rollback {e.auto_rollback ? "on" : "off"} after a deploy</span></span>}
            actions={<Button variant="primary" onClick={() => setOpen(true)}><Rocket size={13} /> Deploy</Button>} />
          <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
            <Panel title="Deployment history" pad={false}>
              <DataTable data={e.deployments} empty="No deployments" rowHref={(r: any) => `/deployments/${r.id}`} columns={[
                { header: "Version", id: "v", cell: ({ row }) => <div className="min-w-0"><div className="flex flex-wrap items-center gap-1.5"><span className="mono font-medium">{row.original.agent_version?.version}</span>{row.original.active && <Badge tone="pass">serving</Badge>}{row.original.kind === "rollback" && <Badge tone="warn"><Undo2 size={10} /> rollback</Badge>}</div><div className="truncate text-[11.5px] text-faint">{row.original.agent?.slug}</div></div> },
                { header: "Status", accessorKey: "status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                { header: "Decision", accessorKey: "decision", meta: { width: "7.5rem", hideBelow: "lg" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                { header: "Artifact", accessorKey: "artifact_digest", meta: { width: "8rem", hideBelow: "xl" }, cell: (c) => <Mono>{short(c.getValue(), 12)}</Mono> },
                { header: "When", accessorKey: "created_at", meta: { width: "6rem" }, cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
              ]} />
            </Panel>
            <div className="space-y-4">
              <Panel title="Serving"><Serving d={e.active} />{e.active && <div className="mt-2"><Link className="text-info hover:underline" to={`/deployments/${e.active.id}`}>Open deployment →</Link></div>}</Panel>
              {e.gate === "release" && <><Requirement env={e} kind="policy" /><Requirement env={e} kind="tests" /></>}
              <LaterRollback env={e} />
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
                    ["Behavior", <Behavior values={e.target.behavior} />],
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

const REQUIREMENTS = {
  policy: {
    field: "require_approved_policy", title: "Release policy", any: "any policy", accept: "Accept any policy", require: "Require an approved policy",
    on: "A release ships here only when a reviewer who did not write its policy approved that version of it. A rollback is not held up.",
    off: "Any policy is accepted: a release that passes a policy nobody else has read ships here.",
    warning: "Whoever may write a policy, a pipeline's key included, can then loosen it and ship a release that passes it. No second person takes part.",
    done: ["Only approved policies are accepted now", "Any policy is accepted now"],
  },
  tests: {
    field: "require_approved_tests", title: "Release tests", any: "any tests", accept: "Accept any tests", require: "Require approved tests",
    on: "A release ships here only when a reviewer read the scenarios, the datasets and the LLM judges it was decided on, exactly as they ran, and when it was compared with a version that was serving. A rollback is not held up.",
    off: "Any tests are accepted: a release that passes a test nobody else has read ships here.",
    warning: "Whoever may write a scenario, a pipeline's key included, can then take a check out of it and ship a release that passes. No second person takes part.",
    done: ["Only approved tests are accepted now", "Any tests are accepted now"],
  },
} as const;

/** Whether the environment takes only a release whose policy (ADR-0035) or tests (ADR-0036) were read. */
function Requirement({ env, kind }: { env: any; kind: keyof typeof REQUIREMENTS }) {
  const me = useMe();
  const qc = useQueryClient();
  const t = REQUIREMENTS[kind];
  const on = env[t.field];
  const save = useMutation({
    meta: { success: t.done[on ? 1 : 0] },
    mutationFn: () => api(`/environments/${env.slug}`, { method: "PATCH", json: { [t.field]: !on } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["environment", env.slug] }); qc.invalidateQueries({ queryKey: ["environments"] }); },
  });
  const change = async () => {
    if (!on || await confirmAction({ title: `${t.accept} in ${env.name}?`, body: t.warning, confirmLabel: t.accept })) save.mutate();
  };
  return (
    <Panel title={t.title} actions={<Badge tone={on ? "pass" : "warn"}>{on ? "approved only" : t.any}</Badge>}>
      <p className="text-muted">{on ? t.on : t.off}</p>
      {me.data?.role === "admin"
        ? <div className="mt-3"><Button size="sm" onClick={change} disabled={save.isPending}>{on ? t.accept : t.require}</Button></div>
        : <p className="mt-2 text-xs text-faint">An admin can change this.</p>}
      {save.error && <div className="mt-3"><ErrorState error={save.error} /></div>}
    </Panel>
  );
}

const WAITS = [15, 30, 60, 240];

/** What happens to a version that has worked and stops working (ADR-0047). */
function LaterRollback({ env }: { env: any }) {
  const me = useMe();
  const qc = useQueryClient();
  const stored: number = env.rollback_after_minutes;
  const save = useMutation({
    meta: { success: "Saved when it rolls back" },
    mutationFn: (minutes: number) => api(`/environments/${env.slug}`, { method: "PATCH", json: { rollback_after_minutes: minutes } }),
    onSuccess: (data) => { qc.setQueryData(["environment", env.slug], (old: any) => ({ ...old, ...data })); qc.invalidateQueries({ queryKey: ["environments"] }); },
  });
  const value = save.isPending ? save.variables : stored;
  const choices = WAITS.includes(value) || value === 0 ? WAITS : [...WAITS, value].sort((a, b) => a - b);
  if (env.target.missing || !env.target.health_observable) return null;
  return (
    <Panel title="If it breaks later" actions={<Badge tone="neutral">{value ? "rolls back" : "reports"}</Badge>}>
      <p className="text-muted">
        {value
          ? `A version that worked and then fails its health check for ${value} minutes is rolled back to the last healthy one, once.`
          : "It is marked unhealthy and reported. Somebody decides whether to roll back."}
      </p>
      {me.data?.role === "admin" ? (
        <div className="mt-3">
          <Label>Roll back by itself</Label>
          <Select value={String(value)} disabled={save.isPending} onChange={(ev) => save.mutate(Number(ev.target.value))} aria-label="Roll back by itself">
            <option value="0">Never</option>
            {choices.map((m) => <option key={m} value={String(m)}>After {m} minutes</option>)}
          </Select>
          <p className="mt-2 text-xs text-faint">If what broke is a database or a model provider, the older version needs it too.</p>
        </div>
      ) : <p className="mt-2 text-xs text-faint">An admin can change this.</p>}
      {save.error && <div className="mt-3"><ErrorState error={save.error} /></div>}
    </Panel>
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
  const unread = unreadTests(release);
  const lowRole = target && me.data && ROLE_RANK[me.data.role]! < ROLE_RANK[target.required_role]!;
  const submit = useMutation({
    mutationFn: () => post("/deployments", {
      environment: envSlug,
      reason,
      ...(gated || release ? { release_id: releaseId || release?.id } : { agent_version_id: versionId }),
    }),
    onSuccess: (d) => {
      // A refused request is recorded too (201): say which it was, not just "requested".
      if (d.status === "BLOCKED") toast.error("Deployment blocked", "A deployment check failed; the page lists which.");
      else if (d.status === "REVIEW_REQUIRED") toast.info("Deployment waits for a release review", "Approve the release, then request it again.");
      else toast.success("Deployment requested");
      qc.invalidateQueries();
      nav(`/deployments/${d.id}`);
    },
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
                  {versions.map((v) => <option key={v.id} value={v.id}>{v.artifact?.type ? versionLabel(v) : `${v.version} · no image, not deployable`}</option>)}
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
          <Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. promote 5.1.1 after review" /></div>
        <p className="text-xs text-faint">The platform checks the request deterministically (release decision for this exact artifact, promotion order, image binding) and records the outcome either way. Only the worker talks to the deployment target.</p>
        {release && target?.require_approved_policy && release.policy && !release.policy.approval && (
          <p className="text-xs text-warn">{target.name} takes only an approved policy, and nobody has approved <PolicyLink policy={release.policy} />. The request will be recorded and blocked by the <span className="mono">policy_approved</span> check.</p>
        )}
        {target?.require_approved_tests && unread.length > 0 && (
          <p className="text-xs text-warn">{target.name} takes only approved tests, and nobody has approved {unread.map((t, i) => <span key={t.name}>{i > 0 && ", "}<TestLink test={t} /></span>)} as this release ran {unread.length === 1 ? "it" : "them"}. The request will be recorded and blocked by the <span className="mono">tests_approved</span> check.</p>
        )}
        {lowRole && <p className="text-xs text-warn">Deploying to {target.slug} requires the {target.required_role} role; your key is {me.data.role}.</p>}
        {submit.error && <ErrorState error={submit.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!ready || !!lowRole || submit.isPending} onClick={() => submit.mutate()}>Request deployment</Button>
        </div>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------ deployment detail

/** The release's tests that nobody has approved, each once. */
function unreadTests(release: any): any[] {
  const open = (release?.tests ?? []).filter((t: any) => t.problem || !t.approval);
  return open.filter((t: any, i: number) => open.findIndex((x: any) => x.name === t.name) === i);
}

function TestLink({ test }: { test: any }) {
  return <Link className="mono underline" to={testHref(test)}>{test.name}</Link>;
}

function PolicyLink({ policy }: { policy: { id: string; slug: string; version: number } }) {
  return <Link className="mono underline" to={`/policies/${policy.id}?version=${policy.version}`}>{policy.slug} v{policy.version}</Link>;
}

/** What a check found; one about an approval leads to what somebody has to read. */
function CheckDetail({ check }: { check: any }) {
  const p = check.data?.policy;
  return <>{check.detail}{p && check.status !== "PASS" && <>. <Link className="text-info underline" to={`/policies/${p.id}?version=${p.version}`}>Open {p.slug} v{p.version}</Link></>}{check.status !== "PASS" && (check.data?.tests ?? []).filter((t: any) => t.id).map((t: any) => <span key={t.name}>. <span className="text-info">Open <TestLink test={t} /></span></span>)}</>;
}

const CHECK_TONE: Record<string, string> = { PASS: "text-pass", FAIL: "text-fail", REVIEW: "text-warn", WARN: "text-warn" };

function Behavior({ values, digest }: { values?: Record<string, string>; digest?: string | null }) {
  const entries = Object.entries(values ?? {});
  if (!entries.length) return <span className="text-muted">not declared by the target</span>;
  return (
    <div className="space-y-0.5">
      <div className="mono text-xs">{entries.map(([k, v]) => `${k}=${v}`).join(", ")}</div>
      {digest && <Mono copy={digest}>{short(digest, 18)}</Mono>}
    </div>
  );
}

function HealthCheckDialog({ hc, dep, onClose, onRetry }: { hc: { requested: boolean; result?: any; timedOut?: boolean; error?: unknown }; dep: any; onClose: () => void; onRetry: () => void }) {
  const r = hc.result;
  const healthy = r?.status === "healthy";
  const unobservable = r?.status === "not_observable";
  const phase: Phase = hc.error ? "failure" : r ? (healthy ? "success" : unobservable ? "warning" : "failure") : hc.timedOut ? "warning" : "running";
  const target = `${dep.environment} · ${dep.agent?.slug}@${dep.agent_version?.version}`;
  const imageOk = r && r.image !== undefined ? r.image === dep.artifact_digest : undefined;
  const steps: Step[] = [
    { label: "Health check requested", detail: hc.error ? (hc.error instanceof Error ? hc.error.message : String(hc.error)) : undefined, state: hc.error ? "fail" : hc.requested ? "done" : "active" },
    { label: "Worker probes the deployment", detail: hc.timedOut && !r ? "No result after 30 s. Is the worker running?" : undefined, state: hc.error ? "skip" : r ? "done" : hc.timedOut ? "fail" : hc.requested ? "active" : "pending" },
  ];
  if (r && !unobservable) {
    steps.push(
      { label: "Container runs the approved image", detail: r.image ? <span className="mono">{short(r.image, 18)}</span> : r.reason, state: imageOk === false || (r.reason && r.image === undefined) ? "fail" : imageOk ? "done" : "skip" },
      { label: "Container is running", detail: r.running === false ? r.reason : undefined, state: r.running ? "done" : r.running === false ? "fail" : "skip" },
      { label: "Health endpoint answered", detail: r.http_status ? `HTTP ${r.http_status}${r.agent_health?.version ? ` · agent reports ${r.agent_health.status ?? "ok"}, v${r.agent_health.version}` : ""}` : r.http_error ?? undefined, state: r.http_status === 200 ? "done" : r.http_status || r.http_error ? "fail" : "skip" },
    );
  }
  const headline = hc.error ? "Could not start the check" : r ? (healthy ? "Healthy" : unobservable ? "Not observable" : "Unhealthy") : hc.timedOut ? "Still waiting" : hc.requested ? "Checking health…" : "Starting…";
  const subline = r
    ? healthy ? `The deployment serves the approved artifact and responds. Checked ${ago(r.at)}.` : unobservable ? "The platform cannot reach this environment; health is reported by the customer." : r.reason ?? "The deployment did not pass the health check."
    : hc.timedOut ? "The check was requested but no result has arrived yet. The page keeps updating in the background." : target;
  return (
    <ProgressDialog open onClose={onClose} title="Health check" phase={phase} headline={headline} subline={subline} steps={steps}
      actions={!waitingPhase(phase) && <Button onClick={onRetry}><HeartPulse size={13} /> Check again</Button>} />
  );
}
const waitingPhase = (p: Phase) => p === "running";

export function DeploymentDetail() {
  const { id } = useParams();
  // Health check runs in the worker: the dialog shows it was requested, waits for a newer
  // health_checked_at on the deployment, then shows the result the adapter recorded.
  const [hc, setHc] = useState<null | { prev: string | null; requested: boolean; started: number; result?: any; timedOut?: boolean; error?: unknown }>(null);
  const waiting = !!hc && !hc.result && !hc.timedOut && !hc.error;
  const q = useQuery({
    queryKey: ["deployment", id],
    queryFn: () => api(`/deployments/${id}`),
    refetchInterval: (query) => (waiting ? 1000 : IN_FLIGHT.has((query.state.data as any)?.status) ? 1500 : 6000),
  });
  const [rbOpen, setRbOpen] = useState(false);
  const health = useMutation({
    mutationFn: () => post(`/deployments/${id}/health-check`),
    onSuccess: () => setHc((h) => h && { ...h, requested: true }),
    onError: (error) => setHc((h) => h && { ...h, error }),
  });
  const startHealth = (d: any) => { setHc({ prev: d.health_checked_at ?? null, requested: false, started: Date.now() }); health.mutate(); };
  const dep: any = q.data;
  useEffect(() => {
    if (!waiting || !hc?.requested || !dep) return;
    if (dep.health_checked_at && dep.health_checked_at !== hc.prev) {
      const minShow = Math.max(0, 900 - (Date.now() - hc.started));
      const t = setTimeout(() => setHc((h) => h && { ...h, result: { status: dep.health_status, at: dep.health_checked_at, ...(dep.details?.last_health ?? {}) } }), minShow);
      return () => clearTimeout(t);
    }
  }, [waiting, hc?.requested, hc?.prev, hc?.started, dep?.health_checked_at]);
  useEffect(() => {
    if (!waiting) return;
    const t = setTimeout(() => setHc((h) => (h && !h.result ? { ...h, timedOut: true } : h)), 30_000);
    return () => clearTimeout(t);
  }, [waiting]);
  return (
    <Query q={q} skeleton="page">
      {(d: any) => {
        const failed = (d.checks ?? []).filter((c: any) => c.status !== "PASS");
        const canRollback = d.active && ["DEPLOYED", "HEALTHY", "UNHEALTHY"].includes(d.status);
        return (
          <>
            <PageHeader
              crumbs={<><Link to="/environments" className="hover:text-fg">Environments</Link> / <Link to={`/environments/${d.environment}`} className="hover:text-fg">{d.environment}</Link></>}
              title={<span className="flex flex-wrap items-center gap-x-2">{d.kind === "rollback" ? "Rollback" : "Deployment"} {d.agent?.slug}<span className="mono whitespace-nowrap text-muted">@{d.agent_version?.version}</span> <Status value={d.status} /></span>}
              subtitle={<span>{d.active ? "serving" : "not serving"} · requested by {d.requested_by} · {ago(d.created_at)}{d.reason && <> · “{d.reason}”</>}</span>}
              actions={<>
                <Button onClick={() => startHealth(d)} disabled={!d.active || waiting}><HeartPulse size={13} /> {waiting ? "Checking…" : "Health check"}</Button>
                <Button variant="danger" onClick={() => setRbOpen(true)} disabled={!canRollback}><Undo2 size={13} /> Roll back</Button>
              </>}
            />
            {hc && <HealthCheckDialog hc={hc} dep={d} onClose={() => setHc(null)} onRetry={() => startHealth(d)} />}
            {d.status === "BLOCKED" && (
              <div className="mb-4 rounded-lg border border-fail/30 bg-fail/5 p-4 text-fail">
                <div className="text-base font-semibold">Deployment refused</div>
                <ul className="mt-1 space-y-0.5 text-fg">{failed.map((c: any) => <li key={c.check}><span className="mono">{c.check}</span>: <CheckDetail check={c} /></li>)}</ul>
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
                        <div><span className="mono">{c.check}</span> <span className="text-muted">— <CheckDetail check={c} /></span></div>
                      </li>
                    ))}
                  </ul>
                </Panel>
                <Panel title="Lifecycle" pad={false}>
                  <ol className="divide-y divide-line">
                    {(d.events ?? []).map((e: any) => (
                      <li key={e.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-3 py-1.5 md:flex-nowrap">
                        <span className="shrink-0 text-xs text-faint md:w-40">{dt(e.at)}</span>
                        <span className="shrink-0 md:w-32"><Status value={e.to} /></span>
                        <span className="min-w-0 text-muted max-md:basis-full">{e.reason}<span className="text-faint"> · {e.actor}</span></span>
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
                    ["Behavior", <Behavior values={d.behavior} digest={d.behavior_digest} />],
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
  const m = useMutation({ meta: { success: "Rollback requested" }, 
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
        <div><Label>Reason</Label><Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} /></div>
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
