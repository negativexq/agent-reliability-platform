/** A call the gateway sent upstream without seeing an answer (it timed out, or stopped mid-call), and what the system of record
 * later said became of it, if it has said (ADR-0021: reconcile receipts). */
export function UnknownOutcome({ reconciled, className = "" }: { reconciled?: string | null; className?: string }) {
  if (reconciled === "committed")
    return <span className={`text-pass ${className}`} title="The gateway never saw this call's answer (it timed out or stopped mid-call). Afterwards the system of record showed the call took effect (signed reconcile receipt).">took effect (reconciled)</span>;
  if (reconciled === "not_committed")
    return <span className={`text-muted ${className}`} title="The gateway never saw this call's answer (it timed out or stopped mid-call). Afterwards the system of record showed the call did not take effect (signed reconcile receipt).">no effect (reconciled)</span>;
  return <span className={`text-warn ${className}`} title="The gateway sent this call upstream and never saw an answer (the tool timed out, or the gateway stopped and signed the receipt when it started again): whether the call took effect is not known yet. The gateway looks it up in the system of record when its route has a reconcile lookup; otherwise check by hand.">outcome unknown</span>;
}

const OUTCOME_TEXT: Record<string, string> = { committed: "took effect", not_committed: "no effect" };

/** A reconcile receipt itself: the outcome it names for an earlier call. */
export function ReconcileOutcome({ outcome }: { outcome?: string }) {
  return <span className={outcome === "committed" ? "text-pass" : "text-muted"}>{OUTCOME_TEXT[outcome ?? ""] ?? outcome}</span>;
}
