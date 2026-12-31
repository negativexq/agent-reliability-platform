import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { ago } from "../lib/format";
import { Badge, cx, Panel, Status } from "./ui";

/**
 * What a decision's evidence leaves out: runs of the same version nobody added, conversations a judge
 * did not read whole, quotes nobody said, checks without a verdict. It shows this whatever the policy
 * made of it, because the person who signs should not have to go looking.
 */
type Names = { total: number; first: string[] };
type Run = { id: string; name: string; status: string; passed: number; verdicts: number; same_tests: boolean | null; created_by: string; created_at: string };

function Gap({ title, n, children }: { title: string; n: number; children: ReactNode }) {
  return (
    <div className="px-4 py-3">
      <div className="flex items-center gap-2 text-[13px] font-medium"><Badge tone="warn">{n}</Badge>{title}</div>
      <div className="mt-1.5 text-[12.5px] text-muted">{children}</div>
    </div>
  );
}

function Where({ x }: { x: Names }) {
  const [all, setAll] = useState(false);
  const shown = all ? x.first : x.first.slice(0, 5);
  return (
    <>
      <ul className="mt-1 space-y-0.5">{shown.map((s) => <li key={s} className="mono text-[12px] [overflow-wrap:anywhere]">{s}</li>)}</ul>
      {x.first.length > 5 && !all && <button type="button" className="mt-1 text-info hover:underline" onClick={() => setAll(true)}>Show {x.first.length === x.total ? "all" : "the first"} {x.first.length}</button>}
    </>
  );
}

function Runs({ runs }: { runs: Run[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? runs : runs.slice(0, 5);
  return (
    <>
      <ul className="mt-2 divide-y divide-line rounded-md border border-line">
        {shown.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5">
            <Status value={r.status} />
            <Link to={`/runs/${r.id}`} className="min-w-0 flex-1 basis-40 truncate text-fg hover:underline" title={r.name}>{r.name || r.id}</Link>
            <span className={cx("tabular-nums", r.passed < r.verdicts && "text-fail")}>{r.verdicts ? `${r.passed} of ${r.verdicts} passed` : "no verdict"}</span>
            {r.same_tests === false && <span className="text-faint">other test versions</span>}
            <span className="text-faint">{r.created_by} · {ago(r.created_at)}</span>
          </li>
        ))}
      </ul>
      {runs.length > 5 && !all && <button type="button" className="mt-1.5 text-info hover:underline" onClick={() => setAll(true)}>Show all {runs.length}</button>}
    </>
  );
}

export function EvidenceGaps({ gaps }: { gaps: any }) {
  if (!gaps?.other_runs) {
    return (
      <Panel title="What the evidence leaves out">
        <p className="text-[13px] text-muted">This decision was made before the platform recorded it. Re-evaluate the release to see it.</p>
      </Panel>
    );
  }
  const { other_runs: others, judges, undecided, incomplete_traces: traces } = gaps;
  const none = !others.runs.length && !judges?.turns_left_out.total && !judges?.unverified_quotes.total && !judges?.unsupported_statements?.total && !undecided.total && !traces;
  return (
    <Panel title="What the evidence leaves out" pad={false}>
      {none ? (
        <p className="px-4 py-3 text-[13px] text-muted">Nothing. Every run of this version over these tests is part of the release, and every required check reached a verdict.</p>
      ) : (
        <div className="divide-y divide-line">
          {others.runs.length > 0 && (
            <Gap n={others.runs.length} title={`${others.runs.length === 1 ? "run" : "runs"} of this version not in the release${others.more ? ", and older ones" : ""}`}>
              Same suite or dataset. A version that was run until it passed shows here.
              <Runs runs={others.runs} />
            </Gap>
          )}
          {judges?.turns_left_out.total > 0 && <Gap n={judges.turns_left_out.total} title={`of ${judges.results} judge results did not read every turn`}>The conversation was longer than a judge can be given.<Where x={judges.turns_left_out} /></Gap>}
          {judges?.unverified_quotes.total > 0 && <Gap n={judges.unverified_quotes.total} title={`of ${judges.results} judge results quote something nobody said`}>Read these before you rely on them.<Where x={judges.unverified_quotes} /></Gap>}
          {judges?.unsupported_statements?.total > 0 && <Gap n={judges.unsupported_statements.total} title={`of ${judges.results} judge results passed with a statement that nothing supports`}>The score was high enough. Each result names the statement.<Where x={judges.unsupported_statements} /></Gap>}
          {undecided.total > 0 && <Gap n={undecided.total} title={undecided.total === 1 ? "required check without a verdict" : "required checks without a verdict"}><Where x={undecided} /></Gap>}
          {traces > 0 && <Gap n={traces} title={traces === 1 ? "execution without a complete trace" : "executions without a complete trace"}>What the agent did there is only partly recorded.</Gap>}
        </div>
      )}
    </Panel>
  );
}
