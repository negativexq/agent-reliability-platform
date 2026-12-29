import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon } from "@phosphor-icons/react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Check, Field } from "../components/forms";
import { Badge, Button, DataTable, Dialog, ErrorState, FilterChips, Input, KV, LoadMore, PageHeader, Panel, Query, Select, Status, Textarea } from "../components/ui";
import { api, post } from "../lib/api";
import { ago, dt } from "../lib/format";
import { usePaged } from "../lib/paging";

/*
 * Incidents (§32, ADR-0020): the findings of one agent grouped for follow-up, with an owner, a
 * status and a timeline. The monitors open them for high and critical findings; people
 * acknowledge, mitigate and resolve them, and move findings between them.
 */

const FILTERS = ["live", "open", "acknowledged", "mitigated", "resolved", "all"] as const;
type Filter = (typeof FILTERS)[number];
const LABEL: Record<string, string> = { live: "Needs action", open: "Open", acknowledged: "Acknowledged", mitigated: "Mitigated", resolved: "Resolved", all: "All" };
const TONE: Record<string, "fail" | "warn" | "info" | "neutral"> = { open: "fail", acknowledged: "warn", mitigated: "info", resolved: "neutral" };
const SEVERITIES = ["critical", "high", "medium", "low"] as const;

export function StatusBadge({ status }: { status: string }) {
  return <Badge tone={TONE[status] ?? "neutral"}>{LABEL[status] ?? status}</Badge>;
}

export function IncidentsPage() {
  const [params, setParams] = useSearchParams();
  const status = ((FILTERS as readonly string[]).includes(params.get("status") ?? "") ? params.get("status") : "live") as Filter;
  const q = usePaged(["incidents", status], `/incidents${status === "all" ? "" : `?status=${status}`}`, { pageSize: 50 });
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHeader
        title="Incidents"
        subtitle="Findings of one agent grouped for follow-up, with an owner and a timeline. High and critical findings open one; later findings of the same agent join it."
        actions={
          <>
            <FilterChips label="Status" options={FILTERS} value={status} onChange={(s) => setParams(s === "live" ? {} : { status: s }, { replace: true })} render={(s) => LABEL[s]} />
            <Button onClick={() => setCreating(true)}><PlusIcon size={14} /> Open incident</Button>
          </>
        }
      />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable data={d.items} pageSize={false} rowHref={(i: any) => `/incidents/${i.id}`}
              empty={status === "live" ? "No incident needs action. One opens when a monitor finds a high or critical problem." : `No ${LABEL[status]!.toLowerCase()} incidents.`}
              columns={[
                { header: "Severity", accessorKey: "severity", meta: { width: "6.5rem", narrow: "4.25rem" }, cell: (c) => <><Status value={c.getValue()} className="max-md:hidden" /><Status value={c.getValue()} compact className="md:hidden" /></> },
                {
                  header: "Incident", accessorKey: "title",
                  cell: ({ row }) => (
                    <div className="min-w-0 leading-tight">
                      <div className="flex min-w-0 items-baseline gap-2"><span className="mono shrink-0 text-[12px] text-muted">{row.original.ref}</span><span className="font-medium max-md:line-clamp-2 md:truncate" title={row.original.title}>{row.original.title}</span></div>
                      <div className="truncate text-[11.5px] text-muted">{row.original.agent?.name ?? "—"} · {findingsText(row.original)}</div>
                    </div>
                  ),
                },
                { header: "Owner", accessorKey: "owner", meta: { width: "12rem", hideBelow: "xl" }, cell: (c) => c.getValue() ? <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> : <span className="text-faint">nobody yet</span> },
                { header: "Status", accessorKey: "status", meta: { width: "8.5rem" }, cell: (c) => <StatusBadge status={c.getValue()} /> },
                { header: "Opened", accessorKey: "opened_at", meta: { width: "7rem", hideBelow: "md" }, cell: (c) => <span className="whitespace-nowrap text-muted" title={dt(c.getValue())}>{ago(c.getValue())}</span> },
              ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
      {creating && <NewIncident onClose={() => setCreating(false)} />}
    </>
  );
}

const findingsText = (i: any) =>
  i.findings_count === 0 ? "no findings" : `${i.findings_count} ${i.findings_count === 1 ? "finding" : "findings"}${i.live_findings && i.status !== "resolved" ? `, ${i.live_findings} live` : ""}`;

function NewIncident({ onClose }: { onClose: () => void }) {
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const list: any[] = ((agents.data as any)?.items ?? agents.data ?? []) as any[];
  const [agent, setAgent] = useState("");
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState("high");
  const nav = useNavigate();
  const qc = useQueryClient();
  const m = useMutation({
    mutationFn: () => post("/incidents", { agent, title: title.trim(), severity }),
    meta: { success: "Incident opened" },
    onSuccess: (i: any) => { qc.invalidateQueries({ queryKey: ["incidents"] }); nav(`/incidents/${i.id}`); },
  });
  return (
    <Dialog open onClose={onClose} title="Open incident">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (agent && title.trim() && !m.isPending) m.mutate(); }}>
        <p className="text-[13px] text-muted">For a problem the monitors did not catch. To start from findings, open a finding and choose Open incident there.</p>
        <Field label="Agent">
          <Select value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Agent">
            <option value="">Choose an agent…</option>
            {list.filter((a) => !a.archived_at).map((a) => <option key={a.id} value={a.slug}>{a.name}</option>)}
          </Select>
        </Field>
        <Field label="Title"><Input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Refunds fail for card payments" maxLength={300} /></Field>
        <Field label="Severity">
          <Select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}</Select>
        </Field>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button type="button" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={m.isPending || !agent || !title.trim()}>{m.isPending ? "Opening…" : "Open incident"}</Button>
        </div>
      </form>
    </Dialog>
  );
}

