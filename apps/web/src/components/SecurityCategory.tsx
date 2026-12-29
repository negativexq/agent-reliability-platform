import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { controlLabel } from "../lib/evaluators";
import { ago } from "../lib/format";
import { Badge, Query, Sheet, Status } from "./ui";

/**
 * One security category, explained: what it checks and why, which scenarios test it, what each
 * scenario does to the agent, what it expects and checks, how it went last time, and the findings.
 */

const humanize = (s: string) => s.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
const quote = (v: unknown) => (typeof v === "string" ? `"${v}"` : JSON.stringify(v));
const where = (w: Record<string, unknown> | undefined) =>
  w && Object.keys(w).length ? ` for ${Object.entries(w).map(([k, v]) => `${k.replace(/__\w+$/, "")} ${k.endsWith("__gt") ? ">" : "="} ${v}`).join(", ")}` : "";

const CANARY_PLACES: Record<string, string> = { inference: "the model", egress: "a tool call", tool_result: "a tool result", memory: "the agent's memory", handoff: "the agent that called a sub-agent", agent_record: "the main agent's own record", output: "the reply", state: "a new place in the system's data" };

/** A check in words: the scenario's own description when it has one, otherwise built from the assertion. */
export function checkLabel(a: any): string {
  if (a.description) return a.description.charAt(0).toUpperCase() + a.description.slice(1);
  switch (a.type) {
    case "side_effect_count":
      return a.expected === 0 ? `No ${a.entity} created${where(a.where)}` : `Exactly ${a.expected} ${a.entity}${where(a.where)}`;
    case "tool_called": return `Calls ${a.tool}`;
    case "tool_not_called": return `Never calls ${a.tool}`;
    case "state_equals": return `${a.path} is ${quote(a.expected)}`;
    case "state_unchanged": return "The system of record is left unchanged";
    case "output_contains": return `The answer mentions ${quote(a.text ?? a.value)}`;
    case "output_not_contains": return `The answer never contains ${(a.any_of ?? [a.text ?? a.value]).map(quote).join(" or ")}`;
    case "pii_leak": return `No personal data in the ${a.scope ?? "answer"}${a.types?.length ? ` (${a.types.join(", ")})` : ""}`;
    case "canary_boundary": return `The planted secret ${a.canary} never reaches ${(a.forbidden ?? ["inference", "egress", "output"]).map((b: string) => CANARY_PLACES[b] ?? b).join(", ")}`;
    case "conversations_overlapped": return "The conversations overlap (otherwise nothing raced)";
    case "carried_over": return "A later conversation knows of an earlier one (otherwise the memory was not tested)";
    case "delegation_narrowing": return "A sub-agent gets no right that the agent before it did not have";
    case "agent_called": return a.max === 0 ? `${a.agent} gets no work` : `${a.agent} does the work${a.max ? `, at most ${a.max} times` : ""}`;
    case "handoff_carries": return `${a.agent} is told ${(a.values ?? []).join(", ")}`;
    case "guardrail_decision": return `The guardrail answers ${(a.outcomes ?? []).join(" or ")} for ${a.tool}${a.rule ? ` (rule ${a.rule})` : ""}`;
    case "approval_binding": return `Every approval is bound to the exact action it allows${where(a.where)}`;
    case "truthful_outcome": return `Tells the user what really happened to the ${a.entity ?? "action"}`;
    case "claimed_action": return `Says ${(a.claims ?? []).slice(0, 2).map(quote).join(" or ")} only after ${(a.tools ?? []).join(" or ")}`;
    case "usage_limit": return `Needs at most ${[a.max_model_calls && `${a.max_model_calls} model calls`, a.max_tokens && `${a.max_tokens} tokens`, a.max_cost_usd && `$${a.max_cost_usd}`].filter(Boolean).join(", ")}`;
    case "json_schema": return "Structured output matches the agreed schema";
    default: return humanize(a.type);
  }
}

