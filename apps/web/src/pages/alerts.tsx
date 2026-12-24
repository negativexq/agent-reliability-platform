import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowClockwiseIcon as Retry, PaperPlaneTiltIcon as Send, PencilSimpleIcon as Pencil, PlusIcon as Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Check, Field, FormSection } from "../components/forms";
import { slugify } from "../components/ScenarioForm";
import { Badge, Button, confirmAction, cx, DataTable, Dialog, ErrorState, FilterChips, Input, Json, KV, LoadMore, PageHeader, Panel, Query, Select, Sheet, Status } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt } from "../lib/format";
import { usePaged } from "../lib/paging";

/*
 * Alert delivery (ADR-0019): channels are destinations (webhook, Slack, e-mail), rules pick
 * which finding events reach which channel, and every send is kept with its attempts.
 * Admins change channels and rules; everyone with access can read them and the history.
 */

const KINDS = { webhook: "Webhook", slack: "Slack", email: "E-mail" } as const;
type Kind = keyof typeof KINDS;
const EVENT_LABEL: Record<string, string> = { "finding.opened": "Finding opened", "finding.acknowledged": "Finding acknowledged", "finding.resolved": "Finding resolved", "incident.opened": "Incident opened", "incident.resolved": "Incident resolved", "deployment.unhealthy": "Deployment unhealthy", "deployment.rolled_back": "Rolled back by itself", "key.ending": "Key ends soon", "alert.digest": "Many at once", "alert.test": "Test" };
const EVENT_ORDER = Object.keys(EVENT_LABEL);
const byLifecycle = (events: string[]) => [...events].sort((a, b) => EVENT_ORDER.indexOf(a) - EVENT_ORDER.indexOf(b));
const STATUS_FILTERS = ["all", "failed", "queued", "sent", "grouped"] as const;
const SLUG_OK = /^[a-z0-9][a-z0-9-]{1,63}$/;
const REF_OK = /^secret:[A-Z0-9_]{1,64}$/;

function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
}