type Action = "acknowledge" | "mitigate" | "resolve" | "edit" | "add";

export function IncidentDetail() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: ["incident", id], queryFn: () => api(`/incidents/${id}`) });
  const [action, setAction] = useState<Action | null>(null);
  const done = useDone();
  const remove = useMutation({
    mutationFn: (findingId: string) => api(`/incidents/${id}/findings/${findingId}`, { method: "DELETE" }),
    meta: { success: "Finding removed from the incident" },
    onSuccess: done,
  });
  return (
    <Query q={q} skeleton="page">
      {(i: any) => {
        const live = i.status !== "resolved";
        return (
          <>
            <PageHeader
              crumbs={<Link to="/incidents" className="hover:text-fg">Incidents</Link>}
              title={<><span className="mono mr-2 font-normal text-muted">{i.ref}</span>{i.title}</>}
              subtitle={
                <span className="flex flex-wrap items-center gap-3">
                  <Status value={i.severity} />
                  <StatusBadge status={i.status} />
                  {i.agent && <Link className="text-info hover:underline" to={`/agents/${i.agent.id}`}>{i.agent.name}</Link>}
                  <span>opened {ago(i.opened_at)}{i.created_by === "system" ? " by the monitors" : ` by ${i.created_by}`}</span>
                  <span>{i.owner ? <>owner <span className="text-fg">{i.owner}</span></> : "no owner yet"}</span>
                </span>
              }
              actions={live && (
                <>
                  <Button onClick={() => setAction("edit")}>Edit</Button>
                  {i.status === "open" && <Button onClick={() => setAction("acknowledge")}>Acknowledge</Button>}
                  {i.status !== "mitigated" && <Button onClick={() => setAction("mitigate")}>Mark mitigated</Button>}
                  <Button variant="primary" onClick={() => setAction("resolve")}>Resolve</Button>
                </>
              )}
            />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,1fr)]">
              <div className="min-w-0 space-y-4">
                {i.status === "resolved" && i.resolution && (
                  <Panel title="Resolution">
                    <KV items={[
                      ["Resolved", `${i.resolution.resolved_by}, ${dt(i.resolution.resolved_at)}`],
                      ["How", <span className="whitespace-pre-wrap">{i.resolution.note}</span>],
                      ...(i.resolution.root_cause ? ([["Root cause", <span className="whitespace-pre-wrap">{i.resolution.root_cause}</span>]] as [string, ReactNode][]) : []),
                      ["Open for", duration(i.opened_at, i.resolved_at)],
                    ]} />
                  </Panel>
                )}
                <Related r={i.related} />
                <Panel title="Summary" actions={live && <Button size="sm" onClick={() => setAction("edit")}>Edit</Button>}>
                  {i.summary ? <p className="text-[13px] whitespace-pre-wrap">{i.summary}</p> : <p className="text-[13px] text-muted">No summary yet. Say what users see and what is known so far.</p>}
                </Panel>
                <Panel pad={false} title={`Findings (${i.findings.length})`} description={i.live_findings ? `${i.live_findings} still live` : i.findings.length ? "All resolved" : undefined}
                  actions={live && <Button size="sm" onClick={() => setAction("add")}><PlusIcon size={13} /> Add findings</Button>}>
                  <DataTable data={i.findings} pageSize={false} rowHref={(f: any) => `/findings/${f.id}`}
                    empty="No findings. Add the findings this incident is about."
                    columns={[
                      { header: "Severity", accessorKey: "severity", meta: { width: "6.5rem", narrow: "4.25rem" }, cell: (c) => <><Status value={c.getValue()} className="max-md:hidden" /><Status value={c.getValue()} compact className="md:hidden" /></> },
                      { header: "Finding", accessorKey: "title", cell: ({ row }) => <div className="min-w-0 leading-tight"><div className="truncate font-medium" title={row.original.title}>{row.original.title}</div><div className="truncate text-[11.5px] text-muted">{row.original.monitor?.name ?? (row.original.gateway ? `gateway ${row.original.gateway.name}` : "—")} · {row.original.occurrences} {row.original.gateway ? "" : row.original.occurrences === 1 ? "trace" : "traces"} · last {ago(row.original.last_seen_at)}</div></div> },
                      { header: "Status", accessorKey: "status", meta: { width: "8.5rem" }, cell: (c) => <StatusBadge status={c.getValue()} /> },
                      ...(live ? [{
                        id: "remove", header: "", meta: { width: "5.5rem" },
                        cell: ({ row }: any) => <Button size="sm" variant="ghost" disabled={remove.isPending} onClick={(e) => { e.preventDefault(); e.stopPropagation(); remove.mutate(row.original.id); }} aria-label={`Remove ${row.original.title} from the incident`}>Remove</Button>,
                      }] : []),
                    ]} />
                  {remove.error && <div className="p-3"><ErrorState error={remove.error} /></div>}
                </Panel>
              </div>
              <Timeline incident={i} />
            </div>
            {(action === "acknowledge" || action === "mitigate" || action === "resolve") && <Transition i={i} kind={action} onClose={() => setAction(null)} />}
            {action === "edit" && <Edit i={i} onClose={() => setAction(null)} />}
            {action === "add" && <AddFindings i={i} onClose={() => setAction(null)} />}
          </>
        );
      }}
    </Query>
  );
}

