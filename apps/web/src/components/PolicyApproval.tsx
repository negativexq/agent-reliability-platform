import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, post } from "../lib/api";
import { ago } from "../lib/format";
import { definitionChanges } from "../lib/policyDiff";
import { Badge, Button, confirmAction, ErrorState, Panel, Textarea } from "./ui";

export function ApprovalBadge({ approval }: { approval: any }) {
  return approval ? <Badge tone="pass">approved</Badge> : <Badge>not approved</Badge>;
}

/** Whether a reviewer read this version, what changed since the last one that was read, and the
 *  buttons to approve it or take an approval back (ADR-0035). */
export function PolicyApproval({ version, versions }: { version: any; versions: any[] }) {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), staleTime: 60_000 });
  const qc = useQueryClient();
  const [comment, setComment] = useState("");
  const decide = useMutation({
    meta: { success: (d: any) => (d.approval ? "Policy version approved" : "Approval withdrawn") },
    mutationFn: (verdict: "approve" | "withdraw") => post(`/policy-versions/${version.id}/approval`, { verdict, comment }),
    onSuccess: () => {
      setComment("");
      for (const key of ["policy", "policies", "release"]) qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const withdraw = async () => {
    if (await confirmAction({ title: `Withdraw the approval of version ${version.version}?`, body: "Environments that ask for an approved policy refuse the next deployment of a release decided under it. What runs now keeps running.", confirmLabel: "Withdraw" })) decide.mutate("withdraw");
  };
  const a = version.approval;
  const reviewer = !!me.data && ["reviewer", "admin"].includes(me.data.role);
  const author = me.data?.email === version.created_by;
  const base = versions.filter((v) => v.approval && v.version < version.version).sort((x, y) => y.version - x.version)[0];
  const changes = base ? definitionChanges(base.definition, version.definition) : [];
  return (
    <Panel title="Approval" actions={<ApprovalBadge approval={a} />}>
      {a ? (
        <div className="space-y-3">
          <div>
            <div className="break-words">{a.reviewer} read version {version.version} <span className="whitespace-nowrap text-faint">· {ago(a.at)}</span></div>
            {a.comment && <div className="mt-0.5 break-words text-muted">{a.comment}</div>}
          </div>
          {reviewer && <Button size="sm" onClick={withdraw} disabled={decide.isPending}>Withdraw approval</Button>}
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-muted">No reviewer has approved version {version.version}. An environment that asks for an approved policy refuses releases decided under it.</p>
          {base && (
            <div>
              <div className="text-[12.5px] font-medium">Changed since version {base.version}, the last approved one</div>
              {changes.length === 0 ? <p className="mt-1 text-muted">Nothing: the rules are the same.</p> : (
                <ul className="mt-1.5 max-h-72 space-y-1.5 overflow-auto rounded-md border border-line bg-subtle/45 px-3 py-2 text-[12px]" tabIndex={0} aria-label={`Changes since version ${base.version}`}>
                  {changes.map((c) => (
                    <li key={c.path} className="min-w-0">
                      <div className="mono break-all">{c.path}</div>
                      <div className="mono break-all text-muted">{c.before ?? "not set"} → <span className="text-fg">{c.after ?? "removed"}</span></div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {!me.data ? null : author ? (
            <p className="rounded-md border border-line bg-subtle/50 px-3 py-2 text-[12.5px] text-muted">You wrote this version, so another person with the reviewer role has to approve it.</p>
          ) : !reviewer ? (
            <p className="text-xs text-faint">Someone with the reviewer role who did not write it can approve it.</p>
          ) : (
            <div className="space-y-2">
              <Textarea rows={2} aria-label="Approval comment" placeholder="Comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} />
              <Button variant="primary" onClick={() => decide.mutate("approve")} disabled={decide.isPending}>Approve version {version.version}</Button>
              <p className="text-xs text-faint">The approval is for this version only. The next version needs its own.</p>
            </div>
          )}
        </div>
      )}
      {decide.error && <div className="mt-3"><ErrorState error={decide.error} /></div>}
    </Panel>
  );
}
