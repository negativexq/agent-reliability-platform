import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CaretDownIcon as ChevronDown, CaretRightIcon as ChevronRight, XIcon } from "@phosphor-icons/react";
import type React from "react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Button, confirmAction, cx, DataTable, Empty, FilterChips, Input, Json, KV, Mono, PageHeader, Panel, Query, Select, Status, LoadMore } from "../components/ui";
import { usePaged } from "../lib/paging";
import { stepsOf, TraceGraph } from "../components/TraceGraph";
import { api } from "../lib/api";
import { ago, LOCALE, ms, short, tokens, usd } from "../lib/format";
import { ProductionChecks } from "./monitoring";

/** "scenario:cs-sec-unsafe-tool" → "cs-sec-unsafe-tool": the prefix repeats on every row. */
const scenarioKey = (k: string) => k.replace(/^scenario:/, "");

/** A trace is read by what it did: the scenario it ran (evaluation traces) or its root span
 * (production traces), with the scenario key, agent version and root span as the second line. */
function TraceName({ t }: { t: any }) {
  const title = t.title || t.root_name || "unnamed trace";
  const meta = [
    t.case_key ? `${scenarioKey(t.case_key)}${t.repeat_index != null ? `#${t.repeat_index}` : ""}` : t.title ? t.root_name : null,
    t.agent ? `${t.agent.slug}@${t.agent.version}` : null,
  ].filter(Boolean);
  return (
    <div className="min-w-0" title={[title, ...meta, t.root_name].filter((x, i, a) => x && a.indexOf(x) === i).join("\n")}>
      <div className={cx("truncate", t.title ? "font-medium" : "mono")}>{title}</div>
      {meta.length > 0 && <div className="mono truncate text-[11.5px] text-faint">{meta.join(" · ")}</div>}
    </div>
  );
}

/** Filters the trace list reads from the URL, so other pages can link straight to a slice. */
const URL_FILTERS = ["source", "status", "session_id", "start", "end", "model", "tool", "tool_status", "sort"] as const;

