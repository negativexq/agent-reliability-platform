/** A call the gateway sent upstream without seeing an answer (it timed out, or stopped mid-call), or whose answer
 * does not show that the work is done (accepted with 202, or empty), and what the system of record later said became of it, if it has said (ADR-0021: reconcile receipts). */
export function UnknownOutcome({ reconciled, halfDone = false, accepted = false, className = "" }: { reconciled?: string | null; halfDone?: boolean; accepted?: boolean; className?: string }) {
  const seen = accepted ? "The tool answered this call, and its answer does not show that the work is done." : "The gateway never saw this call's answer (it timed out or stopped mid-call).";
  if (reconciled === "committed")
    return <span className={`text-pass ${className}`} title={`${seen} Afterwards the system of record, or the tool itself for work it had started, showed that the call took effect (signed reconcile receipt).`}>took effect (reconciled)</span>;
  if (reconciled === "not_committed" && halfDone)
    return <span className={`text-warn ${className}`} title="The change is in the tool's own record, or the tool said that it made it, and the system of record that decides shows that the work was not done (signed reconcile receipt). The two do not agree now, and a person has to put that right.">half done (reconciled)</span>;
  if (reconciled === "not_committed")
    return <span className={`text-muted ${className}`} title={`${seen} Afterwards the system of record, or the tool itself for work it had started, showed that the work was not done (signed reconcile receipt). If the tool had answered, it may have changed something else.`}>not done (reconciled)</span>;
  if (accepted)
    return <span className={`text-warn ${className}`} title={`${seen} The gateway asks the system of record until it says that the work is done or has failed, when its route has a reconcile lookup with a status; otherwise check by hand.`}>answered, not shown to be done</span>;
  return <span className={`text-warn ${className}`} title="The gateway sent this call upstream and never saw an answer (the tool timed out, or the gateway stopped and signed the receipt when it started again): whether the call took effect is not known yet. The gateway looks it up in the system of record when its route has a reconcile lookup; otherwise check by hand.">outcome unknown</span>;
}

/** A call the tool answered with a question to the user (ADR-0069). Nothing was done with it: the answer comes with another call. */
export function AskedFirst({ className = "" }: { className?: string }) {
  return <span className={`text-muted ${className}`} title="The tool answered this call with a question to the user and did nothing yet. The answer comes with another call, which is decided anew and has its own receipt.">asked first, nothing done yet</span>;
}

const OUTCOME_TEXT: Record<string, string> = { committed: "took effect", not_committed: "not done", no_longer: "no longer so" };

/** A reconcile receipt itself: the outcome it names for an earlier call. */
export function ReconcileOutcome({ outcome, halfDone = false }: { outcome?: string; halfDone?: boolean }) {
  if (halfDone) return <span className="text-warn">half done</span>;
  return <span className={outcome === "committed" ? "text-pass" : outcome === "no_longer" ? "text-warn" : "text-muted"}>{OUTCOME_TEXT[outcome ?? ""] ?? outcome}</span>;
}
