import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Badge, Button, DataTable, ErrorState, Input, Json, Label, Mono, PageHeader, Panel, Query, Select, Sheet, confirmAction } from "../components/ui";
import { api, config, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[12px] text-faint">{label}</dt>
      <dd className="mt-0.5 truncate text-[13px] text-fg">{children}</dd>
    </div>
  );
}

export function AuditPage() {
  const [type, setType] = useState("");
  const q = useQuery({ queryKey: ["audit", type], queryFn: () => api(`/audit-events?limit=200${type ? `&resource_type=${type}` : ""}`) });
  const [sel, setSel] = useState<any>(null);
  return (
    <>
      <PageHeader title="Audit logs" subtitle="Append-only at the application and database-trigger level (not tamper-proof storage)."
        actions={<Select value={type} onChange={(e) => setType(e.target.value)} className="w-44" aria-label="Resource type"><option value="">All resources</option>{["agent", "agent_version", "dataset", "scenario", "test_suite", "evaluation_run", "policy", "release", "deployment", "environment"].map((t) => <option key={t}>{t}</option>)}</Select>} />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable data={d.items} dense empty="No audit events" selected={(e: any) => e.id === sel?.id} onRowClick={setSel} columns={[
              { header: "Time", accessorKey: "created_at", cell: (c) => <span className="whitespace-nowrap text-muted">{dt(c.getValue())}</span> },
              { header: "Actor", accessorKey: "actor", cell: (c) => <span className="whitespace-nowrap">{c.getValue()}</span> },
              { header: "Action", accessorKey: "action", cell: (c) => <span className="mono font-medium whitespace-nowrap">{c.getValue()}</span> },
              { header: "Resource", id: "r", cell: ({ row }) => <span className="inline-flex items-center gap-1.5 whitespace-nowrap"><Badge>{row.original.resource_type}</Badge><Mono>{short(row.original.resource_id)}</Mono>{row.original.resource_version && <span className="mono text-faint">v{row.original.resource_version}</span>}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      <Sheet open={!!sel} onClose={() => setSel(null)} label="Audit event" title={<span className="mono">{sel?.action}</span>} subtitle={sel && <>{dt(sel.created_at)} · by {sel.actor}</>}>
        {sel && (
          <div className="space-y-5">
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-lg border border-line bg-subtle/40 p-4">
              <Field label="Actor">{sel.actor}</Field>
              <Field label="Time">{dt(sel.created_at)}</Field>
              <Field label="Resource">{sel.resource_type}{sel.resource_version && <span className="mono text-faint"> v{sel.resource_version}</span>}</Field>
              <Field label="Resource id"><Mono copy={sel.resource_id}>{short(sel.resource_id)}</Mono></Field>
              <Field label="Correlation id">{sel.correlation_id ? <Mono copy={sel.correlation_id}>{short(sel.correlation_id)}</Mono> : <span className="text-faint">—</span>}</Field>
              <Field label="Event id"><Mono copy={sel.id}>{short(sel.id)}</Mono></Field>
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

export function EvaluatorsPage() {
  const q = useQuery({ queryKey: ["evaluators"], queryFn: () => api("/evaluators") });
  const [sel, setSel] = useState<any>(null);
  return (
    <>
      <PageHeader title="Evaluators" subtitle="Allowlisted evaluator registry. Users configure parameters; they cannot submit code." />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable data={rows} selected={(e: any) => e.name === sel?.name} onRowClick={setSel} columns={[
              { header: "Evaluator", accessorKey: "name", cell: ({ row }) => (
                <div className="max-w-[640px] py-0.5">
                  <div className="mono text-[12.5px] font-medium text-fg">{row.original.name}</div>
                  <div className="mt-0.5 line-clamp-2 text-[12.5px] text-muted">{row.original.doc}</div>
                </div>
              ) },
              { header: "Kind", accessorKey: "kind", cell: (c) => <Badge tone={c.getValue() === "semantic" ? "warn" : "neutral"}>{c.getValue()}</Badge> },
              { header: "Requires", accessorKey: "needs", cell: (c) => <div className="flex flex-wrap gap-1">{((c.getValue() as string[]).length ? (c.getValue() as string[]) : ["output"]).map((n) => <span key={n} className="mono rounded bg-subtle px-1.5 py-0.5 text-[11px] text-muted">{n}</span>)}</div> },
              { header: "Version", accessorKey: "version", cell: (c) => <span className="mono text-muted">{c.getValue()}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      <Sheet open={!!sel} onClose={() => setSel(null)} label="Evaluator" title={<span className="mono">{sel?.name}</span>} subtitle={sel && <>version {sel.version} · {sel.kind}</>}>
        {sel && (
          <div className="space-y-5">
            {sel.doc && <p className="text-[13.5px] leading-relaxed text-fg">{sel.doc}</p>}
            {sel.kind === "semantic" && <p className="rounded-lg border border-warn/30 bg-warn/8 p-3 text-[12.5px] text-warn">Semantic evaluators call the configured LLM judge. Without a provider and judge they are INCONCLUSIVE, never PASS.</p>}
            <dl className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-lg border border-line bg-subtle/40 p-4">
              <Field label="Kind">{sel.kind}</Field>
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

export function SettingsPage() {
  const [url, setUrl] = useState(config.url);
  const [key, setKey] = useState(config.key);
  const [saved, setSaved] = useState(false);
  return (
    <>
      <PageHeader title="Settings" subtitle="Connection settings are stored in this browser only." />
      <Panel title="API connection" className="max-w-xl">
        <div className="space-y-3">
          <div><Label>API URL</Label><Input value={url} onChange={(e) => setUrl(e.target.value)} /></div>
          <div><Label hint="workspace-scoped bearer key">API key</Label><Input type="password" value={key} onChange={(e) => setKey(e.target.value)} /></div>
          <div className="flex items-center gap-2">
            <Button variant="primary" onClick={() => { config.save(url, key); setSaved(true); setTimeout(() => location.reload(), 300); }}>Save</Button>
            {saved && <span className="text-pass">Saved</span>}
          </div>
          <p className="text-xs text-faint">Development mode uses API keys in the browser. Session-based sign-in and SSO are planned for Phase 7.</p>
        </div>
      </Panel>
      <ApiKeysPanel />
    </>
  );
}

function ApiKeysPanel() {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me") });
  const keys = useQuery({ queryKey: ["api-keys"], queryFn: () => api("/api-keys") });
  const members = useQuery({ queryKey: ["members"], queryFn: () => api("/members"), enabled: me.data?.role === "admin" });
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const create = useMutation({ meta: { success: "API key created" },  mutationFn: () => post("/api-keys", { name, email: email || null }), onSuccess: () => { setName(""); qc.invalidateQueries({ queryKey: ["api-keys"] }); } });
  const revoke = useMutation({ meta: { success: "API key revoked", errorToast: true },  mutationFn: (id: string) => api(`/api-keys/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }) });
  const isAdmin = me.data?.role === "admin";
  return (
    <Panel title="API keys" className="mt-4" actions={me.data && <span className="text-xs text-muted">{me.data.email} · <Badge>{me.data.role}</Badge></span>}>
      <div className="mb-3 flex flex-wrap items-end gap-2">
        <div className="w-56"><Label>Key name</Label><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="ci-pipeline" /></div>
        {isAdmin && <div className="w-64"><Label hint="admins only">For member</Label><Select value={email} onChange={(e) => setEmail(e.target.value)}><option value="">myself</option>{(members.data ?? []).map((m: any) => <option key={m.email} value={m.email}>{m.email} ({m.role})</option>)}</Select></div>}
        <Button variant="primary" disabled={!name || create.isPending} onClick={() => create.mutate()}>Create key</Button>
      </div>
      {create.error && <div className="mb-3"><ErrorState error={create.error} /></div>}
      {create.data && (
        <div className="mb-3 rounded-md border border-warn/40 bg-warn/5 p-2.5">
          <div className="mb-1 text-xs font-medium text-warn">{create.data.warning}</div>
          <Mono copy={create.data.key} className="text-fg">{create.data.key}</Mono>
        </div>
      )}
      {revoke.error && <div className="mb-3"><ErrorState error={revoke.error} /></div>}
      <Query q={keys}>
        {(rows: any[]) => (
          <DataTable data={rows} dense empty="No keys" columns={[
            { header: "Name", accessorKey: "name" },
            { header: "Prefix", accessorKey: "prefix", cell: (c) => <span className="mono">{c.getValue()}…</span> },
            { header: "Member", accessorKey: "user", cell: (c) => <span className="text-muted">{c.getValue()}</span> },
            { header: "Created", accessorKey: "created_at", cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
            { header: "Last used", accessorKey: "last_used_at", cell: (c) => <span className="text-muted">{c.getValue() ? ago(c.getValue()) : "never"}</span> },
            { header: "Status", id: "s", cell: ({ row }) => row.original.revoked_at ? <Badge tone="fail">revoked {ago(row.original.revoked_at)}</Badge> : row.original.id === me.data?.api_key_id ? <Badge tone="info">this browser</Badge> : <Badge tone="pass">active</Badge> },
            { header: "", id: "a", cell: ({ row }) => !row.original.revoked_at && row.original.id !== me.data?.api_key_id && <Button size="sm" variant="danger" onClick={async () => { if (await confirmAction({ title: `Revoke "${row.original.name}"?`, body: "Clients using this key get 401 from now on. A revoked key cannot be restored; create a new one instead.", confirmLabel: "Revoke key" })) revoke.mutate(row.original.id); }}>Revoke</Button> },
          ]} />
        )}
      </Query>
      <p className="mt-2 text-xs text-faint">Keys are stored hashed and shown once. A key never has more privileges than its member's role.</p>
    </Panel>
  );
}
