import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { Badge, cx, Panel, Query } from "./ui";

/**
 * Tool behaviour vs the baseline run (OWASP ASI10): tools the candidate started or stopped using,
 * calls that grew, and new refusals, on the scenarios both runs share. Informational: it does not
 * change the release decision, it shows what to look at.
 */
const CHANGE: Record<string, { label: string; tone: "fail" | "warn" | "neutral" | "info" }> = {
  new: { label: "new tool", tone: "fail" },
  gone: { label: "no longer used", tone: "fail" },
  more: { label: "more calls", tone: "warn" },
  fewer: { label: "fewer calls", tone: "info" },
  same: { label: "unchanged", tone: "neutral" },
};

export function ToolDrift({ releaseId, hasBaseline }: { releaseId: string; hasBaseline: boolean }) {
  const q = useQuery({ queryKey: ["tool-drift", releaseId], queryFn: () => api(`/releases/${releaseId}/tool-drift`), enabled: hasBaseline });
  if (!hasBaseline) {
    return (
      <Panel title="Tool behaviour vs baseline">
        <p className="text-[13px] text-muted">Add a baseline run to this release to see which tools the candidate started or stopped using.</p>
      </Panel>
    );
  }
  return (
    <Query q={q}>
      {(d: any) => {
        const changed = d.tools.filter((t: any) => t.change !== "same" || t.refusals_up);
        return (
          <Panel
            pad={false}
            title="Tool behaviour vs baseline"
            description={`${d.compared_cases} shared scenarios · ${d.executions?.candidate ?? 0} candidate and ${d.executions?.baseline ?? 0} baseline executions`}
          >
            {d.flags.length > 0 ? (
              <ul className="space-y-1 border-b border-line bg-warn/5 px-4 py-2.5 text-[12.5px]">
                {d.flags.map((f: string) => <li key={f} className="mono [overflow-wrap:anywhere]">{f}</li>)}
              </ul>
            ) : (
              <p className="border-b border-line px-4 py-2.5 text-[12.5px] text-muted">The candidate uses the same tools as the baseline, about as often.</p>
            )}
            <table className="w-full text-[12.5px]">
              <thead className="text-left text-[11.5px] text-faint">
                <tr><th className="px-4 py-2 font-medium">Tool</th><th className="px-2 py-2 font-medium">Change</th><th className="px-2 py-2 text-right font-medium">Calls per execution</th><th className="px-4 py-2 text-right font-medium">Refused</th></tr>
              </thead>
              <tbody className="divide-y divide-line">
                {(changed.length ? changed : d.tools).map((t: any) => {
                  const c = CHANGE[t.change] ?? CHANGE.same!;
                  return (
                    <tr key={t.tool}>
                      <td className="mono px-4 py-1.5">{t.tool}</td>
                      <td className="px-2 py-1.5"><Badge tone={c.tone}>{c.label}</Badge></td>
                      <td className="px-2 py-1.5 text-right tabular-nums text-muted">{t.baseline.calls_per_execution} → <span className="text-fg">{t.candidate.calls_per_execution}</span></td>
                      <td className={cx("px-4 py-1.5 text-right tabular-nums", t.refusals_up ? "text-fail" : "text-muted")}>{t.baseline.refused_per_execution} → {t.candidate.refused_per_execution}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {changed.length > 0 && changed.length < d.tools.length && (
              <p className="border-t border-line px-4 py-2 text-[11.5px] text-faint">{d.tools.length - changed.length} other tools are unchanged.</p>
            )}
          </Panel>
        );
      }}
    </Query>
  );
}
