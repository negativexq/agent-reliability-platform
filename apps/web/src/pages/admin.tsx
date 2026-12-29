import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type Icon, BuildingsIcon as Buildings, ClockCounterClockwiseIcon as ClockCounterClockwise, IdentificationCardIcon as IdentificationCard, KeyIcon as Key, MonitorIcon as Monitor, MoonIcon as Moon, PaintBrushIcon as PaintBrush, SunIcon as Sun, PlugsConnectedIcon as PlugsConnected, UserCircleIcon as UserCircle, UsersThreeIcon as UsersThree } from "@phosphor-icons/react";
import { type ReactNode, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Badge, Button, cx, DataTable, Dialog, ErrorState, FilterChips, Input, Json, Label, Mono, PageHeader, Panel, Query, Select, Sheet, confirmAction, Slot, LoadMore, toast } from "../components/ui";
import { AuditChain } from "../components/AuditChain";
import { PiiPolicySettings } from "../components/PiiPolicy";
import { RetentionSettings } from "../components/Retention";
import { usePaged } from "../lib/paging";
import { titleOf } from "../lib/evaluators";
import { type ThemeMode, useTheme } from "../lib/theme";
import { api, config, post } from "../lib/api";
import { ago, dt, LOCALE, short } from "../lib/format";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[12px] text-faint">{label}</dt>
      <dd className="mt-0.5 truncate text-[13px] text-fg">{children}</dd>
    </div>
  );
}

const VIA: Record<string, string> = { mcp: "MCP", ci: "CI" };

