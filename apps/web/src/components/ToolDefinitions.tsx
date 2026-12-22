import { Badge } from "./ui";

const PART: Record<string, string> = { description: "description", parameters: "parameters", other: "settings", added: "new tool", removed: "no longer offered" };

/** One definition of a tool, as the model read it. */
function Definition({ label, d, other }: { label: string; d: any; other?: any }) {
  if (!d) return null;
  const parameters = d.parameters && (!other || d.parameters !== other.parameters);
  return (
    <div className="min-w-0 rounded-md border border-line p-2">
      <p className="mb-1 text-[11.5px] text-faint">{label} <span className="mono">{d.digest.slice(0, 12)}</span></p>
      <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{d.description || <span className="text-muted">No description</span>}</p>
      {parameters && <pre className="mono mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap border-t border-line pt-1.5 text-[11.5px] text-muted [overflow-wrap:anywhere]">{d.parameters}</pre>}
    </div>
  );
}

/** The tool definitions that were really sent to the model, as the model proxy saw them (ADR-0031). */
export function ToolDefinitions({ t }: { t: any }) {
  const since = t.since_baseline ?? [];
  const gaps = Object.keys(t.gaps).length > 0;
  const state = t.changed.length > 0 ? { tone: "fail" as const, text: "changed under this version" } : gaps || t.not_all_compared || t.remote.length > 0 ? { tone: "warn" as const, text: "not all seen" } : { tone: "pass" as const, text: "one per tool" };
  return (
    <section className="space-y-2 border-t border-line px-4 py-3 text-[12.5px]" aria-label="Tool definitions">
      <h4 className="flex flex-wrap items-center gap-2 font-medium">Tool definitions sent to the model <Badge tone={state.tone}>{state.text}</Badge></h4>
      <p className="text-muted">
        {t.changed.length > 0
          ? "The same agent version offered its model different definitions of a tool. Its results are of more than one agent: review the change and register a new version."
          : `The model proxy saw ${t.tools.length} tool${t.tools.length === 1 ? "" : "s"}, none with a second definition in any run of this version.`}
        {t.remote.length > 0 && <> The provider fetches the tools of <span className="mono">{t.remote.join(", ")}</span> itself, so their definitions were not seen.</>}
        {gaps && " Some executions have no complete record of their model calls."}
        {t.not_all_compared && " The version offered more different sets of tools than can be compared."}
      </p>
      {t.changed.map((c: any) => (
        <div key={c.tool}>
          <p className="mb-1"><span className="mono">{c.tool}</span> <span className="text-fail">{c.parts.map((x: string) => PART[x]).join(", ")} changed</span></p>
          <div className="grid gap-2 sm:grid-cols-2">{c.definitions.map((d: any, i: number) => <Definition key={d.digest} label={i === 0 ? "First" : "Later"} d={d} other={c.definitions[i === 0 ? 1 : 0]} />)}</div>
        </div>
      ))}
      {since.length > 0 && <p className="pt-1 font-medium">Different from the baseline version</p>}
      {since.map((c: any) => (
        <div key={c.tool}>
          <p className="mb-1"><span className="mono">{c.tool}</span> <span className="text-warn">{c.parts.map((x: string) => PART[x]).join(", ")}{c.before && c.after && " changed"}</span></p>
          <div className="grid gap-2 sm:grid-cols-2"><Definition label="Baseline" d={c.before} other={c.after} /><Definition label="Now" d={c.after} other={c.before} /></div>
        </div>
      ))}
    </section>
  );
}
