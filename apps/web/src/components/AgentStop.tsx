import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HandPalmIcon } from "@phosphor-icons/react";
import { useState } from "react";
import { api, post } from "../lib/api";
import { ago, dt } from "../lib/format";
import { Button, cx, Dialog, ErrorState, Label, Panel, Textarea } from "./ui";

type Gateway = { id: string; name: string; holds: boolean; said_at: string | null; under_way: number | null; open: number | null; last_heard_at: string | null; way_around: boolean };
type Stop = { id: string; reason: string; stopped_by: string; stopped_at: string; ended_at: string | null; ended_by: string | null; ended_reason: string | null };
type Stops = { active: Stop | null; gateways: Gateway[]; past: Stop[] };

/** Asked again every two seconds while a gateway has something to confirm, as often as the gateways ask. */
export function useStops(agentId: string | undefined) {
  return useQuery<Stops>({
    queryKey: ["agent-stops", agentId],
    queryFn: () => api(`/agents/${agentId}/stops`),
    enabled: !!agentId,
    refetchInterval: (q) => (q.state.data?.active || q.state.data?.gateways.some((g) => g.holds) ? 2_000 : 15_000),
  });
}

const calls = (n: number) => `${n} call${n === 1 ? "" : "s"}`;

function Said({ g }: { g: Gateway }) {
  if (!g.holds)
    return <span className="text-fail">Not confirmed. Its calls may still go out. {g.last_heard_at ? `Last heard from ${ago(g.last_heard_at)}.` : "Never heard from."}</span>;
  return (
    <span>
      <span className="text-pass">Refuses every call</span>
      {g.under_way ? <span className="text-warn">, {calls(g.under_way)} had already left</span> : null}
      {g.open ? <span className="text-warn">, {calls(g.open)} without a known outcome, being looked up</span> : null}
    </span>
  );
}

/** What the page of a stopped agent opens with: who stopped it, and what each gateway said about it. */
export function StoppedBanner({ agent, stops, canLetGoOn, onLetGoOn }: { agent: any; stops: Stops; canLetGoOn: boolean; onLetGoOn: () => void }) {
  const s = stops.active;
  if (!s) {
    const waiting = stops.gateways.filter((g) => g.holds);
    if (!waiting.length) return null;
    return <p className="mb-4 rounded-xl border border-line bg-panel px-4 py-2.5 text-[13px] text-muted" role="status">{agent.name} may go on. Still refusing its calls: {waiting.map((g) => g.name).join(", ")}, until the gateway asks again.</p>;
  }
  const all = stops.gateways.every((g) => g.holds);
  const around = stops.gateways.filter((g) => g.way_around);
  return (
    <section className="mb-4 rounded-xl border border-fail/30 bg-fail/8 px-4 py-3 text-[13px]" aria-label="Agent stopped">
      <div className="flex flex-wrap items-start gap-3">
        <HandPalmIcon size={18} weight="fill" className="mt-0.5 shrink-0 text-fail" aria-hidden />
        <div className="min-w-0 flex-1 basis-60">
          <div className="font-semibold" role="status">{all ? `${agent.name} is stopped` : `Stopping ${agent.name}: not every gateway has confirmed it`}</div>
          <div className="mt-0.5 break-words text-muted"><span title={dt(s.stopped_at)}>{ago(s.stopped_at)}</span> by {s.stopped_by}: {s.reason}</div>
        </div>
        {canLetGoOn && <Button size="sm" onClick={onLetGoOn}>Let it go on</Button>}
      </div>
      <ul className="mt-3 space-y-1.5 border-t border-fail/20 pt-3">
        {stops.gateways.map((g) => (
          <li key={g.id} className="flex flex-wrap gap-x-3 gap-y-0.5">
            <span className="mono min-w-32 break-all">{g.name}</span>
            <span className="min-w-0 flex-1 basis-60"><Said g={g} /></span>
          </li>
        ))}
      </ul>
      {!all && <p className="mt-3 text-muted">A gateway asks every two seconds. If one does not confirm, end its process: without it no call goes out.</p>}
      {around.length > 0 && <p className="mt-3 text-fail">The last try found a way to the tools around {around.map((g) => g.name).join(", ")}. Calls that go there are not stopped.</p>}
      <p className="mt-3 text-muted">The agent's program still runs and can still answer people. Nothing it has done is undone.</p>
    </section>
  );
}

export function StopDialog({ agent, stop, onClose }: { agent: any; stop: Stop | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const send = useMutation({
    meta: { success: stop ? "The agent may go on" : "Stop sent to the gateways" },
    mutationFn: () => post(stop ? `/agents/${agent.id}/stops/${stop.id}/end` : `/agents/${agent.id}/stops`, { reason: reason.trim() }),
    onSuccess: (state) => {
      qc.setQueryData(["agent-stops", agent.id], state);
      qc.invalidateQueries({ queryKey: ["agents"] });
      onClose();
    },
    onError: () => qc.invalidateQueries({ queryKey: ["agent-stops", agent.id] }), // somebody else was faster
  });
  return (
    <Dialog open onClose={onClose} title={stop ? `Let ${agent.name} go on?` : `Stop ${agent.name}?`}>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (reason.trim() && !send.isPending) send.mutate(); }}>
        <p className="text-[13px] text-muted">
          {stop
            ? "Its gateways carry out tool calls again within a few seconds."
            : "Its gateways refuse every tool call within a few seconds, until a person lets it go on. Calls that have already left cannot be called back."}
        </p>
        <div>
          <Label>{stop ? "Why it is safe again" : "Why"}</Label>
          <Textarea rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
          <p className="mt-1 text-[12px] text-faint">Goes into the audit log. The agent does not see it.</p>
        </div>
        {send.error && <ErrorState error={send.error} />}
        <div className="flex items-center justify-end gap-2 border-t border-line pt-4">
          <Button type="button" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant={stop ? "primary" : "danger"} disabled={!reason.trim() || send.isPending}>{stop ? "Let it go on" : "Stop agent"}</Button>
        </div>
      </form>
    </Dialog>
  );
}

export function PastStops({ past, className }: { past: Stop[]; className?: string }) {
  if (!past.length) return null;
  return (
    <Panel title="Earlier stops" className={cx("mt-4", className)}>
      <ul className="space-y-3 text-[13px]">
        {past.map((s) => (
          <li key={s.id} className="break-words">
            <div>{dt(s.stopped_at)} to {dt(s.ended_at)}</div>
            <div className="text-muted">{s.stopped_by}: {s.reason}</div>
            <div className="text-muted">{s.ended_by}: {s.ended_reason}</div>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
