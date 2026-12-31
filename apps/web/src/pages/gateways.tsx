import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus } from "@phosphor-icons/react";
import { useState, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import { Field } from "../components/forms";
import { ReceiptUser, RefusalRule } from "../components/ReceiptUser";
import { AskedFirst, ReconcileOutcome, UnknownOutcome } from "../components/UnknownOutcome";
import { Badge, Button, confirmAction, cx, DataTable, Dialog, ErrorState, Input, KV, Mono, PageHeader, Panel, Query, Select, Status } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt } from "../lib/format";

/*
 * Tool gateways (ADR-0021): each signs a receipt for every tool call it decides. These pages show
 * the state of each gateway's receipt chain, its signing keys with their declared custody, the
 * upstreams that sign their own results, and the findings the chain opened. Admins register
 * gateways and rotate or revoke keys.
 */

const HEALTH: Record<string, { tone: "pass" | "warn" | "fail" | "neutral"; label: string; help: string }> = {
  ok: { tone: "pass", label: "healthy", help: "Every receipt up to the last one is present and linked, and checkpoints arrive." },
  not_started: { tone: "warn", label: "not started", help: "Registered, and nothing has arrived from it yet. Until it runs, no rule is applied to the agent's tool calls and no receipt is signed. After a day this opens a finding." },
  gaps: { tone: "warn", label: "receipts missing", help: "Some receipts have not arrived yet. A gap older than its grace period opens a finding." },
  silent: { tone: "warn", label: "silent", help: "The gateway stopped sending checkpoints: it may be down, or its receipts are not reaching the platform." },
  broken: { tone: "fail", label: "chain broken", help: "The chain holds something a correct gateway never sends: two receipts for one sequence number, a broken link, or a checkpoint that disagrees or goes back. Treat the key as compromised until explained." },
};
const CUSTODY: Record<string, string> = { file: "key file on the gateway host", kms: "a key management service", tee: "a trusted execution environment" };
const B64_32 = /^[A-Za-z0-9+/]{43}=$/;
const KEY_ID = /^[A-Za-z0-9._:/-]{1,128}$/;

function useIsAdmin() {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  return (me.data as any)?.role === "admin";
}

function Health({ h }: { h: any }) {
  const s = HEALTH[h?.status] ?? { tone: "neutral" as const, label: h?.status ?? "unknown", help: "" };
  return <span title={s.help}><Badge tone={s.tone}>{s.label}</Badge></span>;
}

/** Whether the agent can go around the gateway, by the last try from the agent's own place (ADR-0045). */
function Boundary({ b }: { b: any }) {
  if (!b) return <span className="text-muted">not tried: run <span className="mono">agentrel-gateway probe</span> where the agent runs</span>;
  const tools = Object.entries(b.tools) as [string, any][];
  const closed = tools.filter(([, w]) => w.network === "closed" || w.token === "refused").map(([t]) => t);
  const open = tools.filter(([t, w]) => !closed.includes(t) && (w.network === "open" || w.token === "not_refused")).map(([t]) => t);
  const unknown = tools.filter(([t]) => !closed.includes(t) && !open.includes(t)).map(([t]) => t);
  const reached = Object.entries(b.addresses ?? {}).filter(([, v]) => v === "open").map(([a]) => a);
  const names = (list: string[]) => <span className="mono [overflow-wrap:anywhere]">{list.join(", ")}</span>;
  return (
    <div className="space-y-0.5">
      {open.length + reached.length > 0 && <div className="text-fail">open: {names([...open, ...reached])}</div>}
      {closed.length > 0 && <div className="text-pass" title={closed.join(", ")}>{closed.length === tools.length ? `closed for all ${tools.length} tools` : `closed for ${closed.length} of ${tools.length} tools`}</div>}
      {unknown.length > 0 && <div className="text-warn">not known: {names(unknown)}</div>}
      <div className="text-faint">tried {ago(b.at)}</div>
    </div>
  );
}