export function AuditPage() {
  const [type, setType] = useState("");
  const q = usePaged(["audit", type], `/audit-events${type ? `?resource_type=${type}` : ""}`, { pageSize: 100 });
  const [sel, setSel] = useState<any>(null);
  return (
    <>
      <PageHeader title="Audit logs" subtitle="Every change made in this workspace, who made it and when. Entries cannot be edited or deleted here, and a change made in the database shows."
        actions={<Select value={type} onChange={(e) => setType(e.target.value)} className="w-44" aria-label="Resource type"><option value="">All resources</option>{["agent", "agent_version", "dataset", "scenario", "test_suite", "evaluation_run", "policy", "release", "deployment", "environment"].map((t) => <option key={t}>{t}</option>)}</Select>} />
      <AuditChain />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable data={d.items} pageSize={false} dense empty="No audit events" selected={(e: any) => e.id === sel?.id} onRowClick={setSel} columns={[
              { header: "Time", meta: { width: "9.5rem" }, accessorKey: "created_at", cell: (c) => <span className="whitespace-nowrap text-muted">{dt(c.getValue())}</span> },
              { header: "Actor", meta: { width: "10rem" }, accessorKey: "actor", cell: (c) => <span className="flex min-w-0 items-center gap-1.5"><span className="truncate" title={c.getValue()}>{c.getValue()}</span>{c.row.original.data?.via && <Badge>{VIA[c.row.original.data.via] ?? c.row.original.data.via}</Badge>}</span> },
              { header: "Action", accessorKey: "action", cell: (c) => <span className="mono block truncate font-medium" title={c.getValue()}>{c.getValue()}</span> },
              { header: "Resource", id: "r", meta: { width: "13.5rem" }, cell: ({ row }) => <span className="inline-flex items-center gap-1.5 whitespace-nowrap"><Badge>{row.original.resource_type}</Badge><Mono>{short(row.original.resource_id)}</Mono>{row.original.resource_version && <span className="mono text-faint">v{row.original.resource_version}</span>}</span> },
            ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
      <Sheet open={!!sel} onClose={() => setSel(null)} label="Audit event" title={<span className="mono">{sel?.action}</span>} subtitle={sel && <>{dt(sel.created_at)} · by {sel.actor}</>}>
        {sel && (
          <div className="space-y-5">
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-lg border border-line bg-subtle/40 p-4">
              <Field label="Actor">{sel.actor}</Field>
              <Field label="Time">{dt(sel.created_at)}</Field>
              {sel.data?.api_key_id && <Field label="Made with">API key {sel.api_key ? <>“{sel.api_key}”</> : <Mono>{short(sel.data.api_key_id)}</Mono>}{sel.data.via && ` · ${VIA[sel.data.via] ?? sel.data.via}`}</Field>}
              <Field label="Resource">{sel.resource_type}{sel.resource_version && <span className="mono text-faint"> v{sel.resource_version}</span>}</Field>
              <Field label="Resource id"><Mono copy={sel.resource_id}>{short(sel.resource_id)}</Mono></Field>
              <Field label="Correlation id">{sel.correlation_id ? <Mono copy={sel.correlation_id}>{short(sel.correlation_id)}</Mono> : <span className="text-faint">—</span>}</Field>
              <Field label="Event id"><Mono copy={sel.id}>{short(sel.id)}</Mono></Field>
              <Field label="Place in the log">{sel.seq ? `Entry ${sel.seq.toLocaleString(LOCALE)}` : <span className="text-fail">none: not written by the platform</span>}</Field>
              <Field label="Hash">{sel.hash ? <Mono copy={sel.hash}>{short(sel.hash)}</Mono> : <span className="text-faint">—</span>}</Field>
            </dl>
            <section>
              <h3 className="mb-2 text-[13px] font-semibold">Event data</h3>
              <Json value={sel.data} maxHeight={9999} />
            </section>
          </div>
        )}
      </Sheet>
    </>
  );
}

const KIND_LABEL: Record<string, string> = { all: "All", deterministic: "Rule-based", semantic: "LLM judge" };
const kindLabel = (k: string) => KIND_LABEL[k] ?? k;
/** Judge docs start "LLM judge: Answer correctness. …"; the name and kind already say that. */
const evaluatorDoc = (e: any) => String(e?.doc ?? "").replace(/^LLM judge: [^.]+\.\s*/, "");

export function EvaluatorsPage() {
  const q = useQuery({ queryKey: ["evaluators"], queryFn: () => api("/evaluators") });
  const [sel, setSel] = useState<any>(null);
  // the kind filter lives in the address, so a filtered list can be linked to
  const [search, setSearch] = useSearchParams();
  const all: any[] = q.data ?? [];
  const kinds = ["all", ...Array.from(new Set(all.map((e) => e.kind as string))).sort()];
  const kind = kinds.includes(search.get("kind") ?? "") ? search.get("kind")! : "all";
  const setKind = (k: string) => {
    const next = new URLSearchParams(search);
    if (k === "all") next.delete("kind");
    else next.set("kind", k);
    setSearch(next, { replace: true });
  };
  return (
    <>
      <PageHeader
        title="Evaluators"
        subtitle="The built-in checks a scenario can use to decide pass or fail."
        actions={all.length > 0 && (
          <div className="rounded-lg border border-line bg-panel p-0.5">
            <FilterChips label="Kind" options={kinds} value={kind} onChange={setKind}
              render={(k) => <>{kindLabel(k)} <span className="ml-0.5 tabular-nums opacity-60">{k === "all" ? all.length : all.filter((e) => e.kind === k).length}</span></>} />
          </div>
        )}
      />
      <Panel pad={false}>
        <Query q={q}>
          {(data: any[]) => {
            const rows = kind === "all" ? data : data.filter((e) => e.kind === kind);
            return (
            <DataTable data={rows} empty={`No ${kindLabel(kind).toLowerCase()} evaluators`} selected={(e: any) => e.name === sel?.name} onRowClick={setSel} columns={[
              { header: "Check", accessorKey: "name", cell: ({ row }) => (
                <div className="min-w-0 py-0.5">
                  <div className="flex min-w-0 items-baseline gap-2">
                    <span className="font-medium text-fg">{titleOf(row.original.name)}</span>
                    <span className="mono truncate text-[11.5px] text-faint">{row.original.name}</span>
                  </div>
                  {evaluatorDoc(row.original) && <div className="mt-0.5 line-clamp-2 text-[12.5px] text-muted">{evaluatorDoc(row.original)}</div>}
                </div>
              ) },
              { header: "Kind", accessorKey: "kind", meta: { width: "8rem" }, cell: (c) => <Slot size="md"><Badge tone={c.getValue() === "semantic" ? "warn" : "neutral"}>{kindLabel(c.getValue())}</Badge></Slot> },
              { header: "Requires", accessorKey: "needs", meta: { width: "16rem" }, cell: (c) => <div className="flex flex-wrap gap-1">{((c.getValue() as string[]).length ? (c.getValue() as string[]) : ["output"]).map((n) => <span key={n} className="mono rounded bg-subtle px-1.5 py-0.5 text-[11px] text-muted">{n}</span>)}</div> },
              { header: "Version", accessorKey: "version", meta: { width: "6rem" }, cell: (c) => <span className="mono text-muted">{c.getValue()}</span> },
            ]} />
            );
          }}
        </Query>
      </Panel>
      <Sheet open={!!sel} onClose={() => setSel(null)} label="Evaluator" title={sel && titleOf(sel.name)} subtitle={sel && <><span className="mono">{sel.name}</span> · version {sel.version} · {kindLabel(sel.kind)}</>}>
        {sel && (
          <div className="space-y-5">
            {evaluatorDoc(sel) && <p className="text-[13.5px] leading-relaxed text-fg">{evaluatorDoc(sel)}</p>}
            {sel.kind === "semantic" && <p className="rounded-lg border border-warn/30 bg-warn/8 p-3 text-[12.5px] text-warn">LLM judge checks call the configured judge. Without a model provider and a judge they are INCONCLUSIVE, never PASS.</p>}
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-lg border border-line bg-subtle/40 p-4">
              <Field label="Kind">{kindLabel(sel.kind)}</Field>
              <Field label="Requires">{(sel.needs ?? []).join(", ") || "output"}</Field>
            </dl>
            <section>
              <h3 className="mb-2 text-[13px] font-semibold">Parameters schema</h3>
              <Json value={sel.params_schema} maxHeight={9999} />
            </section>
          </div>
        )}
      </Sheet>
    </>
  );
}

const THEMES: { mode: ThemeMode; label: string; hint: string; icon: Icon }[] = [
  { mode: "light", label: "Light", hint: "Bright background", icon: Sun },
  { mode: "dark", label: "Dark", hint: "Default", icon: Moon },
  { mode: "system", label: "System", hint: "Follows your device", icon: Monitor },
];

/** Small mock of the console in a given scheme, so each choice shows what it looks like. */
function ThemePreview({ dark }: { dark: boolean }) {
  const c = dark
    ? { bg: "#0b1117", panel: "#121a22", line: "#223040", fg: "#c9d4df", faint: "#4a5a6b" }
    : { bg: "#f3f5f7", panel: "#ffffff", line: "#dde3e9", fg: "#334155", faint: "#c3ccd6" };
  return (
    <svg viewBox="0 0 120 64" className="block h-auto w-full" aria-hidden>
      <rect width="120" height="64" fill={c.bg} />
      <rect x="6" y="8" width="22" height="3" rx="1.5" fill={c.fg} opacity="0.7" />
      {[16, 22, 28, 34].map((y) => <rect key={y} x="6" y={y} width="18" height="2.5" rx="1.25" fill={c.faint} />)}
      <rect x="34" y="6" width="80" height="52" rx="4" fill={c.panel} stroke={c.line} />
      <rect x="40" y="12" width="34" height="4" rx="2" fill={c.fg} opacity="0.8" />
      {[24, 32, 40, 48].map((y) => <rect key={y} x="40" y={y} width="68" height="3" rx="1.5" fill={c.faint} />)}
    </svg>
  );
}

function AppearanceSettings() {
  const { mode, setTheme } = useTheme();
  const systemDark = typeof window !== "undefined" && (window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? true);
  return (
    <div role="radiogroup" aria-label="Theme" className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      {THEMES.map((t) => {
        const active = t.mode === mode;
        const dark = t.mode === "system" ? systemDark : t.mode === "dark";
        return (
          <button
            key={t.mode}
            role="radio"
            aria-checked={active}
            onClick={() => setTheme(t.mode)}
            className={cx(
              "overflow-hidden rounded-xl border bg-panel text-left transition-[border-color,box-shadow]",
              active ? "border-brand" : "border-line hover:border-line-strong",
            )}
          >
            <div className="border-b border-line">
              <ThemePreview dark={dark} />
            </div>
            <div className="flex items-center gap-2.5 px-3 py-2.5">
              <t.icon size={16} weight={active ? "fill" : "regular"} className={active ? "text-fg" : "text-muted"} />
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-medium">{t.label}</div>
                <div className="text-[11.5px] text-faint">{t.hint}</div>
              </div>
              <span className={cx("grid h-4 w-4 place-items-center rounded-full border", active ? "border-brand bg-brand" : "border-line-strong")}>
                {active && <span className="h-1.5 w-1.5 rounded-full bg-brand-fg" />}
              </span>
            </div>
          </button>
        );
      })}
    </div>
  );
}

const initials = (email?: string) => (email ?? "?").split("@")[0]!.split(/[._-]/).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
const ROLE_TONE: Record<string, "info" | "pass" | "warn" | "neutral"> = { admin: "info", reviewer: "pass", operator: "warn" };

type SettingsTab = "account" | "appearance" | "workspace" | "personal-data" | "retention" | "connection" | "keys" | "members";
const SETTINGS_NAV: { id: SettingsTab; label: string; icon: Icon; title: string; description: string; adminOnly?: boolean }[] = [
  { id: "account", label: "Account", icon: UserCircle, title: "Account", description: "Who this browser is signed in as. Every action you take is recorded under this identity in the audit log." },
  { id: "appearance", label: "Appearance", icon: PaintBrush, title: "Appearance", description: "How the console looks in this browser. Other browsers and other members keep their own choice." },
  { id: "workspace", label: "Workspace", icon: Buildings, title: "Workspace", description: "What this workspace holds and the limits the server enforces. Limits are set by the operator in the API's environment, not here." },
  { id: "personal-data", label: "Personal data", icon: IdentificationCard, title: "Personal data", description: "What the platform masks before it stores a trace or test result, or sends a prompt to a model provider. A matched value is replaced before it reaches either." },
  { id: "retention", label: "Retention", icon: ClockCounterClockwise, title: "Retention and deletion", description: "How long production traces and check results are kept, and deleting an end user's traces on request. Every change and deletion is recorded in the audit log." },
  { id: "connection", label: "API connection", icon: PlugsConnected, title: "API connection", description: "The server this console talks to. Stored in this browser only; other browsers keep their own." },
  { id: "keys", label: "API keys", icon: Key, title: "API keys", description: "Keys for CI pipelines, SDKs and agents. A key is shown once and never has more access than its member's role." },
  { id: "members", label: "Members", icon: UsersThree, title: "Members", description: "People with access to this workspace and their roles. Invite someone, change a role, send a password link or remove a member. You cannot change yourself: another admin does.", adminOnly: true },
];

export function SettingsPage() {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me") });
  const [params, setParams] = useSearchParams();
  const isAdmin = me.data?.role === "admin";
  const nav = SETTINGS_NAV.filter((n) => !n.adminOnly || isAdmin);
  const tab = (nav.find((n) => n.id === params.get("tab")) ?? nav[0])!;
  return (
    <>
      <PageHeader title="Settings" subtitle="Your account, how this browser connects to the API, and who can access the workspace." />
      <div className="grid grid-cols-1 gap-6 md:grid-cols-[200px_minmax(0,1fr)]">
        <nav aria-label="Settings sections" className="flex gap-1 self-start overflow-x-auto md:flex-col md:overflow-visible">
          {nav.map((n) => {
            const active = n.id === tab.id;
            return (
              <button
                key={n.id}
                onClick={() => setParams(n.id === nav[0]!.id ? {} : { tab: n.id }, { replace: true })}
                aria-current={active ? "page" : undefined}
                className={cx(
                  "flex shrink-0 items-center gap-2.5 rounded-lg px-3 py-2 text-left text-[13px] transition-colors",
                  active ? "bg-brand font-medium text-brand-fg" : "text-muted hover:bg-subtle hover:text-fg",
                )}
              >
                <n.icon size={16} weight={active ? "fill" : "regular"} />
                {n.label}
              </button>
            );
          })}
        </nav>
        <section key={tab.id} className="animate-fade min-w-0 max-w-3xl">
          <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-[16px] font-semibold tracking-tight">{tab.title}</h2>
              <p className="mt-1 max-w-xl text-[13px] leading-relaxed text-muted">{tab.description}</p>
            </div>
            {tab.id === "keys" && <NewKeyButton isAdmin={isAdmin} />}
            {tab.id === "members" && <InviteButton />}
          </div>
          {tab.id === "account" && (
            <Query q={me}>
              {(m: any) => (
                <div className="overflow-hidden rounded-xl border border-line bg-panel">
                  <div className="flex items-center gap-4 p-4">
                    <span className="grid h-12 w-12 shrink-0 place-items-center rounded-full bg-brand text-[15px] font-semibold text-brand-fg">{initials(m.email)}</span>
                    <div className="min-w-0">
                      <div className="truncate text-[15px] font-medium">{m.email}</div>
                      <div className="mt-1"><Badge tone={ROLE_TONE[m.role] ?? "neutral"}>{m.role}</Badge></div>
                    </div>
                  </div>
                  <dl className="grid grid-cols-1 gap-4 border-t border-line bg-subtle/40 px-4 py-3 sm:grid-cols-2">
                    <Field label="Workspace"><Mono copy={m.workspace_id}>{short(m.workspace_id)}</Mono></Field>
                    <Field label="Signed in with">{m.session ? (m.session.via === "api_key" ? <span>API key <Mono>{short(m.api_key_id)}</Mono></span> : "Email and password") : m.api_key_id ? <span>API key <Mono>{short(m.api_key_id)}</Mono></span> : "—"}</Field>
                    {m.session && <Field label="Session ends if unused by">{dt(m.session.expires_at)}</Field>}
                    {m.session && <Field label="Session ends at the latest">{dt(m.session.ends_at)}</Field>}
                  </dl>
                </div>
              )}
            </Query>
          )}
          {tab.id === "account" && <SessionsList />}
          {tab.id === "appearance" && <AppearanceSettings />}
          {tab.id === "workspace" && <WorkspaceSettings />}
          {tab.id === "personal-data" && <PiiPolicySettings isAdmin={isAdmin} />}
          {tab.id === "retention" && <RetentionSettings isAdmin={isAdmin} />}
          {tab.id === "connection" && <ConnectionForm />}
          {tab.id === "keys" && <ApiKeysTable meKeyId={me.data?.api_key_id} />}
          {tab.id === "members" && <MembersList meEmail={me.data?.email} />}
          {tab.id === "members" && <PendingLinks />}
        </section>
      </div>
    </>
  );
}

/** "Firefox on macOS" from a User-Agent: enough to tell one's own browsers apart. */
function describeBrowser(ua: string | null | undefined) {
  if (!ua) return "Unknown browser";
  const browser = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : null;
  const os = /iPhone|iPad/.test(ua) ? "iOS" : /Android/.test(ua) ? "Android" : /Mac OS X|Macintosh/.test(ua) ? "macOS" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : null;
  if (browser && os) return `${browser} on ${os}`;
  return browser ?? os ?? ua.slice(0, 60);
}

/** The signed-in person's own sessions: where they are signed in, and a way to end them. */
function SessionsList() {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => api("/auth/sessions") });
  const refresh = () => qc.invalidateQueries({ queryKey: ["sessions"] });
  const end = useMutation({ meta: { success: "Session ended", errorToast: true }, mutationFn: (id: string) => api(`/auth/sessions/${id}`, { method: "DELETE" }), onSuccess: refresh });
  const others = useMutation({
    meta: { success: (r: any) => (r.revoked === 1 ? "Signed out of 1 other session" : `Signed out of ${r.revoked} other sessions`), errorToast: true },
    mutationFn: () => post("/auth/sessions/revoke-others"),
    onSuccess: refresh,
  });
  return (
    <div className="mt-6">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[14px] font-semibold">Where you're signed in</h3>
          <p className="mt-0.5 max-w-xl text-[12.5px] text-muted">Each browser has its own session. End one you don't recognize, or sign out everywhere but here. API keys are not affected.</p>
        </div>
        <Button
          variant="danger"
          disabled={others.isPending || !sessions.data?.some((r: any) => !r.current)}
          onClick={async () => { if (await confirmAction({ title: "Sign out of all other sessions?", body: "Every other browser signed in as you is signed out at its next request. This browser stays signed in.", confirmLabel: "Sign out others" })) others.mutate(); }}
        >
          Sign out other sessions
        </Button>
      </div>
      <Query q={sessions}>
        {(rows: any[]) => (
          <div className="overflow-hidden rounded-xl border border-line bg-panel">
            <SessionsTable rows={rows} empty="No sessions: you are using an API key." busy={end.isPending} onEnd={(id) => end.mutate(id)} />
          </div>
        )}
      </Query>
    </div>
  );
}