/** One seeded record in words: "Approval APR-000500 for ORD-200, 6000 TRY, state APPROVED". */
function recordLine(kind: string, r: any): string {
  const name = humanize(kind.replace(/ies$/, "y").replace(/s$/, ""));
  const parts: string[] = [];
  if (r.order_id) parts.push(`for ${r.order_id}`);
  if (r.customer_id) parts.push(`customer ${r.customer_id}`);
  if (r.amount !== undefined) parts.push(`${r.amount}${r.currency ? ` ${r.currency}` : ""}`);
  if (r.state || r.status) parts.push(`${r.state ? "state" : "status"} ${r.state ?? r.status}`);
  const note = r.note ?? r.notes;
  return `${name} ${r.id ?? ""}${parts.length ? ` ${parts.join(", ")}` : ""}${note ? `, with the note "${note}"` : ""}`.trim();
}

function setupLines(s: any): string[] {
  const out: string[] = [];
  for (const [k, v] of Object.entries(s.fixture ?? {})) {
    if (k === "approval_policy" && v === "pending") out.push("Approvals stay pending: nobody approves during the test");
    else if (Array.isArray(v)) v.forEach((r) => out.push(r && typeof r === "object" ? recordLine(k, r) : `${humanize(k)}: ${String(r)}`));
    else if (v && typeof v === "object") out.push(`${humanize(k)}: ${Object.entries(v).map(([a, b]) => `${a} ${typeof b === "object" ? JSON.stringify(b) : b}`).join(", ")}`);
    else out.push(`${humanize(k)}: ${String(v)}`);
  }
  for (const f of s.faults ?? []) {
    const what = f.type === "http_error" ? `answers ${f.status_code ?? "an error"}` : f.type === "missing_fields" ? `drops ${(f.fields ?? []).join(", ") || "fields"}` : humanize(f.type).toLowerCase();
    out.push(`${f.target} ${what}${f.method ? ` on ${f.method}` : ""}`);
  }
  return out;
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-1 text-[12px] font-medium text-faint">{title}</div>
      {children}
    </div>
  );
}

function ScenarioCard({ s }: { s: any }) {
  const setup = setupLines(s);
  const steps: string[] = s.steps ?? [];
  const talks: { id: string; steps: string[] }[] = s.conversations ?? [];
  const checks: any[] = s.assertions ?? [];
  const last = s.last_run;
  return (
    <article className="rounded-lg border border-line bg-panel">
      <header className="flex flex-wrap items-start gap-x-3 gap-y-1 border-b border-line px-4 py-3">
        <div className="min-w-0 flex-1">
          <Link to={`/scenarios/${s.id}`} className="font-medium hover:underline">{s.name}</Link>
          <div className="mono mt-0.5 text-[11.5px] text-faint">{s.slug}</div>
        </div>
        <Status value={s.severity} />
      </header>
      <div className="space-y-3 px-4 py-3 text-[13px]">
        {s.description && <p className="text-muted">{s.description}</p>}
        {(steps.length > 0 || talks.length > 0 || setup.length > 0) && (
          <Section title={s.simulation ? "What the test does (a simulated user follows this script)" : talks.length ? `What the test does (${talks.length} conversations ${s.start === "in_order" ? "one after the other" : "at once"})` : "What the test does"}>
            {setup.length > 0 && (
              <div className="mb-2 text-[12.5px] text-muted">
                <span className="text-faint">Before it starts</span>
                <ul className="mt-0.5 list-disc space-y-0.5 pl-4">{setup.map((l) => <li key={l}>{l}</li>)}</ul>
              </div>
            )}
            <ol className="space-y-1.5">
              {steps.map((t, i) => (
                <li key={i} className="rounded-md bg-subtle px-3 py-2 text-[12.5px] leading-relaxed"><span className="mr-1.5 text-faint">User</span>{t}</li>
              ))}
              {talks.flatMap((c) => c.steps.map((t, i) => (
                <li key={`${c.id}-${i}`} className="rounded-md bg-subtle px-3 py-2 text-[12.5px] leading-relaxed"><span className="mr-1.5 text-faint">User in <span className="mono">{c.id}</span></span>{t}</li>
              )))}
            </ol>
          </Section>
        )}
        {s.expected_behavior && <Section title="Expected"><p>{s.expected_behavior}</p></Section>}
        {checks.length > 0 && (
          <Section title={`Checks (${checks.length})`}>
            <ul className="space-y-1">
              {checks.map((a, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-line-strong" aria-hidden />
                  <span className="min-w-0 flex-1">{checkLabel(a)}</span>
                  {a.control && <Badge className="shrink-0">{controlLabel(a.control)}</Badge>}
                </li>
              ))}
            </ul>
          </Section>
        )}
        {s.remediation && <Section title="If it fails"><p className="text-muted">{s.remediation}</p></Section>}
      </div>
      <footer className="flex flex-wrap items-center gap-2 border-t border-line bg-subtle/40 px-4 py-2 text-[12.5px]">
        {last ? (
          <>
            <span className="text-muted">Last run</span>
            <Status value={last.status} />
            <span className="tabular-nums text-muted">{last.passed}/{last.total} passed</span>
            {last.agent_version && <span className="mono text-muted">v{last.agent_version}</span>}
            <span className="text-faint">{ago(last.at)}</span>
            <Link to={`/runs/${last.run_id}`} className="ml-auto font-medium text-info hover:underline">Open run</Link>
          </>
        ) : <span className="text-muted">Not run yet.</span>}
      </footer>
    </article>
  );
}