/** The tools for which any good answer counts as done (ADR-0065). A gateway that does not say it is not one without such tools. */
function WorkNotShown({ w, started }: { w: any; started: boolean }) {
  if (!w) return <span className="text-muted">{started ? "it does not say: a gateway from before this check" : "not known yet: the gateway has not started sending"}</span>;
  const names = (list: string[]) => <span className="mono [overflow-wrap:anywhere]">{list.join(", ")}</span>;
  return (
    <div className="space-y-0.5">
      {w.tools.length > 0 && <div className="text-warn">any good answer counts as done, also an empty one: {names(w.tools)}</div>}
      {w.not_labelled.length > 0 && <div className="text-muted">the policy does not say whether these change something: {names(w.not_labelled)}</div>}
      {w.tools.length + w.not_labelled.length === 0 && <span className="text-pass">shown for every tool that changes something</span>}
      {w.first_not_said?.length > 0 && <div className="text-muted">if the work is not done, only the tool&apos;s own word says whether it is half done: {names(w.first_not_said)}</div>}
    </div>
  );
}

/** The tools that change something and that the agent may call as it likes (ADR-0071). It says what is set up, not whether a rule is a good one. */
function NoRule({ w, started }: { w: any; started: boolean }) {
  if (!w) return <span className="text-muted">{started ? "it does not say: a gateway from before this check" : "not known yet: the gateway has not started sending"}</span>;
  const names = (list: string[]) => <span className="mono [overflow-wrap:anywhere]">{list.join(", ")}</span>;
  return (
    <div className="space-y-0.5">
      {w.tools.length > 0 && <div className="text-warn">no rule about what they do or how often, and no approval: {names(w.tools)}</div>}
      {w.said_to_read.length > 0 && <div className="text-warn">the policy says that they change nothing, their server says that they do: {names(w.said_to_read)}</div>}
      {w.not_labelled.length > 0 && <div className="text-muted">no rule either, and the policy does not say whether these change something: {names(w.not_labelled)}</div>}
      {w.tools.length + w.not_labelled.length + w.said_to_read.length === 0 && <span className="text-pass">every tool that changes something has a rule</span>}
    </div>
  );
}

function NobodyAsks({ w, started }: { w: any; started: boolean }) {
  if (!w) return <span className="text-muted">{started ? "it does not say: a gateway from before this check" : "not known yet: the gateway has not started sending"}</span>;
  const name = (n: string) => <span className="mono [overflow-wrap:anywhere]">{n}</span>;
  const none: any[] = w.touches_nothing ?? [];
  const unsaid = none.filter((x) => !x.why).map((x) => x.tool);
  return (
    <div className="space-y-0.5">
      {w.lacking.map((x: any) => (
        <div key={`${x.tool} ${x.arg}`} className="text-warn">{name(x.tool)} takes {name(x.arg)} without {x.rules.length > 1 ? "the rules" : "the rule"} {name(x.rules.join(", "))} that the policy has for it elsewhere</div>
      ))}
      {w.not_known.length > 0 && <div className="text-muted">not known which arguments these take: {name(w.not_known.join(", "))}</div>}
      {w.not_closed?.map((x: any) => (
        <div key={x.tool} className="text-warn">{name(x.tool)} may be called with a name that nobody looks at, for a second record{x.places.some(Boolean) && <>, in {name(x.places.map((p: string) => p || "the call itself").join(", "))}</>}</div>
      ))}
      {w.told_by_less?.map((x: any) => (
        <div key={x.object} className="text-warn">{name(x.object)} is told without {name(x.beside.join(", "))}, which {name(x.tools.join(", "))} cannot be called without: one with the same name elsewhere may pass for it</div>
      ))}
      {unsaid.length > 0 && <div className="text-warn">the policy says that these name no record, and not why: {name(unsaid.join(", "))}</div>}
      {none.filter((x) => x.why).map((x) => (
        <div key={x.tool} className="text-muted [overflow-wrap:anywhere]">{name(x.tool)} names no record, by the policy: {x.why}</div>
      ))}
      {w.lacking.length + w.not_known.length + (w.not_closed?.length ?? 0) + (w.told_by_less?.length ?? 0) + unsaid.length === 0 && <span className="text-pass">no tool is without a rule that others have for the same argument</span>}
    </div>
  );
}

