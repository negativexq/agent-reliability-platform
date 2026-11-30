import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { cx, DataTable, Input, LoadMore, Mono, PageHeader, Panel, Query, Status } from "../components/ui";
import { usePaged } from "../lib/paging";
import { api } from "../lib/api";
import { ago, ms, tokens, usd } from "../lib/format";
import { Usage } from "./traces";

export function SessionsPage() {
  const [q, setQ] = useState("");
  const query = usePaged(["sessions", q], `/sessions${q ? `?${new URLSearchParams({ q })}` : ""}`, { pageSize: 100 });
  return (
    <>
      <PageHeader
        title="Sessions"
        subtitle="Conversations: the traces that share the session id your agent reports, turn by turn."
        actions={<Input placeholder="Search session or user id" value={q} onChange={(e) => setQ(e.target.value)} className="w-64" />}
      />
      <Panel pad={false}>
        <Query q={query}>
          {(d: any) => (
            <DataTable data={d.items} pageSize={false} dense rowHref={(s: any) => `/sessions/${encodeURIComponent(s.session_id)}`}
              empty="No sessions yet. Report session.id (or gen_ai.conversation.id) on your agent's spans to group its traces into conversations."
              columns={[
                {
                  header: "Session", accessorKey: "session_id",
                  cell: ({ row }) => (
                    <div className="min-w-0 leading-tight">
                      <div className="mono truncate" title={row.original.session_id}>{row.original.session_id}</div>
                      <div className="truncate text-[11.5px] text-muted">{row.original.user_id ?? "no user id"}</div>
                    </div>
                  ),
                },
                { header: "Turns", accessorKey: "trace_count", meta: { width: "5rem" }, cell: (c) => <span className="tabular-nums">{c.getValue()}</span> },
                { header: "Errors", accessorKey: "error_count", meta: { width: "5.5rem" }, cell: (c) => <span className={cx("tabular-nums", c.getValue() > 0 ? "text-fail" : "text-faint")}>{c.getValue()}</span> },
                { header: "Usage", id: "usage", meta: { width: "7.5rem" }, cell: ({ row }) => <Usage t={row.original} /> },
                { header: "Duration", accessorKey: "duration_ms", meta: { width: "6.5rem" }, cell: (c) => <span className="whitespace-nowrap">{ms(c.getValue())}</span> },
                { header: "Last activity", accessorKey: "last_at", meta: { width: "7.5rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
              ]} />
          )}
        </Query>
        {query.data && query.data.first.total > query.data.items.length && <div className="border-t border-line px-3 py-2 text-xs text-faint">Showing {query.data.items.length} of {query.data.first.total}</div>}
        <LoadMore more={query.more} />
      </Panel>
    </>
  );
}

function Bubble({ who, text, tone }: { who: string; text: string | null; tone: "user" | "agent" }) {
  return (
    <div className={cx("flex", tone === "user" ? "justify-start" : "justify-end")}>
      <div className={cx("max-w-[78%] rounded-lg border px-3 py-2", tone === "user" ? "border-line bg-subtle" : "border-info/25 bg-info/5")}>
        <div className="mb-0.5 text-[11.5px] text-muted">{who}</div>
        {text ? <div className="text-[13px] break-words whitespace-pre-wrap">{text}</div> : <div className="text-[13px] text-faint italic">Not reported</div>}
      </div>
    </div>
  );
}

export function SessionView() {
  const { sessionId = "" } = useParams();
  const q = useQuery({ queryKey: ["session", sessionId], queryFn: () => api(`/sessions/${encodeURIComponent(sessionId)}`) });
  return (
    <Query q={q} skeleton="page">
      {(s: any) => (
        <>
          <PageHeader
            crumbs={<Link to="/sessions" className="hover:text-fg">Sessions</Link>}
            title={<span className="mono text-base">{s.session_id}</span>}
            subtitle={
              <span className="flex flex-wrap items-center gap-3">
                {s.user_id && <span>user <span className="mono">{s.user_id}</span></span>}
                <span>{s.trace_count} {s.trace_count === 1 ? "turn" : "turns"}{s.error_count > 0 && <span className="text-fail"> · {s.error_count} failed</span>}</span>
                <span>{ms(s.duration_ms)}</span>
                {s.input_tokens != null && <span>{tokens(s.input_tokens)} in · {tokens(s.output_tokens)} out</span>}
                {(s.input_tokens != null || s.cost_usd != null) && <span title={s.cost_usd == null ? "At least one turn has no known cost" : undefined}>{usd(s.cost_usd)}</span>}
                {s.models?.length > 0 && <span className="mono">{s.models.join(", ")}</span>}
                <Link className="text-info hover:underline" to={`/traces?session_id=${encodeURIComponent(s.session_id)}`}>all traces</Link>
              </span>
            }
          />
          <ol className="mx-auto max-w-4xl space-y-3">
            {s.turns.map((t: any, i: number) => (
              <li key={t.trace_id}>
                <Panel pad={false} className={cx(t.status === "error" && "border-fail/40")}>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-3 py-2 text-xs text-muted">
                    <span className="font-medium text-fg">Turn {i + 1}</span>
                    <Status value={t.status} />
                    <span className="whitespace-nowrap">{ago(t.started_at)}</span>
                    <span>{ms(t.duration_ms)}</span>
                    <span>{t.span_count} spans</span>
                    {(t.input_tokens != null || t.cost_usd != null) && <span>{tokens((t.input_tokens ?? 0) + (t.output_tokens ?? 0))} tok · {usd(t.cost_usd)}</span>}
                    <Link className="ml-auto inline-flex items-center gap-1 text-info hover:underline" to={`/traces/${t.trace_id}`}>
                      Open trace <Mono className="text-muted">{t.trace_id.slice(0, 8)}</Mono>
                    </Link>
                  </div>
                  <div className="space-y-2 p-3">
                    <Bubble who={t.user_id ?? s.user_id ?? "User"} text={t.input} tone="user" />
                    <Bubble who={t.root_name || "Agent"} text={t.output} tone="agent" />
                  </div>
                </Panel>
              </li>
            ))}
          </ol>
          {s.truncated && <p className="mx-auto mt-3 max-w-4xl text-xs text-faint">Showing the first {s.turns.length} of {s.trace_count} turns.</p>}
        </>
      )}
    </Query>
  );
}