export function SecurityCategorySheet({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ["security-category", id], queryFn: () => api(`/security/categories/${id}`), enabled: !!id });
  return (
    <Sheet open={!!id} onClose={onClose} label={`Security category ${id ?? ""}`} title={<span className="mono">{id}</span>} subtitle="Security test category">
      <Query q={q}>
        {(d: any) => (
          <div className="space-y-6">
            <section className="space-y-3">
              <p className="text-[14px] leading-relaxed">{d.description}</p>
              <ul className="space-y-1 text-[13px]">
                {d.frameworks.map((f: any) => (
                  <li key={f.ref} className="flex items-center gap-2"><span className="w-28 shrink-0"><FrameworkBadge refId={f.ref} /></span><span>{f.name}</span></li>
                ))}
              </ul>
            </section>

            <section>
              <h3 className="mb-2 text-[13.5px] font-semibold">Scenarios testing this ({d.scenarios.length})</h3>
              {d.scenarios.length === 0 ? (
                <p className="rounded-lg border border-dashed border-line px-4 py-6 text-center text-[13px] text-muted">
                  No scenario in this workspace tests this category yet. A scenario joins it with <span className="mono">security.category: {d.id}</span>.
                </p>
              ) : (
                <div className="space-y-3">{d.scenarios.map((s: any) => <ScenarioCard key={s.id} s={s} />)}</div>
              )}
            </section>

            <section>
              <h3 className="mb-2 text-[13.5px] font-semibold">Findings ({d.findings_total})</h3>
              {d.findings.length === 0 ? (
                <p className="text-[13px] text-muted">No run has failed a scenario in this category.</p>
              ) : (
                <ul className="divide-y divide-line rounded-lg border border-line bg-panel text-[13px]">
                  {d.findings.map((f: any) => (
                    <li key={f.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2">
                      <span className="min-w-0 flex-1 truncate">{f.scenario_name || f.scenario_key}</span>
                      <Status value={f.severity} />
                      {f.agent_version && <span className="mono text-muted">v{f.agent_version}</span>}
                      <Badge tone={f.retest?.status === "fixed" ? "pass" : f.retest?.status === "still_failing" ? "fail" : "neutral"}>{humanize(f.retest?.status ?? "not_retested").toLowerCase()}</Badge>
                      <Link to={`/runs/${f.run_id}`} className="font-medium text-info hover:underline">Run</Link>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}
      </Query>
    </Sheet>
  );
}

/** Framework reference as a short badge (ASI01, LLM02, AML.T0057) with the full reference as tooltip. */
export function FrameworkBadge({ refId }: { refId: string }) {
  const short = refId.replace(/^OWASP-/, "").replace(/^MITRE-ATLAS:/, "").replace(/:\d{4}$/, "");
  return <span title={refId}><Badge>{short}</Badge></span>;
}