export function GatewaysPage() {
  const q = useQuery({ queryKey: ["gateways"], queryFn: () => api("/gateways") });
  const isAdmin = useIsAdmin();
  const [registering, setRegistering] = useState(false);
  return (
    <>
      <PageHeader
        title="Tool gateways"
        subtitle="Services next to your agents that decide each tool call and sign a receipt for it. The platform checks every receipt and the chain they form."
        actions={isAdmin && <Button variant="primary" onClick={() => setRegistering(true)}><Plus size={13} /> Register gateway</Button>}
      />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable data={rows} pageSize={false} rowHref={(g: any) => `/gateways/${g.id}`}
              empty="No gateways registered. Register one to have its receipts checked and kept."
              columns={[
                { header: "Gateway", accessorKey: "name", cell: ({ row }) => <div className="min-w-0 leading-tight"><div className="mono truncate font-medium">{row.original.name}</div><div className="truncate text-[11.5px] text-muted">agent {row.original.agent?.slug ?? "—"}</div>{row.original.copy_of && <div className="truncate text-[11.5px] text-muted">copy of {row.original.copy_of}</div>}</div> },
                { header: "Chain", accessorKey: "health", meta: { width: "9.5rem" }, cell: ({ row }) => <Health h={row.original.health} /> },
                { header: "Receipts", id: "seq", meta: { width: "8rem", hideBelow: "md" }, cell: ({ row }) => <span className="tabular-nums" title="verified up to / highest received">{row.original.chain.verified_seq} / {row.original.chain.max_seq}</span> },
                { header: "Last checkpoint", id: "cp", meta: { width: "9rem", hideBelow: "md" }, cell: ({ row }) => <span className="text-muted" title={dt(row.original.chain.checkpoint_received_at)}>{row.original.chain.checkpoint_received_at ? ago(row.original.chain.checkpoint_received_at) : "none yet"}</span> },
                { header: "Findings", id: "f", meta: { width: "6rem" }, cell: ({ row }) => row.original.health.live_findings ? <Badge tone="fail">{row.original.health.live_findings} open</Badge> : <span className="text-faint">—</span> },
              ]} />
          )}
        </Query>
      </Panel>
      {registering && <RegisterDialog onClose={() => setRegistering(false)} />}
    </>
  );
}

// says why "Add" stays disabled, once something was typed
function Invalid({ value, ok, children }: { value: string; ok: boolean; children: string }) {
  return value && !ok ? <p className="mt-1.5 text-[12px] text-fail" role="alert">{children}</p> : null;
}
const BAD_KEY_ID = "Letters, digits and . _ : / - only, up to 128 characters.";
const BAD_PUBLIC_KEY = "Not a public key: expected 44 base64 characters ending in =, as agentrel-gateway pubkey prints.";

