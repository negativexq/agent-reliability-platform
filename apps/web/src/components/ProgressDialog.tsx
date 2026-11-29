import { CheckIcon as Check, CircleNotchIcon as Spinner, ExclamationMarkIcon as Bang, XIcon as Cross } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Button, cx, Dialog } from "./ui";

export type Phase = "running" | "success" | "warning" | "failure";
export type StepState = "pending" | "active" | "done" | "fail" | "skip";
export type Step = { label: ReactNode; detail?: ReactNode; state: StepState };

const EMBLEM: Record<Phase, string> = {
  running: "bg-brand-soft/40 text-brand dark:bg-brand-soft/50",
  success: "bg-pass text-white",
  warning: "bg-warn text-white",
  failure: "bg-fail text-white",
};

/** Big status mark: a spinning ring while running, then an animated check, "!" or cross. */
function Emblem({ phase }: { phase: Phase }) {
  return (
    <div className="relative grid h-16 w-16 place-items-center" aria-hidden>
      {phase === "running" && <span className="absolute inset-0 animate-spin rounded-full border-[3px] border-brand/15 border-t-brand" />}
      {phase !== "running" && <span className={cx("emblem-burst absolute inset-0 rounded-full", phase === "success" ? "text-pass" : phase === "warning" ? "text-warn" : "text-fail")} />}
      <span key={phase} className={cx("grid h-12 w-12 place-items-center rounded-full", EMBLEM[phase], phase === "running" ? "emblem-breathe" : phase === "failure" ? "emblem-pop emblem-shake" : "emblem-pop")}>
        {phase === "running" && <span className="h-2.5 w-2.5 rounded-full bg-brand" />}
        {phase === "success" && (
          <svg viewBox="0 0 24 24" className="h-7 w-7" fill="none" stroke="currentColor" strokeWidth={3} strokeLinecap="round" strokeLinejoin="round">
            <path className="check-draw" d="M5 12.5l4.5 4.5L19 7.5" />
          </svg>
        )}
        {phase === "warning" && <Bang size={24} weight="bold" />}
        {phase === "failure" && <Cross size={24} weight="bold" />}
      </span>
    </div>
  );
}

function StepIcon({ state }: { state: StepState }) {
  if (state === "active") return <Spinner size={14} className="animate-spin text-brand" />;
  if (state === "done") return <span className="step-pop grid h-4 w-4 place-items-center rounded-full bg-pass text-white"><Check size={10} weight="bold" /></span>;
  if (state === "fail") return <span className="step-pop grid h-4 w-4 place-items-center rounded-full bg-fail text-white"><Cross size={10} weight="bold" /></span>;
  if (state === "skip") return <span className="grid h-4 w-4 place-items-center"><span className="h-px w-2.5 bg-faint" /></span>;
  return <span className="grid h-4 w-4 place-items-center"><span className="h-2 w-2 rounded-full border border-line-strong" /></span>;
}

/**
 * Centered progress modal for actions that take a moment: shows what was started, the steps
 * as they complete, and an animated result (success / warning / failure) with details.
 */
export function ProgressDialog({
  open, onClose, title, phase, headline, subline, steps, children, actions,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  phase: Phase;
  headline: ReactNode;
  subline?: ReactNode;
  steps: Step[];
  children?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <Dialog open={open} onClose={onClose} title={title}>
      <div className="flex flex-col items-center px-2 pt-2 text-center" aria-live="polite">
        <Emblem phase={phase} />
        <div key={String(phase)} className="animate-fade mt-4">
          <div className={cx("text-[18px] leading-7 font-semibold tracking-tight", phase === "success" && "text-pass", phase === "warning" && "text-warn", phase === "failure" && "text-fail")}>{headline}</div>
          {subline && <div className="mt-1 max-w-sm text-[13px] text-muted">{subline}</div>}
        </div>
      </div>
      <ol className="mt-5 space-y-0.5 rounded-lg border border-line bg-subtle/40 p-2">
        {steps.map((s, i) => (
          <li key={i} className={cx("flex items-start gap-2.5 rounded-md px-2 py-1.5 text-[13px] transition-colors", s.state === "active" && "bg-panel")}>
            <span className="mt-0.5"><StepIcon state={s.state} /></span>
            <div className="min-w-0 flex-1 text-left">
              <div className={cx(s.state === "pending" || s.state === "skip" ? "text-faint" : s.state === "fail" ? "font-medium text-fail" : "text-fg")}>{s.label}</div>
              {s.detail && <div className="mt-0.5 text-[12px] break-words text-muted">{s.detail}</div>}
            </div>
          </li>
        ))}
      </ol>
      {children && <div className="mt-4">{children}</div>}
      <div className="mt-5 flex justify-end gap-2">
        {actions}
        <Button variant={phase === "running" ? "default" : "primary"} onClick={onClose}>{phase === "running" ? "Run in background" : "Done"}</Button>
      </div>
    </Dialog>
  );
}