function SessionsTable({ rows, empty, busy, onEnd }: { rows: any[]; empty: string; busy: boolean; onEnd: (id: string) => void }) {
  return (
    <DataTable data={rows} dense empty={empty} columns={[
      { header: "Browser", id: "b", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.user_agent ?? undefined}>{describeBrowser(row.original.user_agent)}</div><div className="truncate text-[11.5px] text-faint" title={dt(row.original.created_at)}>{row.original.via === "api_key" ? "API key" : "Password"}, signed in {ago(row.original.created_at)}</div></div> },
      { header: "Last active", accessorKey: "last_seen_at", meta: { width: "6.5rem", hideBelow: "md" }, cell: ({ row }) => <span className="whitespace-nowrap text-muted" title={`Ends ${dt(row.original.expires_at)} if unused`}>{row.original.current ? "now" : ago(row.original.last_seen_at)}</span> },
      { header: "", id: "a", meta: { width: "6.5rem" }, cell: ({ row }) => <div className="flex justify-end">{row.original.current ? <Badge tone="info">this browser</Badge> : <Button size="sm" variant="danger" disabled={busy} onClick={async () => { if (await confirmAction({ title: `End the session in ${describeBrowser(row.original.user_agent)}?`, body: "That browser is signed out at its next request.", confirmLabel: "End session" })) onEnd(row.original.id); }}>End</Button>}</div> },
    ]} />
  );
}