function KeyFields({ v, set }: { v: { key_id: string; public_key: string; custody: string }; set: (v: any) => void }) {
  return (
    <>
      <Field label="Key id" hint="named in each receipt, e.g. gw-pay/2026-12"><Input value={v.key_id} onChange={(e) => set({ ...v, key_id: e.target.value })} placeholder="gw-pay/2026-12" aria-invalid={!!v.key_id && !KEY_ID.test(v.key_id)} /><Invalid value={v.key_id} ok={KEY_ID.test(v.key_id)}>{BAD_KEY_ID}</Invalid></Field>
      <Field label="Public key" hint="base64 of the 32-byte Ed25519 key: agentrel-gateway pubkey"><Input className="mono" value={v.public_key} onChange={(e) => set({ ...v, public_key: e.target.value.trim() })} placeholder="base64, 44 characters" aria-invalid={!!v.public_key && !B64_32.test(v.public_key)} /><Invalid value={v.public_key} ok={B64_32.test(v.public_key)}>{BAD_PUBLIC_KEY}</Invalid></Field>
      <Field label="Where the private key is kept" hint="your declaration; shown next to every receipt">
        <Select value={v.custody} onChange={(e) => set({ ...v, custody: e.target.value })}>
          {Object.entries(CUSTODY).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </Select>
      </Field>
    </>
  );
}

const keyOk = (v: { key_id: string; public_key: string }) => KEY_ID.test(v.key_id) && B64_32.test(v.public_key);

function RegisterDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const agents = useQuery({ queryKey: ["agents", "gateway-form"], queryFn: () => api("/agents") });
  const agentRows: any[] = Array.isArray(agents.data) ? agents.data : (agents.data as any)?.items ?? [];
  const [name, setName] = useState("");
  const [agent, setAgent] = useState("");
  const [copyOf, setCopyOf] = useState("");
  const gateways = useQuery({ queryKey: ["gateways"], queryFn: () => api("/gateways") });
  const mains: any[] = ((gateways.data as any[]) ?? []).filter((g) => g.agent?.slug === agent && !g.copy_of);
  const [key, setKey] = useState({ key_id: "", public_key: "", custody: "file" });
  const create = useMutation({ meta: { success: "Gateway registered" }, mutationFn: () => post("/gateways", { name, agent, keys: [key], ...(copyOf ? { copy_of: copyOf } : {}) }), onSuccess: () => qc.invalidateQueries({ queryKey: ["gateways"] }) });
  const ok = /^[A-Za-z0-9._-]{1,64}$/.test(name) && agent && keyOk(key);
  return (
    <Dialog open onClose={onClose} title={create.data ? "Copy the gateway key" : "Register a tool gateway"}>
      {create.data ? (
        <div className="space-y-4">
          <p className="text-[13px] text-muted">The gateway sends its receipts with this key (AGENTREL_GATEWAY_KEY). It can send receipts of {create.data.name} and nothing else. It is shown once.</p>
          <div className="rounded-lg border border-warn/40 bg-warn/5 px-3 py-2.5"><Mono copy={create.data.api_key} className="break-all text-fg">{create.data.api_key}</Mono></div>
          <div className="flex justify-end"><Button variant="primary" onClick={onClose}>I've copied it</Button></div>
        </div>
      ) : (
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (ok) create.mutate(); }}>
          <Field label="Name" hint="the gateway_id in its receipts and config"><Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="gw-pay" /></Field>
          <Field label="Agent" hint="whose tool calls go through it">
            <Select value={agent} onChange={(e) => { setAgent(e.target.value); setCopyOf(""); }}>
              <option value="">Choose an agent</option>
              {agentRows.map((a: any) => <option key={a.id} value={a.slug}>{a.name} ({a.slug})</option>)}
            </Select>
          </Field>
          {mains.length > 0 && (
            <Field label="Another process of" hint="for a second copy that shares its sessions; it needs a key of its own">
              <Select value={copyOf} onChange={(e) => setCopyOf(e.target.value)}>
                <option value="">None, it stands alone</option>
                {mains.map((g) => <option key={g.id} value={g.name}>{g.name}</option>)}
              </Select>
            </Field>
          )}
          <KeyFields v={key} set={setKey} />
          <p className="text-[12px] text-muted">Agent versions whose tool calls go through it declare it in their guardrail config: <span className="mono">enforcement.gateway: {copyOf || name || "<name>"}</span>.</p>
          {copyOf && <p className="text-[12px] text-muted">Give both the same <span className="mono">shared_dir</span> in their configuration. Without it each counts a session for itself, and a limit holds once per copy.</p>}
          {create.error && <ErrorState error={create.error} />}
          <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={!ok || create.isPending}>{create.isPending ? "Registering…" : "Register"}</Button></div>
        </form>
      )}
    </Dialog>
  );
}

/** One total of the gateway's policy (ADR-0059): what is used of it, and what it stopped. */
function TotalRow({ t }: { t: any }) {
  const [used, max] = [t.used === null ? null : Number(t.used), Number(t.max)];
  const share = used === null ? 0 : Math.min(100, (used / max) * 100);
  const unread = used === null && !t.each;
  return (
    <li>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-[12.5px]">
        <span className="min-w-0 break-words font-medium">{t.name}</span>
        <span className="tabular-nums text-muted">
          {used !== null && <><span className="text-fg">{used.toLocaleString("en")}</span> of </>}
          {used === null && "at most "}{max.toLocaleString("en")} within the last {t.per}{t.each && <>, for each <span className="mono">{t.each}</span></>}
        </span>
      </div>
      {used !== null && (
        <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-subtle" role="meter" aria-label={`${t.name} used`} aria-valuemin={0} aria-valuemax={max} aria-valuenow={Math.min(used, max)}>
          <div className={cx("h-full rounded-full", share >= 100 ? "bg-fail" : "bg-muted")} style={{ width: `${share}%` }} />
        </div>
      )}
      {unread && <p className="mt-1 text-[12px] text-fail">What was done cannot be read: the gateway refuses every call that counts here.</p>}
      {t.stopped > 0 && <p className="mt-1 text-[12px] text-fail">{t.stopped.toLocaleString("en")} {t.stopped === 1 ? "call" : "calls"} not made because of it</p>}
    </li>
  );
}