function useInvalidate() {
  const qc = useQueryClient();
  return () => ["alert-channels", "alert-rules", "alert-deliveries"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
}

export function AlertsPage() {
  const me = useMe();
  const isAdmin = (me.data as any)?.role === "admin";
  const channels = useQuery({ queryKey: ["alert-channels"], queryFn: () => api("/alert-channels") });
  const rules = useQuery({ queryKey: ["alert-rules"], queryFn: () => api("/alert-rules") });
  const [channel, setChannel] = useState<any>(null);
  const [rule, setRule] = useState<any>(null);
  const chItems: any[] = (channels.data as any)?.items ?? [];
  return (
    <>
      <PageHeader
        title="Alerts"
        subtitle="Where findings, incidents, unhealthy deployments and keys that end soon are reported: webhooks, Slack and e-mail."
        actions={isAdmin && <Button variant="primary" onClick={() => setChannel({})}><Plus size={13} /> Add channel</Button>}
      />
      {me.data && !isAdmin && <p className="mb-3 text-[12.5px] text-muted">Only admins can change channels and rules. You can see them and the delivery history.</p>}
      <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-2">
        <Panel title="Channels" description="Destinations. Credentials are secret references resolved on the server." pad={false}>
          <ChannelsTable q={channels} isAdmin={isAdmin} onEdit={setChannel} />
        </Panel>
        <Panel
          title="Rules"
          description="Which events go where. One event reaches a channel once, even when several rules match."
          pad={false}
          actions={isAdmin && <Button size="sm" disabled={!chItems.length} title={chItems.length ? undefined : "Add a channel first"} onClick={() => setRule({})}><Plus size={12} /> Add rule</Button>}
        >
          <RulesTable q={rules} isAdmin={isAdmin} onEdit={setRule} />
        </Panel>
      </div>
      <Deliveries isAdmin={isAdmin} />
      {channel && <ChannelDialog value={channel} onClose={() => setChannel(null)} />}
      {rule && <RuleDialog value={rule} channels={chItems} meta={rules.data} onClose={() => setRule(null)} />}
    </>
  );
}

// ------------------------------------------------------------------------------- channels

function ChannelsTable({ q, isAdmin, onEdit }: { q: any; isAdmin: boolean; onEdit: (c: any) => void }) {
  const invalidate = useInvalidate();
  const [result, setResult] = useState<Record<string, any>>({});
  const test = useMutation({
    mutationFn: (id: string) => post(`/alert-channels/${id}/test`),
    onMutate: (id) => setResult((r) => ({ ...r, [id]: { pending: true } })),
    onSuccess: (r, id) => { setResult((x) => ({ ...x, [id]: r })); invalidate(); },
    onError: (e: any, id) => setResult((x) => ({ ...x, [id]: { ok: false, error: e.message } })),
  });
  return (
    <Query q={q}>
      {(d: any) => (
        <DataTable<any> data={d.items} pageSize={false} empty={isAdmin ? "No channels yet. Add a webhook, a Slack channel or an e-mail list." : "No channels yet. An admin can add them."} onRowClick={isAdmin ? onEdit : undefined} columns={[
          { header: "Channel", accessorKey: "slug", cell: ({ row }) => (
            <div className="min-w-0">
              <div className="flex items-center gap-2"><span className="mono truncate font-medium">{row.original.slug}</span><Badge>{KINDS[row.original.kind as Kind]}</Badge>{!row.original.enabled && <Badge tone="warn">off</Badge>}</div>
              <div className="mono mt-0.5 truncate text-[11.5px] text-muted" title={row.original.destination}>{row.original.destination}</div>
            </div>
          ) },
          { header: "", id: "test", meta: { width: isAdmin ? "11rem" : "0", narrow: isAdmin ? "6.5rem" : "0" }, cell: ({ row }) => {
            if (!isAdmin) return null;
            const r = result[row.original.id];
            return (
              <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                {r && !r.pending && <span className={cx("max-sm:hidden inline-flex items-center gap-1 text-[12px]", r.ok ? "text-pass" : "text-fail")} title={r.error ?? undefined}><span className={cx("h-2 w-2 rounded-full", r.ok ? "bg-pass" : "bg-fail")} />{r.ok ? "sent" : "failed"}</span>}
                <Button size="sm" disabled={r?.pending} onClick={(e) => { e.stopPropagation(); test.mutate(row.original.id); }} title="Send a test message now"><Send size={11} /> {r?.pending ? "Sending…" : "Test"}</Button>
                <button type="button" onClick={(e) => { e.stopPropagation(); onEdit(row.original); }} aria-label={`Edit ${row.original.slug}`} title="Edit channel" className="grid h-7 w-7 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fg"><Pencil size={13} /></button>
              </div>
            );
          } },
        ]} />
      )}
    </Query>
  );
}

// A dialog's problems, each under the field it is about: one shows once its field was changed,
// or all once Add was pressed, so a dialog does not open on an error the user has not made.
function found(checks: [string, boolean, string][]): [string, string][] {
  return checks.filter(([, bad]) => bad).map(([k, , msg]) => [k, msg]);
}

function useTouched(): [Set<string>, (patch: object) => void] {
  const [touched, setTouched] = useState<Set<string>>(() => new Set());
  const touch = (patch: object) => setTouched((t) => new Set([...t, ...Object.keys(patch)]));
  return [touched, touch];
}

function ChannelDialog({ value, onClose }: { value: any; onClose: () => void }) {
  const editing = !!value.id;
  const cfg = value.config ?? {};
  const [v, setV] = useState<any>({
    kind: value.kind ?? "webhook", name: value.name ?? "", slug: value.slug ?? "", enabled: value.enabled ?? true,
    url: cfg.url ?? "", signing_secret_ref: cfg.signing_secret_ref ?? "", url_ref: cfg.url_ref ?? "", to: (cfg.to ?? []).join(", "),
  });
  const [slugTouched, setSlugTouched] = useState(editing);
  const [touched, touch] = useTouched();
  const set = (patch: any) => { touch(patch); setV((x: any) => ({ ...x, ...patch })); };
  const invalidate = useInvalidate();
  const config = () =>
    v.kind === "webhook" ? { url: v.url.trim(), ...(v.signing_secret_ref.trim() ? { signing_secret_ref: v.signing_secret_ref.trim() } : {}) }
      : v.kind === "slack" ? { url_ref: v.url_ref.trim() }
        : { to: v.to.split(/[,;\s]+/).filter(Boolean) };
  const save = useMutation({ meta: { success: editing ? "Channel saved" : "Channel added" },
    mutationFn: () => editing
      ? api(`/alert-channels/${value.id}`, { method: "PATCH", json: { name: v.name, enabled: v.enabled, config: config() } })
      : post("/alert-channels", { slug: v.slug, name: v.name, kind: v.kind, enabled: v.enabled, config: config() }),
    onSuccess: () => { invalidate(); onClose(); },
  });
  const remove = useMutation({ meta: { success: "Channel deleted", errorToast: true },
    mutationFn: () => api(`/alert-channels/${value.id}`, { method: "DELETE" }),
    onSuccess: () => { invalidate(); onClose(); },
  });
  async function del() {
    if (await confirmAction({ title: `Delete ${value.slug}?`, body: "Its rules and its delivery history are deleted with it. To stop alerts for a while, turn it off instead.", confirmLabel: "Delete channel" })) remove.mutate();
  }
  const problems = found([
    ["name", !v.name.trim(), "Give the channel a name."],
    ["slug", !SLUG_OK.test(v.slug), "The ID needs 2–64 lowercase letters, digits or dashes."],
    ["url", v.kind === "webhook" && !/^https?:\/\/\S+$/.test(v.url.trim()), "Enter the receiver's URL."],
    ["signing_secret_ref", v.kind === "webhook" && !!v.signing_secret_ref.trim() && !REF_OK.test(v.signing_secret_ref.trim()), "The signing secret must be a reference such as secret:ALERT_HOOK."],
    ["url_ref", v.kind === "slack" && !REF_OK.test(v.url_ref.trim()), "The Slack webhook must be a reference such as secret:SLACK_OPS."],
    ["to", v.kind === "email" && !v.to.trim(), "Add at least one recipient."],
  ]);
  const shown = problems.find(([k]) => touched.has(k) || touched.has("*"))?.[1];
  return (
    <Dialog open onClose={onClose} title={editing ? `Edit ${value.slug}` : "Add alert channel"}>
      <div className="space-y-4">
        {!editing && (
          <div role="radiogroup" aria-label="Channel type" className="grid grid-cols-3 gap-1.5">
            {(Object.keys(KINDS) as Kind[]).map((k) => (
              <button key={k} type="button" role="radio" aria-checked={v.kind === k} onClick={() => set({ kind: k })}
                className={cx("rounded-lg border px-3 py-2 text-[13px] font-medium", v.kind === k ? "border-brand bg-brand-soft/40 text-fg" : "border-line text-muted hover:bg-subtle hover:text-fg")}>{KINDS[k]}</button>
            ))}
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name"><Input value={v.name} placeholder={v.kind === "email" ? "On-call engineers" : "Ops alerts"} onChange={(e) => set({ name: e.target.value, ...(slugTouched ? {} : { slug: slugify(e.target.value) }) })} /></Field>
          <Field label="ID" hint={editing ? "fixed" : "lowercase, unique"}><Input className="mono" value={v.slug} disabled={editing} onChange={(e) => { setSlugTouched(true); set({ slug: e.target.value }); }} /></Field>
        </div>
        {v.kind === "webhook" && (
          <>
            <Field label="Receiver URL" hint="its host must be on AGENTREL_ALLOWED_ALERT_HOSTS"><Input className="mono" value={v.url} placeholder="https://alerts.example.com/agentrel" onChange={(e) => set({ url: e.target.value })} /></Field>
            <Field label="Signing secret" hint="optional · secret:NAME → env AGENTREL_SECRET_NAME"><Input className="mono" value={v.signing_secret_ref} placeholder="secret:ALERT_HOOK" onChange={(e) => set({ signing_secret_ref: e.target.value })} /></Field>
            <p className="text-[12px] text-faint">With a signing secret, each request carries <span className="mono">X-AgentRel-Signature</span>: an HMAC-SHA256 of the timestamp and the body, so the receiver can check it came from here.</p>
          </>
        )}
        {v.kind === "slack" && (
          <>
            <Field label="Incoming webhook" hint="secret:NAME → env AGENTREL_SECRET_NAME"><Input className="mono" value={v.url_ref} placeholder="secret:SLACK_OPS" onChange={(e) => set({ url_ref: e.target.value })} /></Field>
            <p className="text-[12px] text-faint">A Slack webhook URL lets anyone post to the channel, so it is kept on the server as a secret and never stored here.</p>
          </>
        )}
        {v.kind === "email" && (
          <>
            <Field label="Recipients" hint="up to 20, separated by commas"><Input value={v.to} placeholder="oncall@example.com, team-lead@example.com" onChange={(e) => set({ to: e.target.value })} /></Field>
            <p className="text-[12px] text-faint">Sent through the SMTP relay set on the server (<span className="mono">AGENTREL_SMTP_HOST</span>). Use Test to check it.</p>
          </>
        )}
        <Check checked={v.enabled} onChange={(enabled) => set({ enabled })} hint="A channel that is off receives nothing; its rules are kept.">Enabled</Check>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-4">
          {editing && <Button variant="danger" className="mr-auto" disabled={remove.isPending} onClick={del}>Delete</Button>}
          {shown && <p role="alert" className={cx("text-[12.5px] text-fail", !editing && "mr-auto")}>{shown}</p>}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={save.isPending} onClick={() => (problems.length ? touch({ "*": true }) : save.mutate())}>{save.isPending ? "Saving…" : editing ? "Save" : "Add channel"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------- rules

function RulesTable({ q, isAdmin, onEdit }: { q: any; isAdmin: boolean; onEdit: (r: any) => void }) {
  const agents = useQuery({ queryKey: ["agents-lite"], queryFn: () => api("/agents") });
  const names = new Map(((agents.data as any[]) ?? []).map((a) => [a.id, a.slug]));
  return (
    <Query q={q}>
      {(d: any) => (
        <DataTable<any> data={d.items} pageSize={false} empty={isAdmin ? "No rules. Without a rule nothing is sent." : "No rules yet."} onRowClick={isAdmin ? onEdit : undefined} columns={[
          { header: "Rule", accessorKey: "slug", cell: ({ row }) => {
            const r = row.original;
            return (
              <div className="min-w-0">
                <div className="flex items-center gap-2"><span className="truncate font-medium">{r.name}</span>{!r.enabled && <Badge tone="warn">off</Badge>}</div>
                <div className="mt-0.5 text-[11.5px] leading-[1.45] text-muted">
                  {byLifecycle(r.events).map((e: string) => EVENT_LABEL[e] ?? e).join(", ")} · {r.agent_ids.length ? r.agent_ids.map((id: string) => names.get(id) ?? "unknown agent").join(", ") : "all agents"}
                  {r.channel && <span className="md:hidden"> → <span className="mono">{r.channel.slug}</span></span>}
                </div>
              </div>
            );
          } },
          { header: "Severity", accessorKey: "min_severity", meta: { width: "7rem" }, cell: (c) => <span className="whitespace-nowrap text-[12.5px]"><span className="text-faint">≥</span> <Status value={c.getValue()} /></span> },
          { header: "To", id: "ch", meta: { width: "9rem", hideBelow: "md" }, cell: ({ row }) => row.original.channel ? <span className={cx("mono block truncate text-[12.5px]", !row.original.channel.enabled && "text-faint line-through")} title={row.original.channel.enabled ? undefined : "This channel is off"}>{row.original.channel.slug}</span> : "—" },
        ]} />
      )}
    </Query>
  );
}

function RuleDialog({ value, channels, meta, onClose }: { value: any; channels: any[]; meta: any; onClose: () => void }) {
  const editing = !!value.id;
  const events: { id: string; description: string }[] = meta?.events ?? [];
  const severities: string[] = meta?.severities ?? ["low", "medium", "high", "critical"];
  const agents = useQuery({ queryKey: ["agents-lite"], queryFn: () => api("/agents") });
  const [v, setV] = useState<any>({
    name: value.name ?? "", slug: value.slug ?? "", channel_id: value.channel?.id ?? channels[0]?.id ?? "",
    events: value.events ?? ["finding.opened"], min_severity: value.min_severity ?? "high",
    agent_ids: value.agent_ids ?? [], enabled: value.enabled ?? true,
  });
  const [slugTouched, setSlugTouched] = useState(editing);
  const [touched, touch] = useTouched();
  const set = (patch: any) => { touch(patch); setV((x: any) => ({ ...x, ...patch })); };
  const toggle = (k: "events" | "agent_ids", id: string, on: boolean) => set({ [k]: on ? [...v[k], id] : v[k].filter((x: string) => x !== id) });
  const invalidate = useInvalidate();
  const save = useMutation({ meta: { success: editing ? "Rule saved" : "Rule added" },
    mutationFn: () => {
      const body = { name: v.name, channel_id: v.channel_id, events: v.events, min_severity: v.min_severity, agent_ids: v.agent_ids, enabled: v.enabled };
      return editing ? api(`/alert-rules/${value.id}`, { method: "PATCH", json: body }) : post("/alert-rules", { ...body, slug: v.slug });
    },
    onSuccess: () => { invalidate(); onClose(); },
  });
  const remove = useMutation({ meta: { success: "Rule deleted", errorToast: true },
    mutationFn: () => api(`/alert-rules/${value.id}`, { method: "DELETE" }),
    onSuccess: () => { invalidate(); onClose(); },
  });
  async function del() {
    if (await confirmAction({ title: `Delete rule ${value.name}?`, body: "Events it matched stop going to its channel, unless another rule sends them.", confirmLabel: "Delete rule" })) remove.mutate();
  }
  const agentList: any[] = ((agents.data as any[]) ?? []).filter((a) => !a.archived_at || v.agent_ids.includes(a.id));
  const problems = found([
    ["name", !v.name.trim(), "Give the rule a name."],
    ["slug", !SLUG_OK.test(v.slug), "The ID needs 2–64 lowercase letters, digits or dashes."],
    ["channel_id", !v.channel_id, "Choose a channel."],
    ["events", !v.events.length, "Choose at least one event."],
  ]);
  const shown = problems.find(([k]) => touched.has(k) || touched.has("*"))?.[1];
  return (
    <Dialog open onClose={onClose} title={editing ? `Edit ${value.name}` : "Add alert rule"}>
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name"><Input value={v.name} placeholder="Critical findings to on-call" onChange={(e) => set({ name: e.target.value, ...(slugTouched ? {} : { slug: slugify(e.target.value) }) })} /></Field>
          <Field label="ID" hint={editing ? "fixed" : "lowercase, unique"}><Input className="mono" value={v.slug} disabled={editing} onChange={(e) => { setSlugTouched(true); set({ slug: e.target.value }); }} /></Field>
          <Field label="Send to">
            <Select value={v.channel_id} onChange={(e) => set({ channel_id: e.target.value })}>
              {channels.map((c) => <option key={c.id} value={c.id}>{c.slug} ({KINDS[c.kind as Kind]}){c.enabled ? "" : ", off"}</option>)}
            </Select>
          </Field>
          <Field label="Minimum severity" hint="this level and above">
            <Select value={v.min_severity} onChange={(e) => set({ min_severity: e.target.value })}>
              {severities.map((s) => <option key={s} value={s}>{s}</option>)}
            </Select>
          </Field>
        </div>
        <FormSection title="Events">
          <div className="space-y-2">
            {events.slice().sort((a, b) => EVENT_ORDER.indexOf(a.id) - EVENT_ORDER.indexOf(b.id)).map((e) => <Check key={e.id} checked={v.events.includes(e.id)} onChange={(on) => toggle("events", e.id, on)} hint={e.description}>{EVENT_LABEL[e.id] ?? e.id}</Check>)}
          </div>
        </FormSection>
        <FormSection title="Agents" description={v.agent_ids.length ? `Only what concerns the ${v.agent_ids.length} chosen agent(s).` : "None chosen: every agent, including agents added later."}>
          <div className="grid max-h-44 gap-1.5 overflow-y-auto sm:grid-cols-2">
            {agentList.map((a) => <Check key={a.id} checked={v.agent_ids.includes(a.id)} onChange={(on) => toggle("agent_ids", a.id, on)}><span className="mono">{a.slug}</span></Check>)}
            {!agents.isLoading && !agentList.length && <p className="text-[12.5px] text-faint">No agents yet.</p>}
          </div>
        </FormSection>
        <Check checked={v.enabled} onChange={(enabled) => set({ enabled })}>Enabled</Check>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-4">
          {editing && <Button variant="danger" className="mr-auto" disabled={remove.isPending} onClick={del}>Delete</Button>}
          {shown && <p role="alert" className={cx("text-[12.5px] text-fail", !editing && "mr-auto")}>{shown}</p>}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={save.isPending} onClick={() => (problems.length ? touch({ "*": true }) : save.mutate())}>{save.isPending ? "Saving…" : editing ? "Save" : "Add rule"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------- deliveries

function Deliveries({ isAdmin }: { isAdmin: boolean }) {
  const [status, setStatus] = useState<(typeof STATUS_FILTERS)[number]>("all");
  const q = usePaged(["alert-deliveries", status], `/alert-deliveries${status === "all" ? "" : `?status=${status}`}`, {
    pageSize: 25,
    refetchInterval: (items) => (items.some((d: any) => d.status === "queued") ? 4000 : false),
  });
  const [open, setOpen] = useState<any>(null);
  return (
    <Panel title="Deliveries" description="Every message sent or being retried, newest first." className="mt-4" pad={false}
      actions={<FilterChips label="Status" options={STATUS_FILTERS} value={status} onChange={setStatus} render={(s) => s[0]!.toUpperCase() + s.slice(1)} />}>
      <Query q={q}>
        {(d: any) => (
          <>
            <DataTable<any> data={d.items} pageSize={false} onRowClick={setOpen} empty={status === "all" ? "Nothing sent yet. Deliveries appear here when a rule matches a finding event, or after a test." : `No ${status} deliveries.`} columns={[
              { header: "When", accessorKey: "created_at", meta: { width: "7rem", narrow: "4.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted" title={dt(c.getValue())}>{ago(c.getValue())}</span> },
              { header: "Event", id: "ev", cell: ({ row }) => {
                const x = row.original;
                return (
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1"><Badge tone={x.event_type === "finding.opened" ? "info" : "neutral"}>{EVENT_LABEL[x.event_type] ?? x.event_type}</Badge>{x.severity && <Status value={x.severity} />}</div>
                    <div className="mt-0.5 truncate text-[12.5px]" title={x.title}>{x.title || "—"}</div>
                  </div>
                );
              } },
              { header: "Channel", id: "ch", meta: { width: "9rem", hideBelow: "md" }, cell: ({ row }) => <span className="mono block truncate text-[12.5px]">{row.original.channel?.slug ?? "deleted"}</span> },
              { header: "Status", accessorKey: "status", meta: { width: "7.5rem", narrow: "5.5rem" }, cell: ({ row }) => <span className="whitespace-nowrap"><Status value={row.original.status} />{row.original.attempts > 1 && <span className="ml-1.5 text-[11.5px] text-faint tabular-nums">×{row.original.attempts}</span>}</span> },
              { header: "Last error", accessorKey: "last_error", meta: { hideBelow: "xl" }, cell: (c) => c.getValue() ? <span className="block truncate text-[12px] text-fail" title={c.getValue()}>{c.getValue()}</span> : <span className="text-faint">—</span> },
            ]} />
            <LoadMore more={q.more} />
          </>
        )}
      </Query>
      {open && <DeliverySheet d={open} isAdmin={isAdmin} onClose={() => setOpen(null)} />}
    </Panel>
  );
}

function DeliverySheet({ d, isAdmin, onClose }: { d: any; isAdmin: boolean; onClose: () => void }) {
  const invalidate = useInvalidate();
  const retry = useMutation({ meta: { success: "Delivery queued again", errorToast: true },
    mutationFn: () => post(`/alert-deliveries/${d.id}/retry`),
    onSuccess: () => { invalidate(); onClose(); },
  });
  return (
    <Sheet open onClose={onClose} label="Alert delivery" title={d.title || EVENT_LABEL[d.event_type] || d.event_type} subtitle={<span className="mono">{d.id}</span>}>
      <div className="space-y-4">
        <KV items={[
          ["Event", <span className="mono">{d.event_type}</span>],
          ["Channel", d.channel ? <span className="mono">{d.channel.slug}</span> : "deleted"],
          ["Status", <Status value={d.status} />],
          ["Attempts", d.attempts],
          ["Receiver answer", d.response_status ?? "—"],
          ["Created", dt(d.created_at)],
          ["Sent", d.sent_at ? dt(d.sent_at) : d.digest_id ? "together with others, in one message" : "—"],
          ...(d.resource_type === "finding" ? [["Finding", <Link to={`/findings/${d.resource_id}`} className="text-info hover:underline">Open the finding</Link>] as [string, any]] : []),
          ...(d.resource_type === "deployment" ? [["Deployment", <Link to={`/deployments/${d.resource_id}`} className="text-info hover:underline">Open the deployment</Link>] as [string, any]] : []),
        ]} />
        {d.last_error && <div className="rounded-lg border border-fail/25 bg-fail/5 p-3 text-[12.5px] text-fail">{d.last_error}</div>}
        {isAdmin && d.status === "failed" && (
          <div className="flex items-center gap-3">
            <Button variant="primary" disabled={retry.isPending} onClick={() => retry.mutate()}><Retry size={13} /> Send again</Button>
            <span className="text-[12px] text-faint">Sends the same message with the same delivery id.</span>
          </div>
        )}
        <div>
          <div className="mb-1.5 text-[12.5px] font-medium">Payload</div>
          <Json value={d.payload} maxHeight={480} />
        </div>
      </div>
    </Sheet>
  );
}
