import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { ago, dt } from "../lib/format";
import { Badge, DataTable, Panel } from "./ui";

/** Which models a version asked and which answered: in its tests, and in production (ADR-0061). */
export function AnsweringModels({ versionId }: { versionId: string }) {
  const q = useQuery({ queryKey: ["answering-models", versionId], queryFn: () => api(`/agent-versions/${versionId}/models`) });
  const items: any[] = q.data?.items ?? [];
  if (!items.length) return null; // no trace of this version names a model
  const tests = items.some((m) => m.tested);
  return (
    <Panel pad={false} className="mt-4" title="Models that answered" description="As the agent's traces say">
      <DataTable<any> data={items} pageSize={false} columns={[
        { header: "Model", id: "model", cell: ({ row: { original: m } }) => (
          <div className="min-w-0">
            {m.answered ? <div className="mono truncate font-medium" title={m.answered}>{m.answered}</div> : <div className="truncate text-muted">does not say who answered</div>}
            {m.asked && m.asked !== m.answered && <div className="truncate text-[11.5px] text-muted">asked for <span className="mono">{m.asked}</span></div>}
          </div>
        ) },
        { header: "In its tests", accessorKey: "tested", meta: { width: "8rem" }, cell: (c) => c.getValue() ? <Badge tone="pass">yes</Badge> : <Badge tone={tests ? "warn" : "neutral"}>{tests ? "no" : "never tested"}</Badge> },
        { header: "In production", id: "production", meta: { width: "13rem", hideBelow: "md" }, cell: ({ row: { original: m } }) => m.first_seen_at
          ? <span className="text-muted" title={`first ${dt(m.first_seen_at)}, last ${dt(m.last_seen_at)}`}>since {ago(m.first_seen_at)}, <Link className="text-info hover:underline" to={`/traces/${m.trace_id}`}>first trace</Link></span>
          : <span className="text-faint">not seen</span> },
      ]} />
    </Panel>
  );
}
