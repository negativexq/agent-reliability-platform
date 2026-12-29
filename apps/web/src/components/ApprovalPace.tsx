import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { DataTable, FilterChips, Panel, Query } from "./ui";
import { api } from "../lib/api";
import { span } from "../lib/format";

const DAYS = ["7", "30", "90"] as const;

/** Of the decisions whose time is known, how many came faster than the request can be read. */
function Unread({ r }: { r: any }) {
  if (!r.timed) return <span className="text-faint">not known</span>;
  if (!r.unread) return <span className="tabular-nums text-muted">none</span>;
  return <span className="whitespace-nowrap tabular-nums"><span className="font-medium text-warn">{r.unread}</span> <span className="text-muted">of {r.timed}</span></span>;
}

const number = (v: number) => <span className="tabular-nums">{v}</span>;
const columns = (first: any, extra: any) => [
  first,
  { header: "Decided", accessorKey: "decided", meta: { width: "6rem" }, cell: (c: any) => number(c.getValue()) },
  { header: "Rejected", id: "rejected", accessorFn: (r: any) => r.decided - r.approved, meta: { width: "6.5rem", hideBelow: "md" }, cell: (c: any) => number(c.getValue()) },
  extra,
  { header: "Typical time", accessorKey: "median_s", meta: { width: "8rem", hideBelow: "md" }, cell: (c: any) => <span className="tabular-nums whitespace-nowrap">{span(c.getValue())}</span> },
  { header: "Too fast to read", accessorKey: "unread", meta: { width: "9rem" }, cell: ({ row }: any) => <Unread r={row.original} /> },
];

/** Whether what people approve can have been read (ADR-0060). */
export function ApprovalPace() {
  const [days, setDays] = useState<(typeof DAYS)[number]>("30");
  const q = useQuery({ queryKey: ["approvals", "pace", days], queryFn: () => api(`/approvals/pace?days=${days}`), placeholderData: (d: any) => d });
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="max-w-[75ch] text-[12.5px] text-muted">
          The time is the most a person can have had for a request: since their decision before it, or since it came in. It is too fast when what is new in the request takes longer than that to read. Somebody who read several first and then decided them looks the same, so ask before you conclude.
        </p>
        <FilterChips label="Period" options={DAYS} value={days} onChange={setDays} render={(d) => `${d} days`} />
      </div>
      <Query q={q}>
        {(d: any) => (
          <div className="space-y-4">
            <Panel pad={false} title="By action" description="Never rejected, and fast? Ask about less">
              <DataTable<any> data={d.actions} empty="Nothing was decided in this period." columns={columns(
                { header: "Action", accessorKey: "action", cell: ({ row }: any) => <div className="min-w-0"><div className="mono truncate font-medium" title={row.original.action}>{row.original.action}</div><div className="mono truncate text-[11.5px] text-faint">{row.original.agent ?? "no agent named"}</div></div> },
                { header: "Nobody answered", accessorKey: "expired", meta: { width: "9rem", hideBelow: "lg" }, cell: (c: any) => number(c.getValue()) },
              )} />
            </Panel>
            <Panel pad={false} title={d.only_yours ? "Your decisions" : "By person"} description={d.only_yours ? "An admin sees everybody's" : "Only an admin sees this; the others see their own"}>
              <DataTable<any> data={d.people} empty={d.only_yours ? "You decided nothing in this period." : "Nobody decided anything in this period."} columns={columns(
                { header: "Person", accessorKey: "person", cell: (c: any) => <span className="block truncate" title={c.getValue()}>{c.getValue()}</span> },
                { header: "Most in an hour", accessorKey: "busiest_hour", meta: { width: "9rem", hideBelow: "lg" }, cell: (c: any) => number(c.getValue()) },
              )} />
            </Panel>
          </div>
        )}
      </Query>
    </div>
  );
}
