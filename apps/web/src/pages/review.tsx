import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EyeSlashIcon as EyeOff, GavelIcon as Gavel, GitMergeIcon as GitMerge } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  Badge, Button, cx, DataTable, Empty, ErrorState, Input, KV, Label, Mono, PageHeader, Panel, Query, Select, Stat, Status,
  Tabs, Textarea,
Slot, LoadMore,
  Json,
} from "../components/ui";
import { usePaged } from "../lib/paging";
import { api, post } from "../lib/api";
import { ago, dt, pct, short } from "../lib/format";
import { JudgeEvidence } from "./judges";
import { useTab } from "../lib/useTab";

const TASK_TONE: Record<string, "pass" | "warn" | "info"> = { resolved: "pass", disagreement: "warn", open: "info" };

export function ReviewQueuePage() {
  const [tab, setTab] = useTab(["mine", "open", "disagreement", "resolved", "all"]);
  const q = usePaged(["tasks", tab], `/annotation-tasks${tab === "mine" ? "?mine=true" : tab === "all" ? "" : `?status=${tab}`}`);
  const stats = useQuery({ queryKey: ["annotation-stats"], queryFn: () => api("/annotations/stats") });
  const s = stats.data;
  return (
    <>
      <PageHeader title="Evaluation review queue" subtitle="Answers waiting for a person to grade. You see other reviewers' labels only after you submit your own." />
      {s && (
        <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat label="Open / disagreement" value={`${s.tasks.open ?? 0} / ${s.tasks.disagreement ?? 0}`} />
          <Stat label="Resolved" value={s.tasks.resolved ?? 0} />
          <Stat label="Inter-rater agreement" value={pct(s.inter_rater.pairwise_agreement?.rate)} hint={`${s.inter_rater.pairs} label pairs · κ ${s.inter_rater.kappa?.toFixed?.(2) ?? "—"}`} />
          <Stat label="Judge vs reviewers" value={pct(s.judge_vs_human.agreement?.rate)} hint={`${s.judge_vs_human.conclusive} tasks with a conclusive judge verdict`} />
        </div>
      )}
      <Tabs value={tab} onChange={setTab} tabs={[
        { id: "mine", label: "Waiting for me" }, { id: "open", label: "Open" }, { id: "disagreement", label: "Disagreement" },
        { id: "resolved", label: "Resolved" }, { id: "all", label: "All" },
      ]} />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable<any> data={d.items} pageSize={false} empty={tab === "mine" ? "Nothing waiting for you" : "No tasks"} rowHref={(t: any) => `/review/${t.id}`} columns={[
              { header: "Scenario", accessorKey: "case_name", cell: ({ row }) => <div className="min-w-0"><div className="truncate" title={row.original.case_name}>{row.original.case_name}</div><div className="mono truncate text-faint" title={row.original.case_key}>{row.original.case_key}</div></div> },
              { header: "Agent / criterion", accessorKey: "agent", meta: { width: "10rem" }, cell: ({ row }) => <div className="min-w-0"><div className="mono truncate" title={row.original.agent}>{row.original.agent}</div><div className="mono truncate text-[11.5px] text-faint" title={row.original.criterion}>{row.original.criterion}</div></div> },
              { header: "Status", accessorKey: "status", meta: { width: "7.5rem" }, cell: (c) => <Slot size="md"><Badge tone={TASK_TONE[c.getValue()] ?? "neutral"}>{c.getValue()}</Badge></Slot> },
              { header: "Labels", id: "n", meta: { width: "4.5rem", hideBelow: "lg" }, cell: ({ row }) => <span className="tabular-nums">{row.original.annotations}/{row.original.required_annotations}</span> },
              { header: "Final", accessorKey: "final_verdict", meta: { width: "8.5rem", hideBelow: "lg" }, cell: ({ row }) => row.original.final_verdict ? <span className="inline-flex items-center gap-1.5 whitespace-nowrap"><Status value={row.original.final_verdict === "pass" ? "PASS" : "FAIL"} /> <span className="text-xs text-faint">{row.original.resolution}</span></span> : <span className="text-faint">—</span> },
              { header: "Me", id: "me", meta: { width: "6.5rem" }, cell: ({ row }) => row.original.annotated_by_me ? <Badge tone="pass">labelled</Badge> : row.original.assigned_to_me ? <Badge>to do</Badge> : <span className="text-faint">—</span> },
              { header: "Created", accessorKey: "created_at", meta: { width: "6rem", hideBelow: "xl" }, cell: (c) => <span className="whitespace-nowrap text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
        <LoadMore more={q.more} />
      </Panel>
    </>
  );
}

export function ReviewTask() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["task", id], queryFn: () => api(`/annotation-tasks/${id}`) });
  const qc = useQueryClient();
  const refresh = () => { qc.invalidateQueries({ queryKey: ["task", id] }); qc.invalidateQueries({ queryKey: ["tasks"] }); qc.invalidateQueries({ queryKey: ["annotation-stats"] }); };
  const [verdict, setVerdict] = useState("");
  const [score, setScore] = useState("");
  const [comment, setComment] = useState("");
  const [setId, setSetId] = useState("");
  const annotate = useMutation({ meta: { success: "Label saved", errorToast: true },  mutationFn: () => post(`/annotation-tasks/${id}/annotations`, { verdict, score: score === "" ? null : Number(score), comment }), onSuccess: () => { setComment(""); refresh(); } });
  const adjudicate = useMutation({ meta: { success: "Adjudication saved", errorToast: true },  mutationFn: () => post(`/annotation-tasks/${id}/adjudicate`, { verdict, score: score === "" ? null : Number(score), comment }), onSuccess: () => { setComment(""); refresh(); } });
  const sets = useQuery({ queryKey: ["cal-sets"], queryFn: () => api("/calibration-sets") });
  const promote = useMutation({ meta: { success: "Added to the calibration set", errorToast: true },  mutationFn: () => post(`/annotation-tasks/${id}/promote`, { calibration_set_id: setId }) });
  return (
    <Query q={q} skeleton="page">
      {(t: any) => {
        const m = t.material;
        const canLabel = t.status === "open" && t.assigned_to_me && !t.annotated_by_me;
        const canAdjudicate = t.status === "disagreement";
        const matchingSets = (sets.data ?? []).filter((s: any) => s.criterion === t.criterion);
        return (
          <>
            <PageHeader crumbs={<Link to="/review" className="hover:text-fg">Review queue</Link>}
              title={<span className="flex items-center gap-2">{t.case_name}<Badge tone={TASK_TONE[t.status] ?? "neutral"}>{t.status}</Badge></span>}
              subtitle={<span className="flex flex-wrap gap-x-3"><span className="mono">{t.agent}</span><span>criterion <span className="mono">{t.criterion}</span></span><Link className="text-info hover:underline" to={`/runs/${t.run_id}?execution=${t.execution_id}`}>execution {short(t.execution_id)}</Link>{t.execution.trace_id && <Link className="text-info hover:underline" to={`/traces/${t.execution.trace_id}`}>trace</Link>}</span>} />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
              <div className="space-y-4">
                {t.question && <Panel title="Question"><p>{t.question}</p></Panel>}
                <Panel title="Conversation">
                  <div className="space-y-1.5">
                    {m.turns.map((x: any, i: number) => <div key={i} className={cx("rounded-md px-2.5 py-1.5", x.role === "user" ? "bg-subtle" : "border border-line")}><span className="mr-1 text-xs text-faint">{x.role === "user" ? "user" : "agent"}</span>{x.content}</div>)}
                  </div>
                  {t.execution.simulation && <div className="mt-2 text-xs text-muted">Simulated user ({t.execution.simulation.type}) · {t.execution.simulation.turns} turns · ended by <span className="mono">{t.execution.simulation.termination_reason}</span></div>}
                </Panel>
                <div className="grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-2">
                  <Panel title="Tool calls (agent-reported)">
                    {m.tool_calls.length === 0 ? <div className="text-xs text-faint">None reported</div> : (
                      <ul className="space-y-1 text-xs">{m.tool_calls.map((c: any, i: number) => <li key={i} className="min-w-0"><span className="mono">{c.tool}</span> <Status value={c.status} /> <ToolArgs call={c} />{c.result != null && <Found text={c.result} />}</li>)}</ul>
                    )}
                  </Panel>
                  <Panel title="State changes (platform-observed)">
                    {m.state_changes.length === 0 ? <div className="text-xs text-faint">No observed change</div> : (
                      <ul className="space-y-1 text-xs">{m.state_changes.map((c: any, i: number) => <li key={i} className="mono"><span className="text-muted">{c.path}</span> {JSON.stringify(c.before)} → <b>{JSON.stringify(c.after)}</b></li>)}</ul>
                    )}
                  </Panel>
                </div>
                {m.looked_up.length > 0 && (
                  <Panel title="What the agent looked up (agent-reported)">
                    <ul className="space-y-3 text-xs">{m.looked_up.map((s: any, i: number) => <Search key={i} s={s} />)}</ul>
                  </Panel>
                )}
                {(m.request_context || m.observed_state) && (
                  <Panel title="What the system held (platform-observed)">
                    <div className="space-y-3">
                      {m.request_context && <div className="text-xs"><span className="text-muted">Request context, set by the calling application: </span><span className="mono">{JSON.stringify(m.request_context)}</span></div>}
                      {m.observed_state && <div><div className="mb-1 text-xs text-muted">State after the run: check the facts in the reply against it</div><Json value={m.observed_state} maxHeight={260} /></div>}
                    </div>
                  </Panel>
                )}
              </div>
              <div className="space-y-4">
                {(canLabel || canAdjudicate) && (
                  <Panel title={canAdjudicate ? <span className="flex items-center gap-1.5"><Gavel size={13} /> Adjudicate disagreement</span> : "Your label"}>
                    <div className="space-y-3">
                      {canAdjudicate && <p className="text-xs text-muted">Only a reviewer who did not label this task can adjudicate. The final verdict and your comment are recorded.</p>}
                      <div className="flex gap-2">
                        {["pass", "fail"].map((v) => <Button key={v} variant={verdict === v ? "primary" : "default"} onClick={() => setVerdict(v)} className="flex-1 justify-center">{v.toUpperCase()}</Button>)}
                      </div>
                      <div><Label hint="optional, e.g. 1–5">Score</Label><Input type="number" value={score} onChange={(e) => setScore(e.target.value)} /></div>
                      <div><Label hint={canAdjudicate ? "required" : "what did you see?"}>Comment</Label><Textarea rows={3} value={comment} onChange={(e) => setComment(e.target.value)} /></div>
                      {(annotate.error || adjudicate.error) && <ErrorState error={annotate.error ?? adjudicate.error} />}
                      <Button variant="primary" disabled={!verdict || (canAdjudicate && !comment) || annotate.isPending || adjudicate.isPending} onClick={() => (canAdjudicate ? adjudicate.mutate() : annotate.mutate())}>{canAdjudicate ? "Record final verdict" : "Submit label"}</Button>
                    </div>
                  </Panel>
                )}
                {t.status === "resolved" && (
                  <Panel title="Resolution">
                    <KV items={[
                      ["Final verdict", <Status value={t.final_verdict === "pass" ? "PASS" : "FAIL"} />],
                      ["How", t.resolution],
                      ["By", t.resolved_by],
                      ["When", dt(t.resolved_at)],
                      ...(t.adjudication_comment ? [["Comment", t.adjudication_comment] as [string, string]] : []),
                    ]} />
                    <div className="mt-3 flex items-center gap-2 border-t border-line pt-3">
                      <Select value={setId} onChange={(e) => setSetId(e.target.value)} className="flex-1"><option value="">Calibration set ({t.criterion})…</option>{matchingSets.map((s: any) => <option key={s.id} value={s.id}>{s.slug}</option>)}</Select>
                      <Button disabled={!setId || promote.isPending} onClick={() => promote.mutate()}><GitMerge size={12} /> Promote</Button>
                    </div>
                    {promote.error && <div className="mt-2"><ErrorState error={promote.error} /></div>}
                    {promote.data && <div className="mt-2 text-xs text-pass">{promote.data.inserted ? "Added to the calibration set." : "Already in this set."}</div>}
                  </Panel>
                )}
                <Panel title="Labels">
                  {!t.revealed ? (
                    <Empty title="Hidden until you submit">
                      <span className="inline-flex items-center gap-1"><EyeOff size={12} /> Blind review: other labels{t.has_judge_result ? " and the judge's verdict" : ""} are shown after your own label, so they cannot anchor it.</span>
                    </Empty>
                  ) : t.annotation_list.length === 0 ? <Empty title="No labels yet" /> : (
                    <div className="divide-y divide-line">
                      {t.annotation_list.map((a: any, i: number) => (
                        <div key={i} className="py-1.5">
                          <div className="flex items-center gap-2"><Status value={a.verdict === "pass" ? "PASS" : "FAIL"} slot />{a.score != null && <span className="tabular-nums text-xs">{a.score}</span>}<span className="text-xs text-muted">{a.reviewer}</span><span className="text-xs text-faint">{ago(a.created_at)}</span></div>
                          {a.comment && <div className="mt-0.5 text-xs">{a.comment}</div>}
                        </div>
                      ))}
                    </div>
                  )}
                </Panel>
                {t.revealed && t.judge_result && (
                  <Panel title={<span>Judge result <Mono>{t.judge_result.evaluator}</Mono></span>}>
                    <JudgeEvidence status={t.judge_result.status} reason={t.judge_result.reason} evidence={t.judge_result.evidence} />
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


/** A call's arguments, or what the agent's telemetry said instead: an agent that keeps values out
 * of its spans (ACSP) leaves `{}`, which is not "called with no arguments". */
/** What a tool or a search gave the agent: the evidence a judge is shown too. Long texts open on a click. */
function Found({ text }: { text: unknown }) {
  const said = typeof text === "string" ? text : JSON.stringify(text);
  if (said.length <= 300) return <div className="break-words whitespace-pre-wrap text-muted">{said}</div>;
  return (
    <details>
      <summary className="cursor-pointer break-words text-muted hover:text-fg">{said.slice(0, 200)}… <span className="text-faint">{said.length.toLocaleString("en-US")} characters</span></summary>
      <div className="mt-1 max-h-80 overflow-auto break-words whitespace-pre-wrap">{said}</div>
    </details>
  );
}

function Search({ s }: { s: any }) {
  return (
    <li className="min-w-0">
      <div><span className="mono">{s.name}</span>{s.query != null && <span className="text-muted"> searched for “{String(s.query)}”</span>}</div>
      {s.documents == null ? <div className="italic text-faint">The trace does not say what it found.</div>
        : s.documents.length === 0 ? <div className="text-muted">{s.failed ? "The search failed." : "Nothing found."}</div>
        : (
          <ul className="mt-1 space-y-1.5 border-l border-line pl-2.5">{s.documents.map((d: any, i: number) => (
            <li key={i} className="min-w-0">
              {d.id != null && <span className="mono text-faint">{String(d.id)} </span>}
              {d.metadata != null && <span className="mono break-words text-faint">{typeof d.metadata === "string" ? d.metadata : JSON.stringify(d.metadata)}</span>}
              {"content" in d ? <Found text={d.content} /> : <div className="italic text-faint">The trace names it and does not say what is in it.</div>}
            </li>
          ))}</ul>
        )}
    </li>
  );
}

function ToolArgs({ call }: { call: any }) {
  if (call.arguments_recorded === false) {
    const parts = [
      call.argument_keys?.length ? `takes ${call.argument_keys.join(", ")}` : null,
      call.result_fields?.length ? `returns ${call.result_fields.join(", ")}` : null,
    ].filter((s): s is string => Boolean(s));
    return (
      <div className="text-faint" title="The agent does not export argument or result values in its telemetry">
        <div className="italic">values not exported</div>
        {parts.map((s) => <div key={s} className="mono break-words">{s}</div>)}
      </div>
    );
  }
  const text = JSON.stringify(call.arguments);
  return <div className="mono truncate text-faint" title={text}>{text}</div>;
}