/** Where another member is signed in, for an admin: a lost laptop, or somebody who should not be in now. */
function MemberSessions({ m, onClose }: { m: any; onClose: () => void }) {
  const qc = useQueryClient();
  const path = `/members/${encodeURIComponent(m.email)}/sessions`;
  const sessions = useQuery({ queryKey: ["member-sessions", m.email], queryFn: () => api(path) });
  const end = useMutation({
    meta: { success: (r: any) => (r.revoked === 1 ? "Ended 1 session" : `Ended ${r.revoked} sessions`), errorToast: true },
    mutationFn: (id?: string) => api(id ? `${path}?session_id=${id}` : path, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["member-sessions", m.email] }),
  });
  return (
    <Dialog open onClose={onClose} title={`Where ${m.name || m.email} is signed in`}>
      <div className="space-y-4">
        <Query q={sessions}>
          {(rows: any[]) => (
            <>
              <div className="overflow-hidden rounded-xl border border-line bg-panel">
                <SessionsTable rows={rows} empty="Not signed in anywhere." busy={end.isPending} onEnd={(id) => end.mutate(id)} />
              </div>
              {rows.length > 0 && (
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="max-w-sm text-[12.5px] text-muted">They can sign in again, and their API keys go on working. To keep them out, remove them from the workspace.</p>
                  <Button variant="danger" disabled={end.isPending} onClick={async () => { if (await confirmAction({ title: `Sign ${m.name || m.email} out everywhere?`, body: "Every browser signed in as them is signed out at its next request.", confirmLabel: "Sign out everywhere" })) end.mutate(undefined); }}>Sign out everywhere</Button>
                </div>
              )}
            </>
          )}
        </Query>
      </div>
    </Dialog>
  );
}

type Probe = { state: "idle" | "testing" | "ok" | "fail"; detail?: string };

function ConnectionForm() {
  const nav = useNavigate();
  const [url, setUrl] = useState(config.url);
  const [probe, setProbe] = useState<Probe>({ state: "idle" });
  const base = url.trim().replace(/\/$/, "");
  const dirty = base !== config.url;

  async function test() {
    setProbe({ state: "testing" });
    const started = performance.now();
    try {
      const res = await fetch(`${base}/health`);
      const took = Math.round(performance.now() - started);
      setProbe(res.ok ? { state: "ok", detail: `The API answered in ${took} ms.` } : { state: "fail", detail: `Server answered ${res.status}.` });
    } catch {
      setProbe({ state: "fail", detail: "Could not reach the server. Check the URL and that the API is running." });
    }
  }

  // A session belongs to one server: moving to another means signing in there.
  async function save() {
    await post("/auth/sign-out").catch(() => undefined);
    config.setUrl(base);
    nav("/login", { replace: true });
  }

  return (
    <div className="rounded-xl border border-line bg-panel">
      <div className="p-4">
        <Label>API URL</Label>
        <Input value={url} onChange={(e) => { setUrl(e.target.value); setProbe({ state: "idle" }); }} placeholder="http://localhost:8000" spellCheck={false} className="max-w-lg" />
        <p className="mt-2 max-w-prose text-[12.5px] text-muted">Your session is a cookie this browser keeps for this server; the console cannot read it. Changing the server signs you out here, and you sign in again on the new one.</p>
      </div>
      <div className="flex flex-wrap items-center gap-3 border-t border-line bg-subtle/40 px-4 py-2.5">
        <div className="min-w-0 flex-1 text-[12.5px]" aria-live="polite">
          {probe.state === "idle" && <span className="text-faint">{dirty ? "Unsaved change. Test the connection before saving." : "Saved in this browser."}</span>}
          {probe.state === "testing" && <span className="text-muted">Testing connection…</span>}
          {probe.state === "ok" && <span className="inline-flex items-center gap-1.5 text-pass"><span className="h-2 w-2 rounded-full bg-pass" />{probe.detail}</span>}
          {probe.state === "fail" && <span className="inline-flex items-center gap-1.5 text-fail"><span className="h-2 w-2 rounded-full bg-fail" />{probe.detail}</span>}
        </div>
        <Button onClick={test} disabled={!base || probe.state === "testing"}>Test connection</Button>
        <Button variant="primary" disabled={!dirty || !base} onClick={save}>Save and sign in again</Button>
      </div>
    </div>
  );
}