const KIND_LABEL: Record<string, string> = { chain_event: "Receipt chain broken", receipt_gap: "Receipts missing", checkpoint_missing: "Gateway is silent", outcome_unknown: "Calls of unknown outcome", tool_changed: "Tool not as pinned", sessions_not_shared: "Sessions not shared", bypass_possible: "Way around the gateway", total_reached: "Total used up", no_longer_done: "Done, and no longer so", half_done: "Half done" };

export function GatewayDetail() {
  const { id = "" } = useParams();
  const qc = useQueryClient();
  const isAdmin = useIsAdmin();
  const q = useQuery({ queryKey: ["gateway", id], queryFn: () => api(`/gateways/${id}`) });
  const findings = useQuery({ queryKey: ["findings", "gateway", id], queryFn: () => api(`/findings?gateway=${id}`) });
  const top = (q.data as any)?.chain?.max_seq ?? 0;
  const receipts = useQuery({ queryKey: ["gateway-receipts", id, top], enabled: q.isSuccess, queryFn: () => api(`/gateways/${id}/receipts?after_seq=${Math.max(0, top - 20)}&limit=20`) });
  const [dialog, setDialog] = useState<null | "key" | "upstream">(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["gateway", id] });
  const revoke = useMutation({ meta: { success: "Key revoked", errorToast: true }, mutationFn: (path: string) => post(path, {}), onSuccess: refresh });
  return (
    <Query q={q} skeleton="page">
      {(g: any) => {
        const c = g.chain;
        const h = HEALTH[g.health.status];
        return (
          <>
            <PageHeader
              crumbs={<Link to="/gateways" className="hover:text-fg">Tool gateways</Link>}
              title={g.name}
              subtitle={<span className="flex flex-wrap items-center gap-3"><Health h={g.health} />{g.agent && <Link className="text-info hover:underline" to={`/agents/${g.agent.id}`}>agent {g.agent.slug}</Link>}{g.copy_of && <span>copy of <span className="mono">{g.copy_of}</span></span>}<span>registered by {g.created_by} {ago(g.created_at)}</span></span>}
            />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(300px,1fr)]">
              <div className="space-y-4">
                <Panel title="Receipt chain">
                  {h && <p className="mb-3 text-[12.5px] text-muted">{h.help}</p>}
                  <KV items={[
                    ["Verified up to", <span className="tabular-nums">receipt {c.verified_seq}{c.max_seq > c.verified_seq ? ` (highest received ${c.max_seq})` : ""}</span>],
                    ["Last checkpoint", c.checkpoint_received_at ? <span>receipt {c.checkpoint_seq}, received {ago(c.checkpoint_received_at)} <span className="text-faint">({dt(c.checkpoint_received_at)})</span></span> : <span className="text-muted">none yet: the gateway has not started sending</span>],
                    ["Last batch", c.last_received_at ? ago(c.last_received_at) : "never"],
                    ...(Object.keys(c.tools_changed ?? {}).length ? [["Refused, not as pinned", <span className="mono text-fail">{Object.entries(c.tools_changed).map(([t, parts]: any) => `${t} (${parts.join(", ")})`).join(", ")}</span>] as [string, ReactNode]] : []),
                    ...(c.stopped ? [["Agent stopped", <span className="text-fail">it refuses every call{c.stopped.under_way ? `; ${c.stopped.under_way} had already left` : ""}{c.stopped.open ? `; ${c.stopped.open} without a known outcome` : ""}</span>] as [string, ReactNode]] : []),
                    ...(g.copy_of || c.sessions_in ? [["Shares sessions", c.sessions_in ? <span>yes, folder <span className="mono" title={c.sessions_in}>{c.sessions_in.slice(0, 8)}</span></span> : <span className="text-warn">it does not say so: set <span className="mono">shared_dir</span></span>] as [string, ReactNode]] : []),
                    ["Way around it", <Boundary b={c.boundary} />],
                    ["Free to act", <NoRule w={c.no_rule} started={!!c.checkpoint_received_at} />],
                    ["Whose record", <NobodyAsks w={c.nobody_asks} started={!!c.checkpoint_received_at} />],
                    ["Done work", <WorkNotShown w={c.work_not_shown} started={!!c.checkpoint_received_at} />],
                    ...(c.gaps.length ? [["Missing", <span className="tabular-nums">{c.gaps.map((x: any) => x.from_seq === x.to_seq ? `${x.from_seq}` : `${x.from_seq}–${x.to_seq}`).join(", ")}</span>] as [string, ReactNode]] : []),
                  ]} />
                  {c.events.length > 0 && (
                    <ul className="mt-3 space-y-1 border-t border-line pt-3 text-[12.5px]">
                      {c.events.map((e: any, i: number) => <li key={i} className="text-fail">{KIND_LABEL.chain_event}: {e.kind.replace(/_/g, " ")} at receipt {e.seq} <span className="text-faint">({ago(e.created_at)})</span></li>)}
                    </ul>
                  )}
                </Panel>
                {c.totals.length > 0 && (
                  <Panel title="Totals" description="What the agent may do in a period, all sessions together">
                    <ul className="space-y-3">{c.totals.map((t: any) => <TotalRow key={t.name} t={t} />)}</ul>
                  </Panel>
                )}
                <Panel pad={false} title="Findings" description="What the chain showed: they join the agent's incidents and alerts like a monitor's findings.">
                  <Query q={findings}>
                    {(d: any) => (
                      <DataTable data={d.items} dense pageSize={false} rowHref={(f: any) => `/findings/${f.id}`} empty="No findings: the chain has shown nothing that needs a person."
                        columns={[
                          { header: "Severity", accessorKey: "severity", meta: { width: "6.5rem" }, cell: (x) => <Status value={x.getValue()} /> },
                          { header: "Finding", accessorKey: "title", cell: ({ row }) => <div className="min-w-0 leading-tight"><div className="truncate font-medium">{row.original.title}</div><div className="truncate text-[11.5px] text-muted">{KIND_LABEL[row.original.kind] ?? row.original.kind}{row.original.evidence?.cleared_at ? ` · cleared ${ago(row.original.evidence.cleared_at)}` : ""}</div></div> },
                          { header: "Status", accessorKey: "status", meta: { width: "7.5rem" }, cell: (x) => <Badge tone={x.getValue() === "open" ? "fail" : x.getValue() === "acknowledged" ? "warn" : "neutral"}>{x.getValue()}</Badge> },
                          { header: "Last seen", accessorKey: "last_seen_at", meta: { width: "7rem", hideBelow: "md" }, cell: (x) => <span className="text-muted">{ago(x.getValue())}</span> },
                        ]} />
                    )}
                  </Query>
                </Panel>
                <Panel pad={false} title="Latest receipts" description="Each is kept as received, so anyone can verify it again with the gateway's public key.">
                  <Query q={receipts}>
                    {(d: any) => (
                      <DataTable data={[...d.items].reverse()} dense pageSize={false} empty="No receipts yet."
                        columns={[
                          { header: "Seq", accessorKey: "seq", meta: { width: "4rem" }, cell: (x) => <span className="mono tabular-nums">{x.getValue()}</span> },
                          { header: "Receipt", id: "r", cell: ({ row }) => { const r = row.original; const label = r.kind === "start" ? (r.payload?.recovered ? `gateway started · ${r.payload.recovered} call(s) recovered` : "gateway started") : r.kind === "close" ? (r.payload?.reason === "crashed" ? "close · after crash" : `close · ${r.payload?.calls ?? 0} call(s)`) : r.kind === "reconcile" ? `reconcile · ${r.tool}` : r.tool; return <div className="min-w-0 leading-tight"><div className="mono truncate" title={label ?? undefined}>{label}</div><div className="mono truncate text-[11.5px] text-faint">{r.trace_id ? <Link className="hover:underline" to={`/traces/${r.trace_id}`}>trace {r.trace_id.slice(0, 12)}</Link> : r.kind === "start" ? <span title="sessions counted again from here">sessions counted again from here</span> : "no trace"}</div>{r.kind === "call" && <div className="text-[11.5px]"><ReceiptUser sub={r.payload?.sub} reason={r.payload?.reason} /></div>}</div>; } },
                          { header: "Decision", accessorKey: "decision", meta: { width: "8rem" }, cell: ({ row }) => row.original.kind === "close" || row.original.kind === "start" ? <span className="text-faint">—</span> : row.original.kind === "reconcile" ? <ReconcileOutcome outcome={row.original.payload?.outcome} halfDone={row.original.payload?.half_done} /> : <div className="leading-tight"><span className="mono">{row.original.decision}{row.original.mode === "log_only" && <span className="text-muted"> (log only)</span>}</span><div className="text-[11.5px]"><RefusalRule decision={row.original.decision} reason={row.original.payload?.reason} /></div>{row.original.payload?.upstream?.asked && <div className="text-[11.5px]"><AskedFirst /></div>}{row.original.payload?.answers && <div className="text-[11.5px] text-muted" title={`This call brought the answer to the question of receipt ${row.original.payload.answers}. The two are one call to the agent.`}>answers a question</div>}{row.original.payload?.upstream?.unknown && <div className="text-[11.5px]"><UnknownOutcome reconciled={row.original.reconciled?.outcome} halfDone={row.original.reconciled?.half_done} accepted={row.original.payload.upstream.status != null} /></div>}{row.original.no_longer != null && <div className="text-[11.5px] text-warn" title={`The work had been done. When the gateway read the system of record again later, it was not there any more (receipt ${row.original.no_longer}).`}>no longer so</div>}</div> },
                          { header: "Signed", accessorKey: "at", meta: { width: "7rem", hideBelow: "md" }, cell: (x) => <span className="text-muted" title={dt(x.getValue())}>{ago(x.getValue())}</span> },
                        ]} />
                    )}
                  </Query>
                </Panel>
              </div>
              <div className="space-y-4">
                <Panel pad={false} title="Signing keys" description="A key keeps verifying what it signed after rotation; a revoked key's new receipts are refused." actions={isAdmin && <Button size="sm" onClick={() => setDialog("key")}><Plus size={12} /> Add key</Button>}>
                  <ul className="divide-y divide-line">
                    {g.keys.map((k: any) => (
                      <li key={k.id} className="flex items-start gap-3 px-3 py-2.5">
                        <div className="min-w-0 flex-1 leading-tight">
                          <div className="mono truncate font-medium">{k.key_id}</div>
                          <div className="text-[11.5px] text-muted">kept in {CUSTODY[k.custody] ?? k.custody} · valid from {dt(k.valid_from)}{k.valid_until && <span className={k.ends_soon ? "text-warn" : undefined}> until {dt(k.valid_until)}</span>}</div>
                          {k.revoked_at && <div className="text-[11.5px] text-fail">revoked {dt(k.revoked_at)}{k.revoked_by ? ` by ${k.revoked_by}` : ""}</div>}
                        </div>
                        {k.revoked_at ? <Badge tone="fail">revoked</Badge> : isAdmin ? (
                          <Button size="sm" variant="danger" disabled={revoke.isPending} onClick={async () => { if (await confirmAction({ title: `Revoke key ${k.key_id}?`, body: "Receipts it signs from now on are refused. Those it signed before stay valid, and for an hour receipts signed before the revocation still arrive from the spool. Register and switch to a new key first, or the gateway's receipts are refused.", confirmLabel: "Revoke key" })) revoke.mutate(`/gateways/${g.id}/keys/${k.id}/revoke`); }}>Revoke</Button>
                        ) : <Badge tone="pass">active</Badge>}
                      </li>
                    ))}
                  </ul>
                </Panel>
                <Panel pad={false} title="Upstreams that sign" description="A call an upstream signed itself counts as verified: it reached the system of record." actions={isAdmin && <Button size="sm" onClick={() => setDialog("upstream")}><Plus size={12} /> Add key</Button>}>
                  {g.upstream_keys.length === 0 ? <p className="px-3 py-3 text-[12.5px] text-muted">None registered. Receipts still show what the gateway saw; only the upstream's own signature shows the call took effect.</p> : (
                    <ul className="divide-y divide-line">
                      {g.upstream_keys.map((k: any) => (
                        <li key={k.id} className="flex items-start gap-3 px-3 py-2.5">
                          <div className="min-w-0 flex-1 leading-tight">
                            <div className="mono truncate font-medium">{k.key_id}</div>
                            <div className="text-[11.5px] text-muted">{k.tools.length ? `for ${k.tools.join(", ")}` : "for any tool"}</div>
                          </div>
                          {k.revoked_at ? <Badge tone="fail">revoked</Badge> : isAdmin ? (
                            <Button size="sm" variant="danger" disabled={revoke.isPending} onClick={async () => { if (await confirmAction({ title: `Revoke upstream key ${k.key_id}?`, body: "Attestations by this key no longer verify on receipts that arrive from now on.", confirmLabel: "Revoke key" })) revoke.mutate(`/gateways/${g.id}/upstream-keys/${k.id}/revoke`); }}>Revoke</Button>
                          ) : <Badge tone="pass">active</Badge>}
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
              </div>
            </div>
            {dialog === "key" && <AddKeyDialog gatewayId={g.id} onClose={() => setDialog(null)} onDone={refresh} />}
            {dialog === "upstream" && <AddUpstreamDialog gatewayId={g.id} onClose={() => setDialog(null)} onDone={refresh} />}
          </>
        );
      }}
    </Query>
  );
}

function AddKeyDialog({ gatewayId, onClose, onDone }: { gatewayId: string; onClose: () => void; onDone: () => void }) {
  const [key, setKey] = useState({ key_id: "", public_key: "", custody: "file" });
  const add = useMutation({ meta: { success: "Key added" }, mutationFn: () => post(`/gateways/${gatewayId}/keys`, key), onSuccess: () => { onDone(); onClose(); } });
  return (
    <Dialog open onClose={onClose} title="Add a signing key">
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (keyOk(key)) add.mutate(); }}>
        <p className="text-[12.5px] text-muted">To rotate: add the new key here, switch the gateway to it, then revoke the old one.</p>
        <KeyFields v={key} set={setKey} />
        {add.error && <ErrorState error={add.error} />}
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={!keyOk(key) || add.isPending}>{add.isPending ? "Adding…" : "Add key"}</Button></div>
      </form>
    </Dialog>
  );
}

