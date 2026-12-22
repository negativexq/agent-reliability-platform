import { useMutation, useQuery } from "@tanstack/react-query";
import { SealCheckIcon as SealCheck, SealQuestionIcon as SealQuestion, SealWarningIcon as SealWarning } from "@phosphor-icons/react";
import { api } from "../lib/api";
import { ago, dt, LOCALE } from "../lib/format";
import { Button, cx, ErrorState } from "./ui";

const n = (v: number) => v.toLocaleString(LOCALE);

const VERDICT = {
  intact: { icon: SealCheck, tone: "text-pass", title: (r: any) => `Checked ${n(r.entries)} entries: nothing was changed` },
  empty: { icon: SealQuestion, tone: "text-warn", title: () => "No entries to check: a log that was deleted whole looks the same" },
  incomplete: { icon: SealQuestion, tone: "text-warn", title: () => "Not fully checked" },
  broken: { icon: SealWarning, tone: "text-fail", title: (r: any) => `The log was changed: ${n(r.problem_count)} ${r.problem_count === 1 ? "problem" : "problems"}` },
} as const;

/** The audit log's hash chain (ADR-0033): how far it goes, up to where it is signed, and a check on demand. */
export function AuditChain() {
  const state = useQuery({ queryKey: ["audit-chain"], queryFn: () => api("/audit-chain") });
  const check = useMutation({ mutationFn: () => api("/audit-chain/verify") });
  const s: any = state.data;
  const r: any = check.data;
  const verdict = r && VERDICT[r.status as keyof typeof VERDICT];
  const Icon = verdict?.icon ?? SealCheck;
  const signed = r ? r.signed_seq : s?.checkpoint?.seq;
  return (
    <section aria-label="Integrity of the audit log" className="mb-4 rounded-xl border border-line bg-panel px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <Icon size={22} weight={verdict ? "fill" : "regular"} className={cx("shrink-0", verdict?.tone ?? "text-faint")} aria-hidden />
        <div className="min-h-10 min-w-0 flex-1 basis-56" aria-live="polite">
          <p className="text-[13px] font-medium">{verdict ? verdict.title(r) : s ? `${n(s.entries)} entries, each bound to the one before it` : " "}</p>
          <p className="text-[12px] text-muted">
            {!s ? " " : signed ? <span title={dt(r?.signed_at ?? s.checkpoint?.created_at)}>Signed up to entry {n(signed)}, {ago(r?.signed_at ?? s.checkpoint?.created_at)}</span>
              : s.signing ? "Not signed yet: the worker signs it once an hour"
                : "Not signed: until AGENTREL_ATTESTATION_KEY is set, someone who rewrites the whole log goes unnoticed"}
          </p>
        </div>
        <Button onClick={() => check.mutate()} disabled={check.isPending || !s}>{check.isPending ? "Checking…" : r ? "Check again" : "Check the log"}</Button>
      </div>
      {check.error && <div className="mt-3"><ErrorState error={check.error} /></div>}
      {state.error && <div className="mt-3"><ErrorState error={state.error} /></div>}
      {r?.unknown_keys?.length > 0 && (
        <p className="mt-3 border-t border-line pt-3 text-[12.5px] text-muted">Some signatures are from <span className="mono">{r.unknown_keys.join(", ")}</span>, a key this platform no longer lists. Add its public key to <span className="mono [overflow-wrap:anywhere]">AGENTREL_ATTESTATION_RETIRED_KEYS</span> to check them.</p>
      )}
      {r?.problems?.length > 0 && (
        <div className="mt-3 border-t border-line pt-3">
          <ul className="max-h-60 space-y-1 overflow-y-auto text-[12.5px]">
            {r.problems.map((p: any, i: number) => <li key={i} className="[overflow-wrap:anywhere]">{p.message.charAt(0).toUpperCase() + p.message.slice(1)}</li>)}
            {r.problem_count > r.problems.length && <li className="text-muted">and {n(r.problem_count - r.problems.length)} more</li>}
          </ul>
          <p className="mt-2 text-[12px] text-muted">Someone changed the database directly. Compare with a backup, and check with a checkpoint you kept elsewhere: <span className="mono [overflow-wrap:anywhere]">agentrel audit verify --checkpoint</span></p>
        </div>
      )}
    </section>
  );
}