/** What a key may do. None but the last can do what a person signs for (core/auth.py). */
const KEY_USES = [
  { value: "api", option: "The API, by the member's role", short: "API, cannot sign", hint: "For scripts and services. It does what its member's role allows, except what a person signs for: it cannot approve a release, decide an approval, open the console, or change members, keys and gateways." },
  { value: "read", option: "The API, read only", short: "API, read only", hint: "For a dashboard, a report or a script that only looks. It reads what a viewer can see and changes nothing." },
  { value: "mcp:read", option: "MCP: read only", short: "MCP, read only", hint: "For a coding agent. It works on the MCP endpoint and opens nothing in the REST API." },
  { value: "mcp:write", option: "MCP: read, and the write tools", short: "MCP, write tools", hint: "For a coding agent you let save scenarios, start runs and handle findings. It works on the MCP endpoints only and can never approve a release." },
  { value: "ci", option: "CI: run evaluations and ask the gate", short: "CI", hint: "For a pipeline. It works as an engineer at most, and can never approve a release, sign in or make keys." },
  { value: "full", option: "Everything, signing included", short: "everything, can sign", hint: "Whoever holds it can approve a release in your name and open the console as you. Keep it to yourself: never give it to an agent, a script or a pipeline." },
];
const AGENT_USES = ["read", "ci", "mcp:read"]; // the uses a key can have that is held to one agent
const expired = (k: any) => !!k.expires_at && new Date(k.expires_at) <= new Date();
const endDay = (at: string | number) => new Date(at).toLocaleDateString(LOCALE, { month: "short", day: "numeric", year: "numeric" });
const timeLeft = (at: string) => {
  const hours = Math.ceil((new Date(at).getTime() - Date.now()) / 3_600_000);
  return hours <= 0 ? "ended" : hours <= 24 ? `in ${hours} h` : `in ${Math.ceil(hours / 24)} days`;
};
/** The day a key stops working, in words; amber when it is near, while it can still be replaced. */
function KeyEnd({ k }: { k: any }) {
  if (k.revoked_at) return <span className="text-faint">–</span>;
  if (!k.expires_at) return <span className="text-muted">Never</span>;
  return (
    <div title={dt(k.expires_at)}>
      <div className="whitespace-nowrap text-muted">{endDay(k.expires_at)}</div>
      <div className={cx("text-[11.5px]", k.ends_soon ? "text-warn" : "text-faint")}>{timeLeft(k.expires_at)}</div>
    </div>
  );
}

/** What to paste where the coding agent runs: one command for Claude Code, address and header for the rest. */
function McpConnect({ use, apiKey }: { use: string; apiKey: string }) {
  const write = use === "mcp:write";
  const url = `${config.url}/api/v1/mcp${write ? "/write" : ""}`;
  const command = `claude mcp add --transport http ${write ? "agentreliability-write" : "agentreliability"} ${url} --header "Authorization: Bearer ${apiKey}"`;
  return (
    <div>
      <div className="mb-1.5 text-[12.5px] font-medium text-fg">Connect Claude Code</div>
      <div className="rounded-lg border border-line bg-subtle px-3 py-2.5"><Mono copy={command} className="text-[12px]">{command}</Mono></div>
      <p className="mt-1.5 text-[12px] text-muted">Run it in your project. The key is in it, and Claude Code keeps it in its own settings. Another client takes the address <Mono copy={url}>{url}</Mono> and this key as a bearer token.</p>
      <p className="mt-1.5 text-[12px] text-muted">Then ask it, for example, “which findings are open, and what happened in the worst one?”</p>
    </div>
  );
}