function AddUpstreamDialog({ gatewayId, onClose, onDone }: { gatewayId: string; onClose: () => void; onDone: () => void }) {
  const [v, setV] = useState({ key_id: "", public_key: "", tools: "" });
  const tools = v.tools.split(",").map((t) => t.trim()).filter(Boolean);
  const ok = keyOk(v);
  const add = useMutation({ meta: { success: "Upstream key added" }, mutationFn: () => post(`/gateways/${gatewayId}/upstream-keys`, { key_id: v.key_id, public_key: v.public_key, tools }), onSuccess: () => { onDone(); onClose(); } });
  return (
    <Dialog open onClose={onClose} title="Add an upstream key">
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (ok) add.mutate(); }}>
        <Field label="Key id" hint="as the upstream names it in X-Agentrel-Attestation"><Input autoFocus value={v.key_id} onChange={(e) => setV({ ...v, key_id: e.target.value })} placeholder="payments/1" aria-invalid={!!v.key_id && !KEY_ID.test(v.key_id)} /><Invalid value={v.key_id} ok={KEY_ID.test(v.key_id)}>{BAD_KEY_ID}</Invalid></Field>
        <Field label="Public key" hint="base64 of the 32-byte Ed25519 key"><Input className="mono" value={v.public_key} onChange={(e) => setV({ ...v, public_key: e.target.value.trim() })} placeholder="base64, 44 characters" aria-invalid={!!v.public_key && !B64_32.test(v.public_key)} /><Invalid value={v.public_key} ok={B64_32.test(v.public_key)}>{BAD_PUBLIC_KEY.replace(", as agentrel-gateway pubkey prints", "")}</Invalid></Field>
        <Field label="Tools" hint="comma separated; empty means any tool of this gateway"><Input value={v.tools} onChange={(e) => setV({ ...v, tools: e.target.value })} placeholder="execute_refund" /></Field>
        {add.error && <ErrorState error={add.error} />}
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={!ok || add.isPending}>{add.isPending ? "Adding…" : "Add key"}</Button></div>
      </form>
    </Dialog>
  );
}