/** Other incidents with the same finding: what fixed it last time, or that the fix did not hold. */
function Related({ r }: { r: any }) {
  const part = (title: string, side: any) => side?.count > 0 && (
    <div>
      <div className="mb-1 text-[12px] text-muted">{title}</div>
      <ul className="space-y-2">
        {side.items.map((o: any) => (
          <li key={o.id} className="text-[13px]">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <Link className="min-w-0 text-info hover:underline" to={`/incidents/${o.id}`}><span className="mono">{o.ref}</span> {o.title}</Link>
              <StatusBadge status={o.status} />
              <span className="text-[11.5px] text-faint">{o.resolved_at ? `resolved ${ago(o.resolved_at)}` : `opened ${ago(o.opened_at)}`}</span>
            </div>
            {(o.root_cause || o.note) && <div className="mt-0.5 line-clamp-3 break-words whitespace-pre-wrap text-muted">{o.root_cause ? `Root cause: ${o.root_cause}` : `“${o.note}”`}</div>}
          </li>
        ))}
      </ul>
      {side.count > side.items.length && <div className="mt-1 text-[12px] text-faint">and {side.count - side.items.length} more</div>}
    </div>
  );
  if (!r?.before?.count && !r?.after?.count) return null;
  return (
    <Panel title={r.before.count ? "Not the first time" : "It came back"} description="The same finding was in these incidents too.">
      <div className="space-y-4">
        {part("Came back after this one", r.after)}
        {part("Happened before", r.before)}
      </div>
    </Panel>
  );
}