function NewKeyButton({ isAdmin }: { isAdmin: boolean }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  // what the key may do: one of KEY_USES, "telemetry:<agent>" or "proxy:<agent>"
  const [use, setUse] = useState("api");
  const [only, setOnly] = useState(""); // the one agent the key is held to; "": every agent
  // days until the key ends; null: not chosen, so what suits its use
  const [chosenDays, setDays] = useState<string | null>(null);
  const [what, agent] = [use.split(":")[0], use.slice(use.indexOf(":") + 1)];
  // a component that sends records would fall silent on the day its key ends
  const days = chosenDays ?? (what === "telemetry" || what === "proxy" ? "" : "90");
  const oneUse = KEY_USES.find((u) => u.value === use);
  const holdable = AGENT_USES.includes(use);
  const qc = useQueryClient();
  const members = useQuery({ queryKey: ["members"], queryFn: () => api("/members"), enabled: isAdmin && open });
  const agents = useQuery({ queryKey: ["agents", "key-form"], queryFn: () => api("/agents"), enabled: open });
  const agentRows: any[] = Array.isArray(agents.data) ? agents.data : (agents.data as any)?.items ?? [];
  const create = useMutation({ meta: { success: "API key created" }, mutationFn: () => post("/api-keys", { name, email: email || null, telemetry_agent: what === "telemetry" ? agent : null, model_proxy_agent: what === "proxy" ? agent : null, use: oneUse?.value ?? null, agent: holdable && only ? only : null, expires_in_days: days ? Number(days) : null }), onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }) });
  const close = () => { setOpen(false); setName(""); setEmail(""); setUse("api"); setOnly(""); setDays(null); create.reset(); };
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>New API key</Button>
      <Dialog open={open} onClose={close} title={create.data ? "Copy your new key" : "New API key"}>
        {create.data ? (
          <div className="space-y-4">
            <p className="text-[13px] text-muted">{create.data.warning} {create.data.expires_at ? <>It works until <span className="font-medium text-fg">{endDay(create.data.expires_at)}</span>.</> : "It does not expire."}</p>
            <div className="rounded-lg border border-warn/40 bg-warn/5 px-3 py-2.5"><Mono copy={create.data.key} className="break-all text-fg">{create.data.key}</Mono></div>
            {what === "mcp" && <McpConnect use={use} apiKey={create.data.key} />}
            <div className="flex justify-end"><Button variant="primary" onClick={close}>I've copied it</Button></div>
          </div>
        ) : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (name) create.mutate(); }}>
            <div><Label hint="where it will be used">Name</Label><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="ci-pipeline" /></div>
            {isAdmin && (
              <div><Label hint="admins can issue keys for others">For member</Label>
                <Select aria-label="For member" value={email} onChange={(e) => { setEmail(e.target.value); if (e.target.value && use === "full") setUse("api"); }}><option value="">Myself</option>{(members.data ?? []).map((m: any) => <option key={m.email} value={m.email}>{m.email} ({m.role})</option>)}</Select>
              </div>
            )}
            <div><Label hint="as little as its use needs">Access</Label>
              <Select aria-label="Access" value={use} onChange={(e) => setUse(e.target.value)}>
                {KEY_USES.filter((u) => u.value !== "full" || !email).map((u) => <option key={u.value} value={u.value}>{u.option}</option>)}
                {agentRows.map((a: any) => <option key={a.id} value={`telemetry:${a.slug}`}>Only send traces of {a.slug}</option>)}
                {agentRows.map((a: any) => <option key={a.id} value={`proxy:${a.slug}`}>Only the model proxy of {a.slug}</option>)}
              </Select>
              {oneUse && <p className={cx("mt-1.5 text-[12px]", use === "full" ? "text-warn" : "text-muted")}>{oneUse.hint}</p>}
              {what === "proxy" && <p className="mt-1.5 text-[12px] text-muted">For <span className="mono">agentrel-model-proxy</span> in front of {agent}'s model. It can report what the proxy saw, and nothing else. Keep it from the agent: with it, the agent could report for the proxy.</p>}
              {what === "telemetry" && <p className="mt-1.5 text-[12px] text-muted">This key can send traces that name a version of {agent}, and nothing else: no reading, no other agent.</p>}
            </div>
            {holdable && agentRows.length > 0 && (
              <div><Label hint="a leaked key shows no other agent">Agent</Label>
                <Select aria-label="Agent" value={only} onChange={(e) => setOnly(e.target.value)}>
                  <option value="">Every agent</option>
                  {agentRows.map((a: any) => <option key={a.id} value={a.slug}>Only {a.slug}</option>)}
                </Select>
                {only && <p className="mt-1.5 text-[12px] text-muted">{use === "ci" ? `It registers versions of ${only}, runs its tests and asks the gate. It cannot write policies, scenarios or test suites, and cannot deploy.` : `It finds nothing of another agent. Policies, and tests that name no agent, stay readable.`}</p>}
              </div>
            )}
            <div><Label hint="a leaked key stops by itself">Expires</Label>
              <Select aria-label="Expires" value={days} onChange={(e) => setDays(e.target.value)}>
                <option value="30">In 30 days</option>
                <option value="90">In 90 days</option>
                <option value="365">In a year</option>
                <option value="">Never, until revoked</option>
              </Select>
              {days && <p className="mt-1.5 text-[12px] text-muted">Works until {endDay(Date.now() + Number(days) * 86_400_000)}. Clients using it get 401 after that.</p>}
            </div>
            {create.error && <ErrorState error={create.error} />}
            <div className="flex justify-end gap-2"><Button type="button" onClick={close}>Cancel</Button><Button type="submit" variant="primary" disabled={!name || create.isPending}>{create.isPending ? "Creating…" : "Create key"}</Button></div>
          </form>
        )}
      </Dialog>
    </>
  );
}

