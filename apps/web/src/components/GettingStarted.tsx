import { useQuery } from "@tanstack/react-query";
import { CheckCircleIcon as CheckCircle, CircleIcon as Circle, XIcon as X } from "@phosphor-icons/react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { cx } from "./ui";

/**
 * First-run checklist: the four steps from an empty workspace to a release decision.
 * Each step is done when the workspace really contains that thing (counts from GET /workspace),
 * so the list reflects the data, not clicks. It hides itself once every step is done,
 * and can be dismissed per workspace in this browser.
 */
const STEPS = [
  { key: "agents", title: "Register an agent", body: "Tell the platform how to reach the agent you want to test.", to: "/agents", cta: "Go to agents" },
  { key: "test_suites", title: "Write test scenarios", body: "Describe situations and what the agent should do, then group them into a suite.", to: "/suites", cta: "Go to test suites" },
  { key: "evaluation_runs", title: "Run an evaluation", body: "Test one agent version against a suite and see what passes and fails.", to: "/runs", cta: "Go to evaluation runs" },
  { key: "releases", title: "Create a release", body: "Check a tested version against your release rules to decide whether it can ship.", to: "/releases", cta: "Go to releases" },
] as const;

export function GettingStarted() {
  const ws = useQuery({ queryKey: ["workspace"], queryFn: () => api("/workspace") });
  const storageKey = ws.data ? `agentrel.getting-started.dismissed.${ws.data.id}` : null;
  const [dismissed, setDismissed] = useState(false);
  if (!ws.data || dismissed || (storageKey && localStorage.getItem(storageKey))) return null;

  const usage = ws.data.usage ?? {};
  const done = STEPS.map((s) => (usage[s.key] ?? 0) > 0);
  const completed = done.filter(Boolean).length;
  if (completed === STEPS.length) return null;
  const next = done.indexOf(false);

  return (
    <section aria-labelledby="getting-started" className="overflow-hidden rounded-xl border border-line bg-panel shadow-[var(--shadow-card)]">
      <header className="flex items-start justify-between gap-3 border-b border-line px-4 py-3.5">
        <div>
          <h2 id="getting-started" className="text-[14px] font-semibold tracking-tight">Get started</h2>
          <p className="mt-0.5 text-[12.5px] text-muted">
            {completed} of {STEPS.length} done. Finish these to get your first release decision.
          </p>
        </div>
        <button
          onClick={() => { if (storageKey) localStorage.setItem(storageKey, "1"); setDismissed(true); }}
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fg"
          aria-label="Hide getting started"
          title="Hide"
        >
          <X size={14} />
        </button>
      </header>
      <div className="h-1 bg-subtle" aria-hidden>
        <div className="h-full bg-pass transition-[width] duration-300" style={{ width: `${(completed / STEPS.length) * 100}%` }} />
      </div>
      <ol className="grid grid-cols-1 divide-y divide-line md:grid-cols-4 md:divide-x md:divide-y-0">
        {STEPS.map((s, i) => {
          const isDone = done[i];
          const isNext = i === next;
          return (
            <li key={s.key} className={cx("flex gap-3 px-4 py-3.5", isNext && "bg-subtle/50")}>
              {isDone ? (
                <CheckCircle size={18} weight="fill" className="mt-px shrink-0 text-pass" aria-label="Done" />
              ) : (
                <Circle size={18} className={cx("mt-px shrink-0", isNext ? "text-fg" : "text-faint")} aria-label="Not done" />
              )}
              <div className="min-w-0">
                <div className={cx("text-[13px] font-medium", isDone && "text-muted line-through decoration-faint")}>{s.title}</div>
                {!isDone && <p className="mt-0.5 text-[12px] leading-relaxed text-muted">{s.body}</p>}
                {isNext && (
                  <Link to={s.to} className="mt-2 inline-flex h-7 items-center rounded-lg border border-brand bg-brand px-2.5 text-[12px] font-medium text-brand-fg hover:opacity-90">
                    {s.cta}
                  </Link>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
