import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge, Button, DataTable, ErrorState, Input, Json, Label, Mono, PageHeader, Panel, Query, Select } from "../components/ui";
import { api, config, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";

export function AuditPage() {
  const [type, setType] = useState("");
  const q = useQuery({ queryKey: ["audit", type], queryFn: () => api(`/audit-events?limit=200${type ? `&resource_type=${type}` : ""}`) });
  const [sel, setSel] = useState<any>(null);
  return (
    <>
      <PageHeader title="Audit logs" subtitle="Append-only at the application and database-trigger level (not tamper-proof storage)."
        actions={<Select value={type} onChange={(e) => setType(e.target.value)} className="w-44"><option value="">All resources</option>{["agent", "agent_version", "dataset", "scenario", "test_suite", "evaluation_run", "policy", "release"].map((t) => <option key={t}>{t}</option>)}</Select>} />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Panel pad={false}>
          <Query q={q}>
            {(d: any) => (
              <DataTable data={d.items} dense empty="No audit events" selected={(e: any) => e.id === sel?.id} onRowClick={setSel} columns={[
                { header: "Time", accessorKey: "created_at", cell: (c) => <span className="text-muted">{dt(c.getValue())}</span> },
                { header: "Actor", accessorKey: "actor" },
                { header: "Action", accessorKey: "action", cell: (c) => <span className="mono">{c.getValue()}</span> },
                { header: "Resource", id: "r", cell: ({ row }) => <span><span className="text-muted">{row.original.resource_type}</span> <Mono>{short(row.original.resource_id)}</Mono>{row.original.resource_version && <span className="mono text-faint"> v{row.original.resource_version}</span>}</span> },
              ]} />
            )}
          </Query>
        </Panel>
        {sel && <Panel title={<span className="mono">{sel.action}</span>}><div className="mb-2 text-xs text-muted">correlation <Mono copy={sel.correlation_id}>{sel.correlation_id ?? "—"}</Mono></div><Json value={sel.data} /></Panel>}
      </div>
    </>
  );
}

export function EvaluatorsPage() {
  const q = useQuery({ queryKey: ["evaluators"], queryFn: () => api("/evaluators") });
  const [sel, setSel] = useState<any>(null);
  return (
    <>
      <PageHeader title="Evaluators" subtitle="Allowlisted evaluator registry. Users configure parameters; they cannot submit code." />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Panel pad={false}>
          <Query q={q}>
            {(rows: any[]) => (
              <DataTable data={rows} dense selected={(e: any) => e.name === sel?.name} onRowClick={setSel} columns={[
                { header: "Evaluator", accessorKey: "name", cell: (c) => <span className="mono">{c.getValue()}</span> },
                { header: "Version", accessorKey: "version", cell: (c) => <span className="mono">{c.getValue()}</span> },
                { header: "Kind", accessorKey: "kind", cell: (c) => <Badge tone={c.getValue() === "semantic" ? "warn" : "neutral"}>{c.getValue()}</Badge> },
                { header: "Requires", accessorKey: "needs", cell: (c) => <span className="mono text-muted">{(c.getValue() as string[]).join(", ") || "output"}</span> },
                { header: "Description", accessorKey: "doc", cell: (c) => <span className="text-muted">{c.getValue()}</span> },
              ]} />
            )}
          </Query>
        </Panel>
        {sel && <Panel title={<span className="mono">{sel.name} parameters</span>}>{sel.kind === "semantic" && <p className="mb-2 text-xs text-warn">Semantic evaluators call the configured LLM judge. Without a provider and judge they are INCONCLUSIVE, never PASS.</p>}<Json value={sel.params_schema} maxHeight={520} /></Panel>}
      </div>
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
  const create = useMutation({ mutationFn: () => post("/api-keys", { name, email: email || null }), onSuccess: () => { setName(""); qc.invalidateQueries({ queryKey: ["api-keys"] }); } });
  const revoke = useMutation({ mutationFn: (id: string) => api(`/api-keys/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }) });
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
            { header: "", id: "a", cell: ({ row }) => !row.original.revoked_at && row.original.id !== me.data?.api_key_id && <Button size="sm" variant="danger" onClick={() => confirm(`Revoke key "${row.original.name}"? Clients using it will get 401.`) && revoke.mutate(row.original.id)}>Revoke</Button> },
          ]} />
        )}
      </Query>
      <p className="mt-2 text-xs text-faint">Keys are stored hashed and shown once. A key never has more privileges than its member's role.</p>
    </Panel>
  );
}
