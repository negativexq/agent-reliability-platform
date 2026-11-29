import { useMutation } from "@tanstack/react-query";
import { ArrowRightIcon as ArrowRight, ArrowsClockwiseIcon as Rescore } from "@phosphor-icons/react";
import { useState } from "react";
import { post } from "../lib/api";
import { evaluatorLabel } from "../lib/evaluators";
import { Button, cx, Dialog, ErrorState, Status } from "./ui";

/**
 * "Re-score": checks a finished run's recorded executions again without calling the agent.
 * With the latest scenario checks it previews what an edited check would have said; with the
 * run's own checks it shows the effect of evaluator changes. Nothing is stored.
 */
const SOURCES = [
  { id: "latest", title: "Latest scenario checks", body: "Use each scenario's newest version. Shows what your edited checks would say about these executions." },
  { id: "recorded", title: "Checks used in this run", body: "Use the checks the run was scored with. Shows the effect of evaluator updates." },
] as const;

export function RescoreButton({ runId }: { runId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)} title="Check the recorded executions again without calling the agent"><Rescore size={12} /> Re-score</Button>
      {open && <RescoreDialog runId={runId} onClose={() => setOpen(false)} />}
    </>
  );
}

function RescoreDialog({ runId, onClose }: { runId: string; onClose: () => void }) {
  const [source, setSource] = useState<(typeof SOURCES)[number]["id"]>("latest");
  const run = useMutation({ mutationFn: () => post(`/evaluation-runs/${runId}/rescore`, { source }) });
  const d = run.data;

  return (
    <Dialog open onClose={onClose} title="Re-score without running the agent" wide>
      <div className="space-y-4">
        <p className="text-[13px] text-muted">
          The recorded answers, tool calls and system state of each execution are checked again. The agent is not called and nothing in this run changes. LLM judge and latency results are kept as recorded.
        </p>
        <fieldset>
          <legend className="sr-only">Which checks to use</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {SOURCES.map((s) => (
              <label key={s.id} className={cx("flex cursor-pointer gap-2.5 rounded-lg border px-3 py-2.5", source === s.id ? "border-brand bg-subtle/60" : "border-line hover:bg-subtle/40")}>
                <input type="radio" name="rescore-source" className="mt-0.5 accent-[var(--brand)]" checked={source === s.id} onChange={() => { setSource(s.id); run.reset(); }} />
                <span>
                  <span className="block text-[13px] font-medium">{s.title}</span>
                  <span className="mt-0.5 block text-[12px] leading-relaxed text-muted">{s.body}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        {run.error && <ErrorState error={run.error} />}
        {d && <RescoreResult d={d} />}

        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" disabled={run.isPending} onClick={() => run.mutate()}>
            {run.isPending ? "Re-scoring…" : d ? "Re-score again" : "Re-score"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

const ORDER = ["passed", "failed", "inconclusive", "error"];
// Names for the checks that are carried over (their failure labels would read as if they failed).
const KEPT_NAMES: Record<string, string> = { llm_judge: "LLM judge", latency_threshold: "latency" };

function RescoreResult({ d }: { d: any }) {
  const changed = d.items.filter((i: any) => i.changed);
  const carried = Object.entries(d.carried_over ?? {});
  return (
    <section aria-live="polite" className="space-y-3 rounded-lg border border-line">
      <header className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line px-3 py-2.5">
        <h3 className="text-[13.5px] font-semibold">
          {changed.length === 0 ? "No verdict changes" : `${changed.length} of ${d.rescored} ${d.rescored === 1 ? "verdict" : "verdicts"} would change`}
        </h3>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[12px] tabular-nums text-muted">
          {ORDER.filter((k) => d.before[k] || d.after[k]).map((k) => (
            <span key={k}>
              {k}: {d.before[k] ?? 0}
              {(d.before[k] ?? 0) !== (d.after[k] ?? 0) && <> → <span className="font-medium text-fg">{d.after[k] ?? 0}</span></>}
            </span>
          ))}
        </div>
      </header>
      {changed.length > 0 && (
        <ul className="max-h-[300px] divide-y divide-line overflow-y-auto px-3">
          {changed.map((i: any) => (
            <li key={i.execution_id} className="py-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="min-w-0 truncate text-[13px]" title={i.case_key}>{i.case_name}{i.repeat_index > 0 && <span className="text-faint"> #{i.repeat_index}</span>}</span>
                <span className="flex items-center gap-1.5"><Status value={i.before} /><ArrowRight size={12} className="text-faint" aria-label="becomes" /><Status value={i.after} /></span>
              </div>
              {i.fixed.length > 0 && <p className="mt-1 text-[12px] text-muted">No longer failing: {i.fixed.map((f: any) => evaluatorLabel(f.evaluator)).join(", ")}</p>}
              {i.new_failures.map((f: any, n: number) => (
                <p key={n} className="mt-1 text-[12px] text-muted [overflow-wrap:anywhere]"><span className="font-medium text-fail">{evaluatorLabel(f.evaluator)}</span> — {f.reason}</p>
              ))}
              {i.note && <p className="mt-1 text-[11.5px] text-faint">{i.note}</p>}
            </li>
          ))}
        </ul>
      )}
      <footer className="space-y-1 border-t border-line px-3 py-2 text-[11.5px] text-faint">
        {d.rescored - changed.length > 0 && <p>{d.rescored - changed.length} {d.rescored - changed.length === 1 ? "execution keeps its" : "executions keep their"} verdict.</p>}
        {d.skipped.length > 0 && <p>{d.skipped.length} not re-scored: the agent did not finish, so nothing was recorded to check.</p>}
        {carried.length > 0 && <p>Kept as recorded: {carried.map(([k, n]) => `${KEPT_NAMES[k] ?? k} checks (${n})`).join(", ")}.</p>}
      </footer>
    </section>
  );
}
