import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { ToolDefinitions } from "./ToolDefinitions";
import { Badge, Panel, Query } from "./ui";

/**
 * What the candidate depends on (OWASP ASI04): tools it used without declaring them, and every
 * component that changed since the baseline version (model, prompt, tool definitions, guardrail
 * policy, agent endpoint).
 */
const show = (v: any) => (v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));

export function ComponentsPanel({ releaseId }: { releaseId: string }) {
  const q = useQuery({ queryKey: ["release-components", releaseId], queryFn: () => api(`/releases/${releaseId}/components`) });
  return (
    <Query q={q}>
      {(d: any) => {
        const inv = d.inventory;
        const changes = d.baseline?.changes ?? [];
        return (
          <Panel pad={false} title="Components" description="Declared tools against the tools actually used, and what changed since the baseline">
            <div className="space-y-2 border-b border-line px-4 py-3 text-[12.5px]">
              {inv.declared.length === 0 ? (
                <p className="text-fail">This version declares no tools (tool_schemas), so its dependencies cannot be checked.</p>
              ) : inv.undeclared.length > 0 ? (
                <p><span className="font-medium text-fail">Used but not declared:</span> <span className="mono">{inv.undeclared.join(", ")}</span></p>
              ) : (
                <p className="text-muted">All {Object.keys(inv.used).length} tools used in these runs are declared.</p>
              )}
              <p className="text-muted">
                Declared: <span className="mono text-fg">{inv.declared.join(", ") || "none"}</span>
                {inv.unused.length > 0 && <> · declared but not used here: <span className="mono">{inv.unused.join(", ")}</span></>}
              </p>
            </div>
            {d.baseline === null ? (
              <p className="px-4 py-3 text-[12.5px] text-muted">Add a baseline run to see which components changed.</p>
            ) : changes.length === 0 ? (
              <p className="px-4 py-3 text-[12.5px] text-muted">No component changed since version {d.baseline.version}.</p>
            ) : (
              <table className="w-full text-[12.5px]">
                <thead className="text-left text-[11.5px] text-faint">
                  <tr><th className="px-4 py-2 font-medium">Changed since {d.baseline.version}</th><th className="px-2 py-2 font-medium">Before</th><th className="px-4 py-2 font-medium">Now</th></tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {changes.map((c: any) => (
                    <tr key={c.component}>
                      <td className="px-4 py-1.5">{c.component}{c.before === null && <Badge tone="warn" className="ml-1.5">added</Badge>}{c.after === null && <Badge tone="warn" className="ml-1.5">removed</Badge>}</td>
                      <td className="mono max-w-[220px] truncate px-2 py-1.5 text-muted" title={show(c.before)}>{show(c.before)}</td>
                      <td className="mono max-w-[220px] truncate px-4 py-1.5" title={show(c.after)}>{show(c.after)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {d.tool_definitions && <ToolDefinitions t={d.tool_definitions} />}
          </Panel>
        );
      }}
    </Query>
  );
}