function rangeLabel(start: string | null, end: string | null) {
  const f = (iso: string) => new Date(iso).toLocaleString(LOCALE, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  if (start && end) return `${f(start)} – ${f(end)}`;
  return start ? `from ${f(start)}` : `until ${f(end!)}`;
}

export function TracesPage() {
  const [q, setQ] = useState("");
  const [search, setSearch] = useSearchParams();
  const get = (k: (typeof URL_FILTERS)[number]) => search.get(k) ?? "";
  const set = (k: (typeof URL_FILTERS)[number], v: string) => {
    const next = new URLSearchParams(search);
    if (v) next.set(k, v);
    else next.delete(k);
    if (k === "tool" && !v) next.delete("tool_status");
    setSearch(next, { replace: true });
  };
  const source = get("source"), status = get("status"), sort = get("sort");
  const filters = Object.fromEntries(URL_FILTERS.map((k) => [k, get(k)]).filter(([, v]) => v));
  const params = new URLSearchParams({ ...filters, ...(q && { q }) }).toString();
  const query = usePaged(["traces", params], `/traces${params ? `?${params}` : ""}`, { pageSize: 100 });

  // the slices a link can open, shown as removable chips so the list never hides why it is short
  const chips: { key: string; name: string; label: React.ReactNode; clear: () => void }[] = [];
  if (filters.session_id) chips.push({ key: "session", name: "session", label: <>Session <Link className="mono text-info hover:underline" to={`/sessions/${encodeURIComponent(filters.session_id)}`}>{short(filters.session_id, 20)}</Link></>, clear: () => set("session_id", "") });
  if (filters.start || filters.end) chips.push({ key: "range", name: "start time", label: <>Started {rangeLabel(filters.start ?? null, filters.end ?? null)}</>, clear: () => { const n = new URLSearchParams(search); n.delete("start"); n.delete("end"); setSearch(n, { replace: true }); } });
  if (filters.model) chips.push({ key: "model", name: `model ${filters.model}`, label: <>Calls model <span className="mono">{filters.model}</span></>, clear: () => set("model", "") });
  if (filters.tool) chips.push({ key: "tool", name: `tool ${filters.tool}`, label: <>{filters.tool_status === "failed" ? "A failed call to" : filters.tool_status === "blocked" ? "A blocked call to" : "Calls tool"} <span className="mono">{filters.tool}</span></>, clear: () => set("tool", "") });
  else if (filters.tool_status) chips.push({ key: "tool_status", name: `${filters.tool_status} tool call`, label: <>{filters.tool_status === "failed" ? "A failed tool call" : "A blocked tool call"}</>, clear: () => set("tool_status", "") });
  if (filters.status) chips.push({ key: "status", name: `status ${filters.status}`, label: <>Status <span className="font-medium">{filters.status}</span></>, clear: () => set("status", "") });
  if (filters.source) chips.push({ key: "source", name: `source ${filters.source}`, label: <>Source <span className="font-medium">{filters.source}</span></>, clear: () => set("source", "") });
  if (filters.sort === "slowest") chips.push({ key: "sort", name: "slowest first", label: <>Slowest first</>, clear: () => set("sort", "") });
  const toolScoped = !!(filters.tool || filters.tool_status);
  const clearAll = () => { setQ(""); setSearch(new URLSearchParams(), { replace: true }); };

  return (
    <>
      <PageHeader
        title="Traces"
        subtitle="Step-by-step records of what happened during each agent run, including every tool call."
        actions={
          <>
            <Input placeholder="Search scenario, name or trace id" aria-label="Search traces by scenario, root span name or trace id" value={q} onChange={(e) => setQ(e.target.value)} className="w-60" />
            <Select value={source} onChange={(e) => set("source", e.target.value)} className="w-32" aria-label="Source"><option value="">All sources</option><option>evaluation</option><option>ingest</option></Select>
            <Select value={status} onChange={(e) => set("status", e.target.value)} className="w-28" aria-label="Status"><option value="">Any status</option><option>ok</option><option>error</option></Select>
            <Select value={sort} onChange={(e) => set("sort", e.target.value)} className="w-32" aria-label="Order"><option value="">Newest first</option><option value="slowest">Slowest first</option></Select>
          </>
        }
      />
      {chips.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-2 text-[12.5px]" aria-label="Active filters">
          {chips.map((c) => (
            <span key={c.key} className="inline-flex h-7 items-center gap-1.5 rounded-lg border pointer-coarse:h-10 border-line bg-panel pr-1 pl-2.5 text-fg">
              {c.label}
              <button type="button" onClick={c.clear} aria-label={`Remove filter: ${c.name}`} className="flex size-5 items-center justify-center rounded-md text-muted pointer-coarse:size-8 hover:bg-subtle hover:text-fg">
                <XIcon size={12} weight="bold" aria-hidden />
              </button>
            </span>
          ))}
          {chips.length > 1 && (
            <button type="button" className="text-muted underline-offset-2 hover:text-fg hover:underline" onClick={clearAll}>
              Clear all
            </button>
          )}
        </div>
      )}
      <Panel pad={false}>
        <Query q={query}>
          {(d: any) => d.items.length === 0 && (chips.length || q) ? (
            <Empty title="No traces match these filters">
              <span className="block">Remove a filter above, or start over.</span>
              <Button size="sm" variant="default" className="mt-3" onClick={clearAll}>Clear filters</Button>
            </Empty>
          ) : (
            <DataTable data={d.items} pageSize={false} empty="No traces yet" dense rowHref={(t: any) => `/traces/${t.trace_id}`} columns={[
              { header: "Trace", id: "name", cell: ({ row }) => <TraceName t={row.original} /> },
              { header: "Trace id", accessorKey: "trace_id", meta: { width: "8.5rem", hideBelow: "lg" }, cell: (c) => <span title={c.getValue()}><Mono>{short(c.getValue(), 12)}</Mono></span> },
              { header: "Source", accessorKey: "source", meta: { width: "6.5rem", hideBelow: "xl" } },
              { header: "Status", accessorKey: "status", meta: { width: "6rem" }, cell: (c) => <Status value={c.getValue()} slot /> },
              // the trace's own status can be ok after a failed or blocked tool call, so show those calls
              ...(toolScoped ? [{ header: filters.tool ? `${filters.tool} calls` : "Tool calls", id: "tool_calls", meta: { width: "11rem" }, cell: ({ row }: any) => <ToolCalls c={row.original.tool_calls} /> }] : []),
              { header: "Spans", accessorKey: "span_count", meta: { width: "4.5rem", hideBelow: "xl" } },
              { header: "Usage", id: "usage", meta: { width: "7rem", hideBelow: "xl" }, cell: ({ row }) => <Usage t={row.original} /> },
              { header: "Duration", accessorKey: "duration_ms", meta: { width: "5.5rem" }, cell: (c) => <span className="whitespace-nowrap">{ms(c.getValue())}</span> },
              { header: "Started", accessorKey: "started_at", meta: { width: "5.5rem", hideBelow: "md" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
        {query.data && query.data.first.total > query.data.items.length && <div className="border-t border-line px-3 py-2 text-xs text-faint">Showing {query.data.items.length} of {query.data.first.total}</div>}
        <LoadMore more={query.more} />
      </Panel>
    </>
  );
}

/** How a trace's tool calls in the filter's scope went: "3 calls · 1 failed · 1 blocked". */
function ToolCalls({ c }: { c?: { calls: number; failed: number; blocked: number } | null }) {
  if (!c) return <span className="text-faint">—</span>;
  return (
    <span className="whitespace-nowrap tabular-nums">
      <span className="text-muted">{c.calls} {c.calls === 1 ? "call" : "calls"}</span>
      {c.failed > 0 && <> · <span className="text-fail">{c.failed} failed</span></>}
      {c.blocked > 0 && <> · <span className="text-warn">{c.blocked} blocked</span></>}
    </span>
  );
}

type SpanNode = any & { children: SpanNode[]; depth: number };

const KIND_COLOR: Record<string, string> = {
  agent: "bg-info", tool: "bg-pass", llm: "bg-cat-violet", approval: "bg-warn", internal: "bg-faint", guardrail: "bg-fail", retrieval: "bg-cat-cyan", memory: "bg-cat-lime", plan: "bg-fg", workflow: "bg-info/50", backend: "bg-cat-pink",
};

const MEMORY_DID: Record<string, string> = {
  search_memory: "Searched", create_memory: "Kept something new", update_memory: "Changed what it kept", upsert_memory: "Kept or changed something",
  delete_memory: "Deleted", create_memory_store: "Made a store", delete_memory_store: "Deleted a store",
};

/** What a search or a memory step did, in words. The records themselves are among the attributes. */
function stepRows(s: any): [string, React.ReactNode][] {
  const a = s.attributes ?? {};
  const rows: [string, React.ReactNode][] = [];
  const text = (v: unknown) => <span className="[overflow-wrap:anywhere]">{String(v)}</span>;
  const count = a["gen_ai.memory.record.count"];
  if (s.kind === "memory") rows.push(["Memory", `${MEMORY_DID[a["gen_ai.operation.name"]] ?? "Not said what it did"}${count != null ? ` (${count} ${Number(count) === 1 ? "record" : "records"})` : ""}`]);
  if (a["gen_ai.memory.store.id"] != null) rows.push(["Store", text(a["gen_ai.memory.store.id"])]);
  const query = a["gen_ai.memory.query.text"] ?? a["gen_ai.retrieval.query.text"];
  if (query != null) rows.push(["Searched for", text(query)]);
  return rows;
}

/** Tokens over cost; a dash when the trace reported no usage at all. */
export function Usage({ t }: { t: any }) {
  if (t.input_tokens == null && t.cost_usd == null) return <span className="text-faint">—</span>;
  const total = (t.input_tokens ?? 0) + (t.output_tokens ?? 0);
  return (
    <div className="min-w-0 leading-tight" title={`${t.input_tokens ?? "?"} input · ${t.output_tokens ?? "?"} output tokens`}>
      <div className="tabular-nums">{tokens(total)} tok</div>
      <div className="text-[11.5px] text-muted">{usd(t.cost_usd)}</div>
    </div>
  );
}

function buildTree(spans: any[]): SpanNode[] {
  const byId = new Map<string, SpanNode>();
  spans.forEach((s) => byId.set(s.span_id, { ...s, children: [], depth: 0 }));
  const roots: SpanNode[] = [];
  byId.forEach((n) => {
    const p = n.parent_span_id && byId.get(n.parent_span_id);
    if (p) p.children.push(n);
    else roots.push(n);
  });
  const flat: SpanNode[] = [];
  const walk = (n: SpanNode, d: number) => {
    n.depth = d;
    flat.push(n);
    n.children.sort((a: any, b: any) => a.start_time.localeCompare(b.start_time)).forEach((c: SpanNode) => walk(c, d + 1));
  };
  roots.sort((a, b) => a.start_time.localeCompare(b.start_time)).forEach((r) => walk(r, 0));
  return flat;
}

export function TraceExplorer() {
  const { traceId } = useParams();
  const q = useQuery({ queryKey: ["trace", traceId], queryFn: () => api(`/traces/${traceId}`) });
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me") });
  const qc = useQueryClient();
  const navigate = useNavigate();
  const remove = useMutation({
    meta: { success: "Trace deleted", errorToast: true },
    mutationFn: () => api(`/traces/${traceId}`, { method: "DELETE" }),
    onSuccess: () => { qc.removeQueries({ queryKey: ["trace", traceId] }); qc.invalidateQueries({ queryKey: ["traces"] }); navigate("/traces"); },
  });
  async function deleteTrace() {
    if (await confirmAction({ title: "Delete this production trace?", body: "The trace and its spans are deleted, and its conversation summary is updated. This cannot be undone. Check results and findings stay; they hold masked previews only.", confirmLabel: "Delete trace" })) remove.mutate();
  }
  const [sel, setSel] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");
  const [view, setView] = useState<"tree" | "graph">("tree");
  const flat = useMemo(() => (q.data ? buildTree(q.data.spans) : []), [q.data]);

  return (
    <Query q={q} skeleton="page">
      {(t: any) => {
        const t0 = new Date(t.started_at).getTime();
        const total = Math.max(1, new Date(t.ended_at).getTime() - t0);
        const hidden = new Set<string>();
        flat.forEach((n) => {
          if (n.parent_span_id && (collapsed.has(n.parent_span_id) || hidden.has(n.parent_span_id))) hidden.add(n.span_id);
        });
        const visible = flat.filter((n) => !hidden.has(n.span_id) && (!filter || JSON.stringify([n.name, n.attributes, n.events]).toLowerCase().includes(filter.toLowerCase())));
        const selected = flat.find((n) => n.span_id === sel) ?? flat[0];
        const evidenceFor = (spanId: string) => t.evaluator_evidence.filter((e: any) => e.span_id === spanId);
        return (
          <>
            <PageHeader
              crumbs={<Link to="/traces" className="hover:text-fg">Traces</Link>}
              title={t.title ? t.title : <span className="mono text-base">{t.root_name}</span>}
              subtitle={
                <span className="flex flex-wrap items-center gap-3">
                  <Mono copy={t.trace_id}>{t.trace_id}</Mono>
                  <Status value={t.status} />
                  <span>{t.span_count} spans · {ms(total)}</span>
                  {t.input_tokens != null && <span title={`${t.input_tokens} input · ${t.output_tokens ?? "?"} output tokens`}>{tokens(t.input_tokens)} in · {tokens(t.output_tokens)} out</span>}
                  {(t.input_tokens != null || t.cost_usd != null) && <span title={t.cost_usd == null ? "Set a price for the model under Model providers, or report gen_ai.usage.cost" : undefined}>{usd(t.cost_usd)}</span>}
                  {t.models?.length > 0 && <span className="mono">{t.models.join(", ")}</span>}
                  {t.session_id && <Link className="text-info hover:underline" to={`/sessions/${encodeURIComponent(t.session_id)}`}>session <span className="mono">{t.session_id}</span></Link>}
                  {t.agent && <span className="mono">{t.agent.slug}@{t.agent.version}</span>}
                  {t.execution && <Link className="text-info hover:underline" to={`/runs/${t.execution.run_id}?execution=${t.execution.id}`}>execution <span className="mono">{scenarioKey(t.execution.case_key)}</span> ({t.execution.status})</Link>}
                </span>
              }
              actions={
                <div className="flex items-center gap-2">
                  <Input placeholder="Filter spans" value={filter} onChange={(e) => setFilter(e.target.value)} className="w-52" />
                  {t.source === "ingest" && me.data?.role === "admin" && <Button variant="danger" onClick={() => void deleteTrace()} disabled={remove.isPending}>{remove.isPending ? "Deleting…" : "Delete trace"}</Button>}
                </div>
              }
            />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(320px,1fr)]">
              <Panel pad={false} title={
                <FilterChips label="Trace view" options={["tree", "graph"] as const} value={view} onChange={setView} render={(v) => (v === "tree" ? "Span tree & waterfall" : `Step graph (${stepsOf(t.spans).length})`)} />
              }>
                {view === "graph" ? (
                  <TraceGraph spans={t.spans} evidence={t.evaluator_evidence} selected={selected?.span_id} onSelect={setSel} />
                ) : (<>
                <div className="max-h-[70vh] overflow-auto">
                  {visible.map((n) => {
                    const start = new Date(n.start_time).getTime() - t0;
                    const dur = n.duration_ms ?? 0;
                    const ev = evidenceFor(n.span_id);
                    const failed = ev.some((e: any) => e.status === "FAIL");
                    const toolStatus = n.attributes?.["tool.status"];
                    return (
                      <div
                        key={n.span_id}
                        onClick={() => setSel(n.span_id)}
                        className={cx("grid cursor-pointer grid-cols-[minmax(260px,1fr)_minmax(200px,1.2fr)] items-center border-b border-line text-[12.5px] hover:bg-subtle", selected?.span_id === n.span_id && "bg-subtle", (n.status === "error" || failed) && "bg-fail/5")}
                      >
                        <div className="flex h-7 min-w-0 items-center gap-1 pr-2" style={{ paddingLeft: 8 + n.depth * 14 }}>
                          {n.children.length ? (
                            <button onClick={(e) => { e.stopPropagation(); const c = new Set(collapsed); c.has(n.span_id) ? c.delete(n.span_id) : c.add(n.span_id); setCollapsed(c); }} className="text-faint hover:text-fg">
                              {collapsed.has(n.span_id) ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
                            </button>
                          ) : <span className="w-3" />}
                          <span className={cx("h-2 w-2 shrink-0 rounded-sm", KIND_COLOR[n.kind] ?? "bg-faint")} title={n.kind} />
                          <span className={cx("mono truncate", n.status === "error" && "text-fail")}>{n.name}</span>
                          {toolStatus && toolStatus !== "completed" && <Status value={toolStatus === "blocked" ? "BLOCK" : toolStatus} className="ml-1" />}
                          {ev.length > 0 && <Status value={failed ? "FAIL" : "PASS"} className="ml-auto" />}
                        </div>
                        <div className="relative h-7 border-l border-line">
                          <div className={cx("absolute top-2 h-3 rounded-sm opacity-80", KIND_COLOR[n.kind] ?? "bg-faint")} style={{ left: `${(start / total) * 100}%`, width: `max(2px, ${(dur / total) * 100}%)` }} />
                          <span className="absolute top-1.5 right-1 text-[11px] text-faint tabular-nums">{ms(dur)}</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
                <div className="flex flex-wrap gap-3 border-t border-line px-3 py-2 text-xs text-muted">
                  {Object.entries(KIND_COLOR).filter(([k]) => t.spans.some((s: any) => s.kind === k)).map(([k, c]) => <span key={k} className="flex items-center gap-1"><span className={cx("h-2 w-2 rounded-sm", c)} />{k}</span>)}
                </div>
                </>)}
              </Panel>
              <div className="space-y-4">
                <ProductionChecks traceId={t.trace_id} />
                {selected && (
                  <Panel title={<span className="mono">{selected.name}</span>}>
                    <KV items={[
                      ["Span id", <Mono copy={selected.span_id}>{selected.span_id}</Mono>],
                      ["Parent", <Mono>{selected.parent_span_id ?? "—"}</Mono>],
                      ["Kind", selected.kind], ...stepRows(selected), ["Status", <Status value={selected.status} />],
                      ["Duration", ms(selected.duration_ms)],
                      ...(selected.model || selected.input_tokens != null || selected.cost_usd != null
                        ? ([
                            ["Model", <span className="mono">{selected.model ?? "—"}</span>],
                            ["Tokens", `${tokens(selected.input_tokens)} in · ${tokens(selected.output_tokens)} out`],
                            ["Cost", usd(selected.cost_usd)],
                          ] as [string, React.ReactNode][])
                        : []),
                      ["Source", selected.attributes?.["agentrel.source"] === "platform" ? "platform (observer)" : "agent (self-reported)"],
                    ]} />
                    <div className="mt-3 mb-1 text-xs text-muted">Attributes</div>
                    <Json value={selected.attributes} maxHeight={320} />
                    {selected.events?.length > 0 && (
                      <>
                        <div className="mt-3 mb-1 text-xs text-muted">Events</div>
                        <Json value={selected.events} maxHeight={240} />
                      </>
                    )}
                    {evidenceFor(selected.span_id).length > 0 && (
                      <>
                        <div className="mt-3 mb-1 text-xs text-muted">Evaluator evidence linked to this span</div>
                        {evidenceFor(selected.span_id).map((e: any, i: number) => (
                          <div key={i} className="mb-1 flex items-start gap-2"><Status value={e.status} slot /><span className="mono">{e.evaluator}</span><span className="text-muted">{e.reason}</span></div>
                        ))}
                      </>
                    )}
                  </Panel>
                )}
                {t.evaluator_evidence.length > 0 && (
                  <Panel title="All evaluator results for this trace">
                    <div className="space-y-1">
                      {t.evaluator_evidence.map((e: any, i: number) => (
                        <button key={i} onClick={() => e.span_id && setSel(e.span_id)} className={cx("flex w-full items-start gap-2 rounded px-1 py-0.5 text-left", e.span_id && "hover:bg-subtle")}>
                          <Status value={e.status} slot />
                          <span className="mono shrink-0">{e.evaluator}</span>
                          <span className="min-w-0 text-muted [overflow-wrap:anywhere]">{e.reason}</span>
                        </button>
                      ))}
                    </div>
                  </Panel>
                )}
              </div>
            </div>
          </>
        );
      }}
    </Query>
  );
}