function duration(from: string, to: string) {
  const mins = Math.max(0, Math.round((Date.parse(to) - Date.parse(from)) / 60000));
  if (mins < 60) return `${mins} min`;
  const h = Math.floor(mins / 60);
  return h < 48 ? `${h} h ${mins % 60} min` : `${Math.floor(h / 24)} days ${h % 24} h`;
}

/** Refreshes what a change to an incident touches. An incident page is cached under the key in
 *  its address (its id, or INC-n), so every open incident is refreshed, not one id. */
function useDone() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["incident"] });
    qc.invalidateQueries({ queryKey: ["incidents"] });
    qc.invalidateQueries({ queryKey: ["findings"] });
    qc.invalidateQueries({ queryKey: ["finding"] });
  };
}

const TRANSITION = {
  acknowledge: { title: "Acknowledge incident", button: "Acknowledge", success: "Incident acknowledged", text: "Tells the team someone is on it. If nobody owns the incident yet, you become its owner.", placeholder: "Looking at the refunds of 2.0.0" },
  mitigate: { title: "Mark incident mitigated", button: "Mark mitigated", success: "Incident marked mitigated", text: "The impact is stopped, for example by a rollback, but the cause is not fixed yet. A new finding of the agent sets it back to open.", placeholder: "Rolled back to 1.0.0" },
  resolve: { title: "Resolve incident", button: "Resolve", success: "Incident resolved", text: "Say what fixed it. If the problem comes back, a new incident opens.", placeholder: "Fixed in 2.0.1; covered by regression test refund-needs-approval" },
} as const;

function Transition({ i, kind, onClose }: { i: any; kind: "acknowledge" | "mitigate" | "resolve"; onClose: () => void }) {
  const [note, setNote] = useState("");
  const [cause, setCause] = useState("");
  const [withFindings, setWithFindings] = useState(false);
  const done = useDone();
  const t = TRANSITION[kind];
  const m = useMutation({
    mutationFn: () => post(`/incidents/${i.id}/${kind}`, kind === "resolve" ? { note, root_cause: cause, resolve_findings: withFindings } : { note }),
    meta: { success: t.success },
    onSuccess: () => { done(); onClose(); },
  });
  const blocked = kind === "resolve" && i.live_findings > 0 && !withFindings;
  return (
    <Dialog open onClose={onClose} title={t.title}>
      <div className="space-y-3">
        <p className="text-[13px] text-muted">{t.text}</p>
        <Field label={kind === "resolve" ? "What fixed it" : "Note"} hint={kind === "resolve" ? undefined : "optional"}>
          <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} placeholder={t.placeholder} />
        </Field>
        {kind === "resolve" && (
          <>
            <Field label="Root cause" hint="optional"><Textarea value={cause} onChange={(e) => setCause(e.target.value)} rows={2} placeholder="The approval check was removed from the refund flow" /></Field>
            {i.live_findings > 0 && (
              <Check checked={withFindings} onChange={setWithFindings} hint="Otherwise resolve each finding first.">
                Also resolve its {i.live_findings} live {i.live_findings === 1 ? "finding" : "findings"} with this note
              </Check>
            )}
          </>
        )}
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={m.isPending || (kind === "resolve" && !note.trim()) || blocked} onClick={() => m.mutate()}>{m.isPending ? "Saving…" : t.button}</Button>
        </div>
      </div>
    </Dialog>
  );
}