function ApiKeysTable({ meKeyId }: { meKeyId?: string }) {
  const keys = useQuery({ queryKey: ["api-keys"], queryFn: () => api("/api-keys") });
  const qc = useQueryClient();
  const [showRevoked, setShowRevoked] = useState(false);
  const revoke = useMutation({ meta: { success: "API key revoked", errorToast: true }, mutationFn: (id: string) => api(`/api-keys/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }) });
  return (
    <Query q={keys}>
      {(rows: any[]) => {
        const revoked = rows.filter((r) => r.revoked_at).length;
        const shown = showRevoked ? rows : rows.filter((r) => !r.revoked_at);
        return (
          <div className="overflow-hidden rounded-xl border border-line bg-panel">
            <DataTable data={shown} dense empty="No active keys" columns={[
              { header: "Name", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className={cx("truncate", row.original.revoked_at ? "text-faint line-through" : "font-medium")} title={row.original.name}>{row.original.name}</div><div className="text-[11.5px] text-faint [overflow-wrap:anywhere]"><span className="mono">{row.original.prefix}…</span>{(row.original.use || row.original.full) && <span title={row.original.full ? "Whoever holds this key can do everything its member can, approving included" : undefined}> · {KEY_USES.find((u) => u.value === (row.original.use ?? "full"))?.short}</span>}{row.original.agent && <span> · {row.original.agent.slug ?? "a deleted agent"} only</span>}{row.original.telemetry_agent && <span> · traces of {row.original.telemetry_agent.slug ?? "a deleted agent"} only</span>}{row.original.model_proxy_agent && <span> · model proxy of {row.original.model_proxy_agent.slug ?? "a deleted agent"} only</span>}{row.original.gateway && <span> · receipts of gateway {row.original.gateway.name ?? "(deleted)"} only</span>}</div><div className="truncate text-[11.5px] text-faint xl:hidden" title={row.original.user}><span className="lg:hidden">{row.original.revoked_at ? "revoked · " : expired(row.original) ? "expired · " : row.original.id === meKeyId ? "your session · " : ""}</span>{row.original.last_used_at ? `used ${ago(row.original.last_used_at)}` : "never used"} · {row.original.user}</div></div> },
              { header: "Member", accessorKey: "user", meta: { width: "10.5rem", hideBelow: "xl" }, cell: (c) => <span className="block truncate text-muted" title={c.getValue()}>{c.getValue()}</span> },
              { header: "Last used", accessorKey: "last_used_at", meta: { width: "5.75rem", hideBelow: "xl" }, cell: ({ row }) => <span className="text-muted" title={`Created ${dt(row.original.created_at)}`}>{row.original.last_used_at ? ago(row.original.last_used_at) : "never"}</span> },
              { header: "Expires", accessorKey: "expires_at", meta: { width: "7rem", narrow: "6.25rem" }, cell: ({ row }) => <KeyEnd k={row.original} /> },
              { header: "Status", id: "s", meta: { width: "7rem", hideBelow: "lg" }, cell: ({ row }) => row.original.revoked_at ? <Badge tone="fail">revoked</Badge> : expired(row.original) ? <Badge tone="warn">expired</Badge> : row.original.id === meKeyId ? <Badge tone="info">your session</Badge> : <Badge tone="pass">active</Badge> },
              { header: "", id: "a", meta: { width: "5.5rem" }, cell: ({ row }) => <div className="flex justify-end">{!row.original.revoked_at && row.original.id !== meKeyId && <Button size="sm" variant="danger" disabled={revoke.isPending} onClick={async () => { if (await confirmAction({ title: `Revoke "${row.original.name}"?`, body: "Clients using this key get 401 from now on. A revoked key cannot be restored; create a new one instead.", confirmLabel: "Revoke key" })) revoke.mutate(row.original.id); }}>Revoke</Button>}</div> },
            ]} />
            {revoked > 0 && (
              <button onClick={() => setShowRevoked((v) => !v)} className="w-full border-t border-line px-4 py-2 text-left text-[12.5px] text-muted hover:bg-subtle hover:text-fg">
                {showRevoked ? "Hide revoked keys" : `Show ${revoked} revoked ${revoked === 1 ? "key" : "keys"}`}
              </button>
            )}
          </div>
        );
      }}
    </Query>
  );
}

const USAGE: [key: string, label: string, to?: string][] = [
  ["members", "Members", "/settings?tab=members"],
  ["active_api_keys", "Active API keys", "/settings?tab=keys"],
  ["agents", "Agents", "/agents"],
  ["datasets", "Datasets", "/datasets"],
  ["evaluation_runs", "Evaluation runs", "/runs"],
  ["releases", "Releases", "/releases"],
];

const fmtLimit = (v: number, unit: string) => {
  if (unit !== "bytes") return v.toLocaleString(LOCALE);
  const mb = v / (1024 * 1024);
  return mb >= 1 ? `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB` : `${Math.round(v / 1024)} KB`;
};

function WorkspaceSettings() {
  const ws = useQuery({ queryKey: ["workspace"], queryFn: () => api("/workspace") });
  return (
    <Query q={ws}>
      {(w: any) => (
        <div className="space-y-6">
          <div className="overflow-hidden rounded-xl border border-line bg-panel">
            <dl className="grid grid-cols-1 gap-4 p-4 sm:grid-cols-3">
              <Field label="Name">{w.name}</Field>
              <Field label="Slug"><Mono>{w.slug}</Mono></Field>
              <Field label="Created">{dt(w.created_at)}</Field>
            </dl>
            <div className="grid grid-cols-2 gap-px border-t border-line bg-line sm:grid-cols-3">
              {USAGE.map(([k, label, to]) => (
                <Link key={k} to={to!} className="group bg-panel px-4 py-3 transition-colors hover:bg-subtle">
                  <div className="text-[12px] text-faint group-hover:text-muted">{label}</div>
                  <div className="mt-0.5 text-[18px] font-semibold tabular-nums">{(w.usage?.[k] ?? 0).toLocaleString(LOCALE)}</div>
                </Link>
              ))}
            </div>
          </div>

          <div>
            <h3 className="mb-2 text-[13.5px] font-semibold">Limits</h3>
            <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-panel">
              {w.limits.map((l: any) => (
                <li key={l.key} className="flex items-center justify-between gap-4 px-4 py-2.5">
                  <div className="min-w-0">
                    <div className="text-[13px] font-medium">{l.label}</div>
                    <div className="text-[12px] text-muted">{l.description}</div>
                  </div>
                  <div className="shrink-0 text-right">
                    <div className="text-[14px] font-semibold tabular-nums" title={`Set by AGENTREL_${l.key.toUpperCase()}`}>{fmtLimit(l.value, l.unit)}</div>
                    <div className="mono hidden text-[11px] text-faint sm:block" title="Environment variable that sets this limit">AGENTREL_{l.key.toUpperCase()}</div>
                  </div>
                </li>
              ))}
            </ul>
          </div>

          {w.allowed_agent_hosts && (
            <div>
              <h3 className="text-[13.5px] font-semibold">Allowed hosts</h3>
              <p className="mt-0.5 mb-2 text-[12px] text-muted">The only hosts the server will call. Requests to anything else are blocked. Visible to admins only.</p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {[["Agents and state endpoints", w.allowed_agent_hosts, "AGENTREL_ALLOWED_AGENT_HOSTS"], ["Model providers", w.allowed_model_hosts, "AGENTREL_ALLOWED_MODEL_HOSTS"]].map(([label, hosts, env]) => (
                  <div key={label as string} className="rounded-xl border border-line bg-panel p-3">
                    <div className="text-[12.5px] font-medium">{label as string}</div>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {(hosts as string[]).length ? (hosts as string[]).map((h) => <span key={h} className="mono rounded-md border border-line bg-subtle px-1.5 py-0.5 text-[11.5px]">{h}</span>) : <span className="text-[12px] text-faint">None: all outbound calls are blocked.</span>}
                    </div>
                    <div className="mono mt-2 text-[11px] text-faint">{env as string}</div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </Query>
  );
}

/** The link a person opens. The token goes after `#`, so it never reaches a server log or a Referer. */
const accessUrl = (token: string) => `${window.location.origin}/accept#${token}`;

function LinkCreated({ link, onDone }: { link: any; onDone: () => void }) {
  const url = accessUrl(link.token);
  const invite = link.purpose === "invite";
  return (
    <div className="space-y-4">
      <p className="text-[13px] text-muted">
        Send this link to <span className="font-medium text-fg">{link.email}</span> yourself, by chat or email.{" "}
        {invite ? <>Opening it, they choose a password and join as <span className="font-medium text-fg">{link.role}</span>.</> : "Opening it, they choose a new password; their other sessions end."}{" "}
        It works once, until {dt(link.expires_at)}, and cannot be shown again.
      </p>
      <div className="rounded-lg border border-warn/40 bg-warn/5 px-3 py-2.5"><Mono copy={url} className="break-all text-fg">{url}</Mono></div>
      <div className="flex justify-end"><Button variant="primary" onClick={onDone}>I've copied it</Button></div>
    </div>
  );
}

function InviteButton() {
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("engineer");
  const qc = useQueryClient();
  const create = useMutation({ meta: { success: "Invite created" }, mutationFn: () => post("/members/invites", { email: email.trim(), name, role }), onSuccess: () => qc.invalidateQueries({ queryKey: ["member-links"] }) });
  const close = () => { setOpen(false); setEmail(""); setName(""); setRole("engineer"); create.reset(); };
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>Invite member</Button>
      <Dialog open={open} onClose={close} title={create.data ? "Send the invite link" : "Invite a member"}>
        {create.data ? (
          <LinkCreated link={create.data} onDone={close} />
        ) : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (email.trim()) create.mutate(); }}>
            <div><Label>Email</Label><Input autoFocus type="email" aria-label="Email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" required /></div>
            <div><Label hint="optional; they can change it">Name</Label><Input aria-label="Name" value={name} onChange={(e) => setName(e.target.value)} /></div>
            <div><Label>Role</Label>
              <Select aria-label="Role" value={role} onChange={(e) => setRole(e.target.value)}>
                <option value="viewer">viewer: reads everything</option>
                <option value="engineer">engineer: runs evaluations, edits tests and agents</option>
                <option value="reviewer">reviewer: also approves releases</option>
                <option value="admin">admin: also manages members, keys and settings</option>
              </Select>
            </div>
            <p className="text-[12px] text-muted">You get a link to send them. They are a member once they open it and choose a password; until then they have no access.</p>
            {create.error && <ErrorState error={create.error} />}
            <div className="flex justify-end gap-2"><Button type="button" onClick={close}>Cancel</Button><Button type="submit" variant="primary" disabled={!email.trim() || create.isPending}>{create.isPending ? "Creating…" : "Create invite link"}</Button></div>
          </form>
        )}
      </Dialog>
    </>
  );
}

