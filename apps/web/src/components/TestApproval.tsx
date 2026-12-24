import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, post } from "../lib/api";
import { ago } from "../lib/format";
import { testChanges } from "../lib/policyDiff";
import { ApprovalBadge } from "./PolicyApproval";
import { Button, confirmAction, ErrorState, Query, Textarea } from "./ui";

/** The page where a release's tests, or a judge that graded them, are read. */
export const testHref = (t: any) =>
  t.kind === "suite" ? `/suites?review=${t.id}` : t.kind === "judge" ? (t.id ? `/judges/${t.id}?version=${t.version_id}` : "/judges") : `/datasets/${t.id}`;

/** Whether a reviewer read what a suite runs or what a dataset version holds, what is new since then, and
 *  the buttons to approve it or take an approval back (ADR-0036). `path` is `/test-suites/{id}` or
 *  `/dataset-versions/{id}`, or `/judge-versions/{id}` for an LLM judge. */
export function TestApproval({ path }: { path: string }) {
  const q = useQuery({ queryKey: ["test-approval", path], queryFn: () => api(`${path}/approval`) });
  return <Query q={q}>{(s: any) => <State key={s.digest} path={path} state={s} />}</Query>;
}

function State({ path, state: s }: { path: string; state: any }) {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const suite = s.kind === "suite", judge = s.kind === "judge";
  const what = suite ? "this suite" : `version ${s.version}`;
  const decide = useMutation({
    meta: { success: (d: any) => (!d.approval ? "Approval withdrawn" : d.kind === "judge" ? "Judge version approved" : "Tests approved") },
    mutationFn: ({ verdict, digest }: { verdict: "approve" | "withdraw"; digest: string }) =>
      post(`${path}/approval`, { verdict, comment, ...(suite ? { digest } : {}) }),
    onSuccess: () => {
      setComment("");
      for (const key of ["test-approval", "suites", "dataset", "judge", "judges", "release"]) qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const withdraw = async (digest: string) => {
    if (await confirmAction({ title: "Withdraw the approval?", body: `Environments that ask for approved tests refuse the next deployment of a release decided on ${judge ? "its verdicts" : "these tests"}. What runs now keeps running.`, confirmLabel: "Withdraw" })) decide.mutate({ verdict: "withdraw", digest });
  };
  const reviewer = !!me.data && ["reviewer", "admin"].includes(me.data.role);
  const author = !!me.data && s.authors.includes(me.data.email);
  const n = s.changes;
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <span className="font-medium">{judge ? `Version ${s.version}` : <>{s.count} {suite ? (s.count === 1 ? "scenario" : "scenarios") : s.count === 1 ? "item" : "items"}</>}</span>
        <ApprovalBadge approval={s.approval} />
      </div>
      {s.approval ? (
        <>
          <div>
            <div className="break-words">{s.approval.reviewer} read {what} <span className="whitespace-nowrap text-faint">· {ago(s.approval.at)}</span></div>
            {s.approval.comment && <div className="mt-0.5 break-words text-muted">{s.approval.comment}</div>}
          </div>
          {reviewer && <Button size="sm" onClick={() => withdraw(s.digest)} disabled={decide.isPending}>Withdraw approval</Button>}
        </>
      ) : (
        <>
          <p className="text-muted">No reviewer has approved {suite ? "what this suite runs now" : what}. An environment that asks for approved tests refuses releases {judge ? "that it graded" : "decided on it"}.</p>
          {s.base ? (
            <div className="space-y-2">
              <div className="text-[12.5px] font-medium">New since {s.base.reviewer} read {suite ? "it" : `version ${s.base.version}`} <span className="font-normal whitespace-nowrap text-faint">· {ago(s.base.at)}</span></div>
              <Group title="Changed" n={n.changed.length}>{n.changed.map((c: any) => <Changed key={c.key} c={c} />)}</Group>
              <Group title="Added" n={n.added.length}>{n.added.map((c: any) => <li key={c.key}><Name c={c} /></li>)}</Group>
              <Group title="Taken out" n={n.removed.length}>{n.removed.map((c: any) => <li key={c.key}><Name c={c} /></li>)}</Group>
              {suite && reviewer && <Button size="sm" onClick={() => withdraw(s.base.digest)} disabled={decide.isPending}>Withdraw that approval</Button>}
            </div>
          ) : <p className="text-muted">Nobody has read {suite ? "it" : "a version of it"} yet, so all of it is new.</p>}
          {!me.data ? null : author ? (
            <p className="rounded-md border border-line bg-subtle/50 px-3 py-2 text-[12.5px] text-muted">You wrote or chose some of what is new, so another person with the reviewer role has to approve it.</p>
          ) : !reviewer ? (
            <p className="text-xs text-faint">Someone with the reviewer role who wrote none of what is new can approve it.</p>
          ) : (
            <div className="space-y-2">
              <Textarea rows={2} aria-label="Approval comment" placeholder="Comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} />
              <Button variant="primary" onClick={() => decide.mutate({ verdict: "approve", digest: s.digest })} disabled={decide.isPending || !s.count}>Approve {suite ? "these scenarios" : what}</Button>
              <p className="text-xs text-faint">{suite ? "The approval is for these scenarios as they are now. When one is edited, added or taken out, it is asked for again." : "The approval is for this version only. The next version needs its own."}</p>
            </div>
          )}
        </>
      )}
      {decide.error && <ErrorState error={decide.error} />}
    </div>
  );
}

function Group({ title, n, children }: { title: string; n: number; children: ReactNode }) {
  if (!n) return null;
  return (
    <div>
      <div className="text-[12px] text-muted">{title} ({n})</div>
      <ul className="mt-1 max-h-96 space-y-2 overflow-auto rounded-md border border-line bg-subtle/45 px-3 py-2 text-[12px]" tabIndex={0} aria-label={`${title} tests`}>{children}</ul>
    </div>
  );
}

function Name({ c }: { c: any }) {
  return c.id ? <Link className="mono break-all text-info hover:underline" to={`/scenarios/${c.id}`}>{c.key}</Link> : <span className="mono break-all">{c.key}</span>;
}

function Changed({ c }: { c: any }) {
  const lines = c.before && c.after ? testChanges(c.before, c.after) : null;
  return (
    <li className="min-w-0">
      <Name c={c} />{c.from && <span className="text-faint"> v{c.from} → v{c.to}</span>}
      {lines === null ? <div className="text-muted">Too many changed tests to show the text of each. Open it to compare.</div> : (
        <ul className="mt-1 space-y-1 border-l border-line pl-2.5">
          {lines.map((l, i) => (
            <li key={i} className="min-w-0">
              <span className="mono">{l.path}</span>
              {l.before !== undefined && <div className="mono [overflow-wrap:anywhere] text-muted"><span className="text-fail">removed</span> {l.before}</div>}
              {l.after !== undefined && <div className="mono [overflow-wrap:anywhere]"><span className="text-pass">added</span> {l.after}</div>}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