function Edit({ i, onClose }: { i: any; onClose: () => void }) {
  const members = useQuery({ queryKey: ["members"], queryFn: () => api("/members") });
  const [title, setTitle] = useState(i.title);
  const [summary, setSummary] = useState(i.summary ?? "");
  const [severity, setSeverity] = useState(i.severity);
  const [owner, setOwner] = useState(i.owner ?? "");
  const done = useDone();
  const m = useMutation({
    mutationFn: () => api(`/incidents/${i.id}`, { method: "PATCH", json: { title: title.trim(), summary, severity, owner: owner || null } }),
    meta: { success: "Incident updated" },
    onSuccess: () => { done(); onClose(); },
  });
  const people: any[] = (members.data as any[]) ?? [];
  return (
    <Dialog open onClose={onClose} title={`Edit ${i.ref}`}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (title.trim() && !m.isPending) m.mutate(); }}>
        <Field label="Title"><Input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} /></Field>
        <Field label="Summary" hint="what users see, what is known so far">
          <Textarea value={summary} onChange={(e) => setSummary(e.target.value)} rows={5} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Severity">
            <Select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}</Select>
          </Field>
          <Field label="Owner">
            <Select value={owner} onChange={(e) => setOwner(e.target.value)} aria-label="Owner">
              <option value="">Nobody</option>
              {people.map((p) => <option key={p.email} value={p.email}>{p.name ? `${p.name} (${p.email})` : p.email}</option>)}
            </Select>
          </Field>
        </div>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button type="button" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={m.isPending || !title.trim()}>{m.isPending ? "Saving…" : "Save"}</Button>
        </div>
      </form>
    </Dialog>
  );
}