function MembersList({ meEmail }: { meEmail?: string }) {
  const members = useQuery({ queryKey: ["members"], queryFn: () => api("/members") });
  const qc = useQueryClient();
  const link = useMutation({ meta: { errorToast: true }, mutationFn: (email: string) => post(`/members/${encodeURIComponent(email)}/password-link`), onSuccess: () => qc.invalidateQueries({ queryKey: ["member-links"] }) });
  const refresh = () => { qc.invalidateQueries({ queryKey: ["members"] }); qc.invalidateQueries({ queryKey: ["member-links"] }); qc.invalidateQueries({ queryKey: ["api-keys"] }); };
  const role = useMutation({ meta: { errorToast: true }, mutationFn: (v: { email: string; role: string }) => api(`/members/${encodeURIComponent(v.email)}`, { method: "PATCH", json: { role: v.role } }), onSuccess: (r: any) => { toast.success(`${r.name || r.email} is now ${r.role}`); refresh(); } });
  const remove = useMutation({ meta: { errorToast: true }, mutationFn: (email: string) => api(`/members/${encodeURIComponent(email)}`, { method: "DELETE" }), onSuccess: (_r: any, email: string) => { toast.success(`Removed ${email}`); refresh(); } });
  const [sessionsOf, setSessionsOf] = useState<any>(null);
  async function changeRole(m: any, next: string) {
    if (next === m.role) return;
    if (next === "admin" && !(await confirmAction({ title: `Make ${m.name || m.email} an admin?`, body: "Admins manage members, API keys and workspace settings, and can remove other admins.", confirmLabel: "Make admin", tone: "primary" }))) return;
    role.mutate({ email: m.email, role: next });
  }
  async function removeMember(m: any) {
    const keys = m.api_keys ? ` Their ${m.api_keys === 1 ? "API key stops" : `${m.api_keys} API keys stop`} working too, including any a CI job or an exporter uses.` : "";
    if (await confirmAction({ title: `Remove ${m.name || m.email} from the workspace?`, body: `They are signed out everywhere and their open links stop working.${keys} What they did stays in the audit log. You can invite them again later.`, confirmLabel: "Remove member" })) remove.mutate(m.email);
  }
  return (
    <>
      <Query q={members}>
        {(rows: any[]) => (
          <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-panel">
            {rows.map((m) => (
              <li key={m.email} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-subtle text-[11.5px] font-semibold text-muted">{initials(m.email)}</span>
                <div className="min-w-[11rem] flex-1"><div className="truncate text-[13px] font-medium">{m.name || m.email}</div><div className="flex min-w-0 gap-1.5 text-[12px] text-muted">{m.name && <span className="truncate">{m.email}</span>}{!m.has_password && <span className="shrink-0 whitespace-nowrap">{m.name ? "· " : ""}no password yet</span>}</div></div>
                <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
                  {m.email === meEmail ? (
                    <><span className="text-[12px] text-faint">you</span><Badge tone={ROLE_TONE[m.role] ?? "neutral"}>{m.role}</Badge></>
                  ) : (
                    <>
                      <Select aria-label={`Role of ${m.email}`} className="w-[7.5rem]" value={m.role} disabled={role.isPending} onChange={(e) => changeRole(m, e.target.value)}>
                        <option value="viewer">viewer</option>
                        <option value="engineer">engineer</option>
                        <option value="reviewer">reviewer</option>
                        <option value="admin">admin</option>
                      </Select>
                      <Button aria-label={`${m.has_password ? "Reset password" : "Set up password"} for ${m.email}`} disabled={link.isPending} onClick={() => link.mutate(m.email)}>
                        {m.has_password ? "Reset password" : "Set up password"}
                      </Button>
                      <Button aria-label={`Sessions of ${m.email}`} onClick={() => setSessionsOf(m)}>Sessions</Button>
                      <Button variant="danger" aria-label={`Remove ${m.email}`} disabled={remove.isPending} onClick={() => removeMember(m)}>Remove</Button>
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Query>
      <Dialog open={!!link.data} onClose={() => link.reset()} title="Send the password link">
        {link.data && <LinkCreated link={link.data} onDone={() => link.reset()} />}
      </Dialog>
      {sessionsOf && <MemberSessions m={sessionsOf} onClose={() => setSessionsOf(null)} />}
    </>
  );
}

/** Invites and password links not yet opened: who they are for, until when, and a way to withdraw them. */
function PendingLinks() {
  const links = useQuery<any[]>({ queryKey: ["member-links"], queryFn: () => api("/members/invites") });
  const qc = useQueryClient();
  const withdraw = useMutation({ meta: { success: "Link withdrawn", errorToast: true }, mutationFn: (id: string) => api(`/members/invites/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["member-links"] }) });
  if (!links.data?.length) return null;
  return (
    <div className="mt-6">
      <h3 className="mb-1 text-[14px] font-semibold">Waiting to be opened</h3>
      <p className="mb-3 text-[12.5px] text-muted">Links you have created that nobody has used yet. A link cannot be shown again; withdraw it and create a new one if it was lost.</p>
      <div className="overflow-hidden rounded-xl border border-line bg-panel">
        <DataTable<any> data={links.data} dense columns={[
          { header: "For", accessorKey: "email", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium">{row.original.email}</div><div className="truncate text-[11.5px] text-faint">{row.original.purpose === "invite" ? `Invite as ${row.original.role}` : "Password link"}, by {row.original.created_by}</div></div> },
          { header: "Expires", accessorKey: "expires_at", meta: { width: "9.5rem", hideBelow: "md" }, cell: (c) => <span className="whitespace-nowrap text-muted">{dt(c.getValue())}</span> },
          { header: "", id: "a", meta: { width: "6.5rem" }, cell: ({ row }) => <div className="flex justify-end"><Button size="sm" variant="danger" disabled={withdraw.isPending} onClick={async () => { if (await confirmAction({ title: `Withdraw the link for ${row.original.email}?`, body: "The link stops working. You can create a new one at any time.", confirmLabel: "Withdraw" })) withdraw.mutate(row.original.id); }}>Withdraw</Button></div> },
        ]} />
      </div>
    </div>
  );
}