function AddFindings({ i, onClose }: { i: any; onClose: () => void }) {
  const q = useQuery({ queryKey: ["findings", "for-incident", i.agent?.slug], queryFn: () => api(`/findings?agent=${encodeURIComponent(i.agent?.slug ?? "")}&limit=100`) });
  const free: any[] = ((q.data as any)?.items ?? []).filter((f: any) => !f.incident);
  const [chosen, setChosen] = useState<string[]>([]);
  // The list arrives after the dialog has focused its first button (Cancel); move focus to the
  // first finding once, unless the person has already moved it elsewhere.
  const list = useRef<HTMLUListElement>(null);
  const moved = useRef(false);
  useEffect(() => {
    if (moved.current || !free.length) return;
    moved.current = true;
    const at = document.activeElement;
    const dialog = list.current?.closest("[role=dialog]");
    if (!at || at === document.body || (dialog?.contains(at) && /^(cancel|close)$/i.test((at.textContent || at.getAttribute("aria-label") || "").trim())))
      list.current?.querySelector<HTMLInputElement>("input")?.focus();
  }, [free.length]);
  const done = useDone();
  const m = useMutation({
    mutationFn: () => post(`/incidents/${i.id}/findings`, { finding_ids: chosen }),
    meta: { success: "Findings added" },
    onSuccess: () => { done(); onClose(); },
  });
  return (
    <Dialog open onClose={onClose} title={`Add findings to ${i.ref}`}>
      <div className="space-y-3">
        <p className="text-[13px] text-muted">Findings of {i.agent?.name ?? "this agent"} that are not part of an incident. A finding in another incident has to be removed from it first.</p>
        <Query q={q}>
          {() => free.length === 0
            ? <p className="text-[13px] text-muted">No findings to add.</p>
            : (
              <ul ref={list} className="max-h-[50vh] space-y-2 overflow-y-auto">
                {free.map((f) => (
                  <li key={f.id}>
                    <Check checked={chosen.includes(f.id)} onChange={(v) => setChosen((c) => v ? [...c, f.id] : c.filter((x) => x !== f.id))} hint={`${f.severity} · ${LABEL[f.status] ?? f.status} · last seen ${ago(f.last_seen_at)}`}>
                      {f.title}
                    </Check>
                  </li>
                ))}
              </ul>
            )}
        </Query>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={m.isPending || chosen.length === 0} onClick={() => m.mutate()}>{m.isPending ? "Adding…" : chosen.length > 1 ? `Add ${chosen.length} findings` : "Add finding"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

function Timeline({ incident: i }: { incident: any }) {
  const [note, setNote] = useState("");
  const done = useDone();
  const m = useMutation({
    mutationFn: () => post(`/incidents/${i.id}/notes`, { note }),
    meta: { success: "Note added" },
    onSuccess: () => { setNote(""); done(); },
  });
  const events: any[] = [...i.events].reverse();
  return (
    <Panel title="Timeline" description="Every change, newest first. Entries cannot be edited; add a note to correct one.">
      <div className="mb-4 space-y-2">
        <Textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} aria-label="Note for the timeline" placeholder="What was tried, what was found" />
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end"><Button size="sm" disabled={m.isPending || !note.trim()} onClick={() => m.mutate()}>{m.isPending ? "Adding…" : "Add note"}</Button></div>
      </div>
      <ol className="relative space-y-3 border-l border-line pl-4">
        {events.map((e) => (
          <li key={e.id} className="relative text-[13px]">
            <span aria-hidden className="absolute top-[6px] -left-[21px] h-2 w-2 rounded-full border border-panel bg-line-strong" />
            <div className="leading-snug">{describe(e)}</div>
            {e.data?.note && e.kind !== "note" && <div className="mt-0.5 whitespace-pre-wrap text-muted">“{e.data.note}”</div>}
            {e.kind === "note" && <div className="mt-0.5 whitespace-pre-wrap">{e.data.note}</div>}
            <div className="mt-0.5 text-[11.5px] text-faint" title={dt(e.at)}>{e.actor === "system" ? "the monitors" : e.actor} · {ago(e.at)}</div>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

function FindingLink({ d }: { d: any }) {
  return <Link className="text-info hover:underline" to={`/findings/${d.finding_id}`}>{d.title}</Link>;
}

function describe(e: any): ReactNode {
  const d = e.data ?? {};
  switch (e.kind) {
    case "opened": return <>Opened{d.findings?.length ? <> from <FindingLink d={d.findings[0]} />{d.findings.length > 1 ? ` and ${d.findings.length - 1} more` : ""}</> : ""}</>;
    case "finding_added": return <>Finding added: <FindingLink d={d} /></>;
    case "finding_removed": return <>Finding removed: <FindingLink d={d} /></>;
    case "finding_acknowledged": return <>Finding acknowledged: <FindingLink d={d} /></>;
    case "finding_resolved": return <>Finding resolved: <FindingLink d={d} /></>;
    case "severity_changed": return <>Severity {d.from} → <span className="font-medium">{d.to}</span>{d.finding_id ? " (a more severe finding joined)" : ""}</>;
    case "owner_changed": return d.to ? <>Owner: <span className="font-medium">{d.to}</span></> : <>Owner cleared</>;
    case "title_changed": return <>Renamed to “{d.to}”</>;
    case "summary_changed": return <>Summary edited</>;
    case "acknowledged": return <>Acknowledged</>;
    case "mitigated": return <>Marked mitigated</>;
    case "reopened": return <span className="text-fail">Reopened: a new finding while mitigated</span>;
    case "resolved": return <span className="font-medium">Resolved{d.findings_resolved ? ` with ${d.findings_resolved} ${d.findings_resolved === 1 ? "finding" : "findings"}` : ""}{d.root_cause ? `. Root cause: ${d.root_cause}` : ""}</span>;
    case "note": return <span className="text-muted">Note</span>;
    default: return e.kind;
  }
}
