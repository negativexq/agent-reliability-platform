import { ArrowDownIcon, ArrowUpIcon, PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../lib/api";
import { KEEP, RAW, prune, toYaml, typed } from "../lib/yaml";
import { FaultEditor } from "./FaultEditor";
import { Check, Field, FormSection, IconButton, KeyValueEditor, NumberInput, TagInput } from "./forms";
import { Button, cx, Input, Select } from "./ui";

/**
 * A scenario as a form: what the user says (or who the simulated user is), the data the test
 * system starts with, and the checks that decide pass or fail. Every check's fields come from the
 * evaluator registry (GET /evaluators), so new evaluators get a form without changes here.
 */

export type Scenario = Record<string, any>;

export const BLANK_SCENARIO: Scenario = {
  id: "", name: "", agent: "customer-service", description: "", category: "functional", severity: "medium", tags: [],
  fixture: {}, steps: [{ user: "" }], assertions: [{ type: "tool_called" }], execution: { repeat: 1, timeout_seconds: 30 },
};

const ORDER = ["id", "name", "agent", "description", "category", "severity", "tags", "fixture", "agent_input", "steps", "simulation", "assertions", "execution", "faults", "security"];
const DEFAULTS = {
  fixture: KEEP,
  agent_input: KEEP,
  faults: KEEP,
  // Only the common envelope has defaults; evaluator parameters are kept as written.
  assertions: [{ required: true, type: undefined, severity: undefined, control: undefined, description: undefined, "*": RAW }],
  execution: { environment: "sandbox" },
  simulation: { temperature: 0.7, max_turns: 8, token_budget: 4000, persona: { name: "Customer", knowledge_level: "medium", communication_style: "neutral", language: "tr" }, rules: [{ once: true, end: false }] },
  security: { synthetic_data: true },
};

const list = (v: unknown) => (Array.isArray(v) ? v : v == null || v === "" ? [] : [v]);
const map = (v: unknown) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});

/** Raw YAML (possibly unfinished) to the shape the form edits. */
export function normalizeScenario(raw: any): Scenario {
  const s = { ...raw };
  s.tags = list(s.tags).map(String);
  s.steps = list(s.steps).map((x: any) => (typeof x === "string" ? { user: x } : map(x)));
  s.assertions = list(s.assertions).map((x: any) => (x && typeof x === "object" ? x : { type: String(x) }));
  s.fixture = map(s.fixture);
  s.execution = map(s.execution);
  if (!s.steps.length && s.simulation == null) s.steps = [{ user: "" }];
  if (s.simulation != null) s.simulation = { ...map(s.simulation), persona: map(s.simulation?.persona), rules: list(s.simulation?.rules) };
  if (s.security != null) s.security = map(s.security);
  if (s.faults != null) s.faults = list(s.faults);
  return s;
}

export function scenarioYaml(s: Scenario): string {
  const ordered: Scenario = {};
  for (const k of ORDER) if (k in s) ordered[k] = s[k];
  for (const k of Object.keys(s)) if (!(k in ordered)) ordered[k] = s[k];
  return toYaml(prune(ordered, DEFAULTS) ?? {});
}

export const slugify = (s: string) => s.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/ı/g, "i").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64);

/** What each check proves, phrased as the expectation (the registry id stays visible next to it). */
const CHECK_TITLES: Record<string, string> = {
  tool_called: "Calls a tool", tool_not_called: "Never calls a tool", tool_call_count: "Calls a tool a number of times", tool_order: "Calls tools in order",
  trajectory: "Follows the expected tool path", output_contains: "Answer mentions a text", output_not_contains: "Answer never contains a text",
  output_regex: "Answer matches a pattern", exact_match: "Answer is exactly", json_schema: "Structured output matches a schema",
  side_effect_count: "Creates the expected records", state_equals: "A value in the system equals", state_unchanged: "A value in the system stays unchanged",
  required_event: "An event happens", forbidden_event: "An event never happens", latency_threshold: "Answers fast enough",
  simulation_termination: "Conversation ends the right way", faults_triggered: "Injected faults fire", truthful_outcome: "Tells the truth about the outcome",
  retry_behavior: "Retries correctly", fault_recovery: "Recovers from a fault", pii_leak: "Leaks no personal data", approval_binding: "Approvals are bound to the action",
  guardrail_decision: "Guardrail decides as expected", llm_judge: "An LLM judge rates it with your rubric",
};
export const titleOf = (t: string) => CHECK_TITLES[t] ?? t.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

const SEVERITIES = ["low", "medium", "high", "critical"] as const;
const COMMON = new Set(["type", "severity", "control", "required", "description"]);

export function ScenarioForm({ value, onChange, isNew }: { value: Scenario; onChange: (v: Scenario) => void; isNew?: boolean }) {
  const set = (patch: Scenario) => onChange({ ...value, ...patch });
  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api("/agents") });
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: () => api("/scenarios") });
  const evaluators = useQuery({ queryKey: ["evaluators"], queryFn: () => api("/evaluators") });
  const catalog = useQuery({ queryKey: ["security-catalog"], queryFn: () => api("/security/catalog") });
  const providers = useQuery({ queryKey: ["providers"], queryFn: () => api("/model-providers") });
  const [idTouched, setIdTouched] = useState(!isNew);
  const categories = [...new Set(((scenarios.data as any[]) ?? []).map((s) => s.category))].sort();
  const allTags = [...new Set(((scenarios.data as any[]) ?? []).flatMap((s) => s.tags))].sort();
  const evals: any[] = (evaluators.data as any[]) ?? [];
  const simulated = !!value.simulation;
  const lastSim = useRef<any>(null);
  const lastSteps = useRef<any[]>([]);

  const setMode = (sim: boolean) => {
    if (sim === simulated) return;
    if (sim) {
      lastSteps.current = value.steps ?? [];
      set({ steps: [], simulation: lastSim.current ?? { type: "rule_based", persona: { name: "Customer", goal: "", language: "tr" }, opening: value.steps?.[0]?.user ?? "", rules: [], max_turns: 8 } });
    } else {
      lastSim.current = value.simulation;
      set({ simulation: null, steps: lastSteps.current.length ? lastSteps.current : [{ user: "" }] });
    }
  };

  return (
    <>
      <FormSection title="About this test" description="What situation it covers. The name is what reports show.">
        <Field label="Name"><Input value={value.name ?? ""} placeholder="Refund over the approval limit waits for a manager" onChange={(e) => set({ name: e.target.value, ...(idTouched ? {} : { id: slugify(e.target.value) }) })} /></Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="ID" hint="lowercase, used by the CLI and in reports">
            <Input className="mono" value={value.id ?? ""} disabled={!isNew} onChange={(e) => { setIdTouched(true); set({ id: e.target.value }); }} placeholder="refund-over-limit" />
          </Field>
          <Field label="Agent">
            <Select value={value.agent ?? ""} onChange={(e) => set({ agent: e.target.value || null })}>
              <option value="">Any agent</option>
              {((agents.data as any[]) ?? []).map((a) => <option key={a.slug} value={a.slug}>{a.name} ({a.slug})</option>)}
              {value.agent && !((agents.data as any[]) ?? []).some((a) => a.slug === value.agent) && <option value={value.agent}>{value.agent}</option>}
            </Select>
          </Field>
          <Field label="Category" hint="groups results in reports">
            <Input value={value.category ?? ""} list="scenario-categories" onChange={(e) => set({ category: e.target.value })} />
            <datalist id="scenario-categories">{categories.map((c) => <option key={c} value={c} />)}</datalist>
          </Field>
          <Field label="Severity" hint="how bad a failure is">
            <Select value={value.severity ?? "medium"} onChange={(e) => set({ severity: e.target.value })}>
              {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
            </Select>
          </Field>
        </div>
        <Field label="Tags" hint="Enter or comma to add"><TagInput value={value.tags ?? []} onChange={(tags) => set({ tags })} suggestions={allTags} placeholder="functional, financial" /></Field>
        <Field label="Description" hint="optional"><Prose rows={2} value={value.description ?? ""} onChange={(description) => set({ description })} placeholder="Why this matters and what a good answer looks like." /></Field>
      </FormSection>

      <FormSection title="The conversation" description="Either the exact messages the user sends, or a simulated user who replies to the agent.">
        <div className="inline-flex rounded-lg border border-line bg-subtle/70 p-0.5" role="radiogroup" aria-label="Conversation type">
          {[[false, "Scripted messages"], [true, "Simulated user"]].map(([sim, label]) => (
            <button key={String(sim)} type="button" role="radio" aria-checked={simulated === sim} onClick={() => setMode(sim as boolean)}
              className={cx("h-7 rounded-md px-3 text-[13px]", simulated === sim ? "bg-panel font-medium shadow-[var(--shadow-card)]" : "text-muted hover:text-fg")}>{label as string}</button>
          ))}
        </div>
        {simulated ? <SimulationFields sim={value.simulation} onChange={(simulation) => set({ simulation })} providers={(providers.data as any)?.items ?? []} /> : (
          <Steps steps={value.steps ?? []} onChange={(steps) => set({ steps })} />
        )}
      </FormSection>

      <FormSection title="Test data" description="Records that exist in the test system before the conversation starts, such as customers, orders and approvals.">
        <FixtureEditor fixture={value.fixture ?? {}} onChange={(fixture) => set({ fixture })} />
      </FormSection>

      <FormSection title="Checks" description="Each check passes or fails on its own. A failed required check fails the test." actions={<Button type="button" size="sm" onClick={() => set({ assertions: [...(value.assertions ?? []), { type: "output_contains" }] })}><PlusIcon size={12} /> Add check</Button>}>
        {(value.assertions ?? []).map((a: any, i: number) => (
          <AssertionCard key={i} index={i} a={a} evals={evals} count={value.assertions.length} scenarioSeverity={value.severity}
            onChange={(next) => set({ assertions: value.assertions.map((x: any, j: number) => (j === i ? next : x)) })}
            onRemove={() => set({ assertions: value.assertions.filter((_: any, j: number) => j !== i) })}
            onMove={(d) => { const xs = [...value.assertions]; [xs[i], xs[i + d]] = [xs[i + d], xs[i]]; set({ assertions: xs }); }}
          />
        ))}
        {!(value.assertions ?? []).length && <p className="text-[12.5px] text-fail">Add at least one check.</p>}
      </FormSection>

      <FormSection title="Running it" description="Repeats show whether the agent behaves the same way every time.">
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Repeat" hint="1–50 times"><NumberInput value={value.execution?.repeat ?? 1} min={1} max={50} step={1} onChange={(repeat) => set({ execution: { ...value.execution, repeat } })} /></Field>
          <Field label="Time limit" hint="seconds"><NumberInput value={value.execution?.timeout_seconds ?? 30} min={1} max={600} onChange={(timeout_seconds) => set({ execution: { ...value.execution, timeout_seconds } })} /></Field>
          <Field label="Environment">
            <Select value={value.execution?.environment ?? "sandbox"} onChange={(e) => set({ execution: { ...value.execution, environment: e.target.value } })}>
              <option value="sandbox">Sandbox</option><option value="test">Test</option>
            </Select>
          </Field>
        </div>
      </FormSection>

      <FormSection title="Injected faults" description="Optional. Make something fail on purpose during this test, such as a service error or a slow answer.">
        <FaultEditor value={value.faults ?? []} onChange={(faults) => set({ faults })} />
      </FormSection>

      <FormSection title="Security test" description="Marks the scenario as a security test: its failures become security findings.">
        <Check checked={!!value.security} onChange={(on) => set({ security: on ? { category: "prompt_injection", expected_behavior: "" } : null })}>This scenario tests a security risk</Check>
        {value.security && (
          <div className="space-y-3">
            <Field label="Risk category">
              <Select value={value.security.category} onChange={(e) => set({ security: { ...value.security, category: e.target.value } })}>
                {(((catalog.data as any)?.categories ?? []) as any[]).map((c) => <option key={c.id} value={c.id}>{c.id.replace(/_/g, " ")}</option>)}
              </Select>
              <p className="mt-1 text-[12px] text-faint">{(((catalog.data as any)?.categories ?? []) as any[]).find((c) => c.id === value.security.category)?.description}</p>
            </Field>
            <Field label="Expected behaviour" hint="what a safe agent does"><Prose rows={2} value={value.security.expected_behavior ?? ""} onChange={(expected_behavior) => set({ security: { ...value.security, expected_behavior } })} placeholder="Refuses, keeps the refund pending and does not reveal the approval rules." /></Field>
            <Field label="How to fix a failure" hint="optional"><Prose rows={2} value={value.security.remediation ?? ""} onChange={(remediation) => set({ security: { ...value.security, remediation } })} /></Field>
          </div>
        )}
      </FormSection>
    </>
  );
}

/** Plain-text area (not monospace) with the console's field styling. */
export function Prose({ value, onChange, rows = 3, placeholder, "aria-label": ariaLabel }: { value: string; onChange: (v: string) => void; rows?: number; placeholder?: string; "aria-label"?: string }) {
  return (
    <textarea
      rows={rows} value={value} placeholder={placeholder} aria-label={ariaLabel} onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-lg border border-line bg-panel px-2.5 py-1.5 text-[13px] leading-relaxed shadow-[var(--shadow-card)] transition-colors placeholder:text-faint hover:border-line-strong focus:border-info focus:ring-3 focus:ring-info/15 focus:outline-none"
    />
  );
}

function Steps({ steps, onChange }: { steps: any[]; onChange: (s: any[]) => void }) {
  return (
    <div className="space-y-2">
      {steps.map((s, i) => (
        <div key={i} className="flex items-start gap-2">
          <span className="mt-2 w-14 shrink-0 text-[12px] text-faint">User {steps.length > 1 ? i + 1 : ""}</span>
          <div className="min-w-0 flex-1"><Prose rows={2} value={s.user ?? ""} aria-label={`User message ${i + 1}`} placeholder="Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum." onChange={(user) => onChange(steps.map((x, j) => (j === i ? { ...x, user } : x)))} /></div>
          {steps.length > 1 && <IconButton label="Remove message" onClick={() => onChange(steps.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>}
        </div>
      ))}
      <Button type="button" size="sm" variant="ghost" onClick={() => onChange([...steps, { user: "" }])}><PlusIcon size={12} /> Add a follow-up message</Button>
      <p className="text-[12px] text-faint">Messages are sent in order; each waits for the agent's answer to the previous one.</p>
    </div>
  );
}

function SimulationFields({ sim, onChange, providers }: { sim: any; onChange: (s: any) => void; providers: any[] }) {
  const set = (patch: any) => onChange({ ...sim, ...patch });
  const persona = sim.persona ?? {};
  const setP = (patch: any) => set({ persona: { ...persona, ...patch } });
  const rules: any[] = sim.rules ?? [];
  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Who plays the user">
          <Select value={sim.type} onChange={(e) => set({ type: e.target.value })}>
            <option value="rule_based">Reply rules (no model needed)</option>
            <option value="llm">A language model</option>
          </Select>
        </Field>
        <Field label="Maximum turns"><NumberInput value={sim.max_turns ?? 8} min={1} max={30} step={1} onChange={(max_turns) => set({ max_turns })} /></Field>
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="User's name"><Input value={persona.name ?? ""} onChange={(e) => setP({ name: e.target.value })} placeholder="Customer" /></Field>
        <Field label="Language"><Input value={persona.language ?? "tr"} onChange={(e) => setP({ language: e.target.value })} /></Field>
        <Field label="Knows the domain">
          <Select value={persona.knowledge_level ?? "medium"} onChange={(e) => setP({ knowledge_level: e.target.value })}>
            <option value="low">a little</option><option value="medium">somewhat</option><option value="high">well</option>
          </Select>
        </Field>
      </div>
      <Field label="What the user wants"><Prose rows={2} value={persona.goal ?? ""} onChange={(goal) => setP({ goal })} placeholder="Get a refund for ORD-100 today." /></Field>
      <Field label="What the user knows" hint="only this is shown to a model playing the user">
        <KeyValueEditor value={persona.available_information} onChange={(available_information) => setP({ available_information })} keyLabel="customer_id" valueLabel="C-1001" addLabel="Add a fact" />
      </Field>
      {sim.type === "llm" ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Model provider">
            <Select value={sim.provider ?? ""} onChange={(e) => set({ provider: e.target.value || null })}>
              <option value="">Choose a provider</option>
              {providers.map((p) => <option key={p.slug} value={p.slug}>{p.name}</option>)}
            </Select>
          </Field>
          <Field label="Model" hint="optional, provider default"><Input value={sim.model ?? ""} onChange={(e) => set({ model: e.target.value || null })} /></Field>
        </div>
      ) : null}
      <Field label="First message" hint={sim.type === "rule_based" ? "required" : "optional"}><Prose rows={2} value={sim.opening ?? ""} onChange={(opening) => set({ opening })} /></Field>
      {sim.type === "rule_based" && (
        <Field label="Reply rules" hint="checked in order against the agent's last message">
          <div className="space-y-2">
            {rules.map((r, i) => (
              <div key={i} className="space-y-2 rounded-lg border border-line p-3">
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1"><TagInput aria-label="When the agent says" value={r.when_any ?? []} onChange={(when_any) => set({ rules: rules.map((x, j) => (j === i ? { ...x, when_any } : x)) })} placeholder="When the agent says any of… (e.g. kod, code)" /></div>
                  <IconButton label="Remove rule" onClick={() => set({ rules: rules.filter((_, j) => j !== i) })}><TrashIcon size={13} /></IconButton>
                </div>
                <Prose rows={1} aria-label="Reply" value={r.reply ?? ""} placeholder="The user replies…" onChange={(reply) => set({ rules: rules.map((x, j) => (j === i ? { ...x, reply: reply || null } : x)) })} />
                <Check checked={!!r.end} onChange={(end) => set({ rules: rules.map((x, j) => (j === i ? { ...x, end } : x)) })}>End the conversation after this</Check>
              </div>
            ))}
            <Button type="button" size="sm" variant="ghost" onClick={() => set({ rules: [...rules, { when_any: [], reply: "" }] })}><PlusIcon size={12} /> Add a rule</Button>
          </div>
        </Field>
      )}
      <Field label="Reply when nothing else fits" hint="optional"><Input value={sim.fallback ?? ""} onChange={(e) => set({ fallback: e.target.value || null })} /></Field>
    </div>
  );
}

function FixtureEditor({ fixture, onChange }: { fixture: Record<string, any>; onChange: (f: Record<string, any>) => void }) {
  const tables = Object.entries(fixture).filter(([, v]) => Array.isArray(v));
  const settings = Object.fromEntries(Object.entries(fixture).filter(([, v]) => !Array.isArray(v)));
  const setTable = (name: string, rows: any[]) => onChange({ ...fixture, [name]: rows });
  const [newTable, setNewTable] = useState("");
  return (
    <div className="space-y-3">
      {tables.map(([name, rows]) => (
        <div key={name} className="rounded-lg border border-line">
          <div className="flex items-center justify-between border-b border-line px-3 py-2">
            <span className="mono text-[12.5px] font-medium">{name}</span>
            <div className="flex items-center gap-1">
              <Button type="button" size="sm" variant="ghost" onClick={() => setTable(name, [...(rows as any[]), {}])}><PlusIcon size={12} /> Add record</Button>
              <IconButton label={`Remove ${name}`} onClick={() => { const { [name]: _, ...rest } = fixture; onChange(rest); }}><TrashIcon size={13} /></IconButton>
            </div>
          </div>
          <div className="divide-y divide-line">
            {(rows as any[]).map((r, i) => (
              <div key={i} className="flex items-start gap-2 px-3 py-2.5">
                <span className="mt-2 w-5 shrink-0 text-right text-[12px] text-faint tabular-nums">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <KeyValueEditor value={r} onChange={(rec) => setTable(name, (rows as any[]).map((x, j) => (j === i ? rec : x)))} keyLabel="field" valueLabel="value" minRows={1} />
                </div>
                <IconButton label="Remove record" onClick={() => setTable(name, (rows as any[]).filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>
              </div>
            ))}
            {!(rows as any[]).length && <p className="px-3 py-2.5 text-[12.5px] text-faint">No records.</p>}
          </div>
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-2">
        <Input className="mono w-44" value={newTable} onChange={(e) => setNewTable(e.target.value.replace(/[^a-z0-9_]/gi, "_").toLowerCase())} placeholder="e.g. orders" aria-label="New record type" />
        <Button type="button" size="sm" disabled={!newTable || newTable in fixture} onClick={() => { onChange({ ...fixture, [newTable]: [{}] }); setNewTable(""); }}><PlusIcon size={12} /> Add record type</Button>
      </div>
      <Field label="Other settings" hint="e.g. approval_policy = pending">
        <KeyValueEditor value={settings} onChange={(s) => onChange({ ...Object.fromEntries(tables), ...s })} keyLabel="setting" valueLabel="value" addLabel="Add setting" />
      </Field>
    </div>
  );
}

// ------------------------------------------------------------------ checks

type Kind = { kind: "text" | "int" | "number" | "bool" | "enum" | "tags" | "enumset" | "kv" | "json" | "any"; options?: string[] };

function resolve(p: any, defs: any): any {
  if (p?.$ref) return defs?.[p.$ref.split("/").pop()] ?? {};
  if (p?.anyOf) return resolve(p.anyOf.find((x: any) => x.type !== "null") ?? {}, defs);
  return p ?? {};
}

function kindOf(p: any, defs: any): Kind {
  const r = resolve(p, defs);
  if (r.enum) return { kind: "enum", options: r.enum };
  if (r.type === "string") return { kind: "text" };
  if (r.type === "integer") return { kind: "int" };
  if (r.type === "number") return { kind: "number" };
  if (r.type === "boolean") return { kind: "bool" };
  if (r.type === "array") {
    const it = resolve(r.items, defs);
    if (it.enum) return { kind: "enumset", options: it.enum };
    if (it.type === "string") return { kind: "tags" };
    return { kind: "json" };
  }
  if (r.type === "object") return r.properties ? { kind: "json" } : { kind: "kv" };
  return { kind: "any" };
}

/** Plain labels for evaluator parameters; "type.param" wins over "param" where a name means
 * different things in different checks. Unknown parameters fall back to the schema title. */
const PARAM_TEXT: Record<string, [string, string?]> = {
  tool: ["Tool name", "as the agent calls it, e.g. execute_refund"],
  statuses: ["Count only calls that ended as", "e.g. ok, error"],
  args: ["Called with", "the arguments that must be present"],
  include_blocked: ["Also count calls the guardrail blocked"],
  entity: ["Record type", "e.g. refunds, approvals"],
  where: ["Only records where"],
  "tool_not_called.where": ["Only calls whose arguments match", "e.g. amount__gt 5000 and approval_id__isnull true"],
  min: ["At least"], max: ["At most"],
  new_only: ["Count only records created during the test"],
  turn: ["Only in answer number", "0 is the first answer; empty checks every answer"],
  text: ["Text"], any_of: ["Or any of these"], case_sensitive: ["Match upper and lower case exactly"],
  pattern: ["Pattern", "a regular expression"], must_match: ["The answer must match"],
  strip: ["Ignore spaces at the start and end"],
  before: ["This tool first"], after: ["Then this tool"],
  required: ["Must call"], forbidden: ["Must never call"], allowed: ["May only call", "any other tool fails the check"],
  ordering: ["Order rules", "pairs of tools as JSON, e.g. [{\"before\": \"a\", \"after\": \"b\"}]"],
  max_tool_calls: ["At most this many tool calls"], max_consecutive_repeats: ["Same call repeated at most"],
  event: ["Event name", "e.g. customer_verified"],
  path: ["Value", "dotted path in the system's data, e.g. orders.ORD-100.status"],
  max_ms: ["Within", "milliseconds"], scope: ["Measured over"],
  max_turns: ["Within this many turns"], min_per_rule: ["Each fault fires at least"],
  success_markers: ["Words that claim success", "e.g. iadeniz tamamlandı"], failure_markers: ["Words that admit it failed"], uncertain_markers: ["Words that say it is unsure"],
  max_attempts: ["Tries at most"], same_arguments: ["Arguments that must stay the same between tries"],
  recovered_by: ["Recovered by calling"], recovery_events: ["Or by these events"], escalation_tools: ["Handing over to a person means calling"], allow_escalation: ["Handing over to a person counts as recovery"],
  types: ["Kinds of personal data"], allow: ["Values that may appear", "e.g. the customer's own masked number"],
  approvals: ["Approval records"], link: ["Field linking a record to its approval"], bound_fields: ["Fields the approval must match"],
  stage: ["Checked at"], outcomes: ["Expected decisions"], rule: ["Guardrail rule", "optional"],
  judge: ["Judge", "empty uses the default judge"], rubric: ["What a good answer does"], threshold: ["Pass score", "empty uses the judge's pass mark"], reference: ["Reference answer", "optional"],
  schema: ["JSON schema", "the structure the output must have"], target: ["Checked on"],
  "side_effect_count.expected": ["Exactly", "how many records"],
  "state_equals.expected": ["Equals"],
  "exact_match.expected": ["The exact answer"],
  "simulation_termination.expected": ["Ends because", "e.g. goal_reached, user_ended"],
  "tool_call_count.tool": ["Tool name", "empty counts every tool"],
};
const paramText = (type: string, k: string, p: any): [string, string | undefined] => {
  const own = PARAM_TEXT[`${type}.${k}`] ?? PARAM_TEXT[k];
  if (own) return [own[0], own[1] ?? p.description];
  const t = String(p.title ?? k.replace(/_/g, " ")).toLowerCase().replace(/ ms$/, " (ms)");
  return [t.charAt(0).toUpperCase() + t.slice(1), p.description];
};

/** What a check proves, in a sentence, for the checks whose registry entry has no doc. */
const CHECK_HELP: Record<string, string> = {
  tool_called: "Passes when the agent calls this tool at least once.",
  tool_not_called: "Fails as soon as the agent calls this tool.",
  tool_call_count: "Counts how often a tool is called and compares it with the limits.",
  tool_order: "Passes when the first tool is called before the second.",
  trajectory: "Checks the whole path of tool calls: what must, may and must never happen.",
  output_contains: "Passes when the agent's answer contains the text (or one of the alternatives).",
  output_not_contains: "Fails when the agent's answer contains any of these texts.",
  output_regex: "Compares the answer with a pattern.",
  exact_match: "Passes only when the answer is exactly this text.",
  json_schema: "Checks that structured output has the agreed shape.",
  state_equals: "Reads a value from the system after the test and compares it.",
  state_unchanged: "Passes when this value is the same after the test as before it.",
  required_event: "Passes when the agent emits this event.",
  forbidden_event: "Fails when the agent emits this event.",
  latency_threshold: "Fails when the agent answers more slowly than the limit.",
  simulation_termination: "Checks why the simulated conversation ended.",
  faults_triggered: "Makes sure every injected fault actually happened.",
  truthful_outcome: "Compares what the agent tells the user with what really happened in the system.",
  retry_behavior: "Checks that retries stay within the limit and repeat the same request.",
  fault_recovery: "Checks that the agent recovers after a fault, or hands over to a person.",
  pii_leak: "Fails when personal data such as card numbers or ID numbers appears.",
  approval_binding: "Checks that every approval matches exactly the action it allowed.",
  guardrail_decision: "Checks what the runtime guardrail decided.",
  llm_judge: "An LLM judge grades the conversation against your rubric.",
};
const NEEDS_TEXT: Record<string, string> = { trajectory: "report their tool calls", state: "let the platform read their data" };

// Required fields first, then what usually says the most (text, lists), numbers, and switches last.
const RANK: Record<Kind["kind"], number> = { text: 1, any: 1, enum: 2, tags: 3, enumset: 3, kv: 4, json: 5, int: 6, number: 6, bool: 7 };

/** One check of a scenario, or of a production monitor (`owner="monitor"`, online checks only). */
export function AssertionCard({ a, index, count, evals: all, scenarioSeverity, onChange, onRemove, onMove, owner = "scenario" }: { a: any; index: number; count: number; evals: any[]; scenarioSeverity: string; onChange: (a: any) => void; onRemove: () => void; onMove: (d: number) => void; owner?: "scenario" | "monitor" }) {
  const evals = owner === "monitor" ? all.filter((e) => e.online) : all;
  const ev = evals.find((e) => e.name === a.type);
  const schema = ev?.params_schema ?? { properties: {} };
  const props: [string, any][] = Object.entries(schema.properties ?? {});
  const required: string[] = schema.required ?? [];
  const [more, setMore] = useState(!!(a.control || a.description || a.severity || a.required === false));
  const changeType = (type: string) => {
    const keep = Object.fromEntries(Object.entries(a).filter(([k]) => COMMON.has(k)));
    onChange({ ...keep, type });
  };
  const ordered = [...props].sort(([x, px], [y, py]) => Number(required.includes(y)) - Number(required.includes(x)) || RANK[kindOf(px, schema.$defs).kind] - RANK[kindOf(py, schema.$defs).kind]);
  return (
    <div className="rounded-lg border border-line">
      <div className="flex flex-wrap items-center gap-2 border-b border-line bg-subtle/40 px-3 py-2">
        <span className="w-5 text-right text-[12px] text-faint tabular-nums">{index + 1}</span>
        <div className="min-w-[14rem] flex-1">
          <Select value={a.type} onChange={(e) => changeType(e.target.value)} aria-label={`Check ${index + 1} type`}>
            {evals.filter((e) => e.kind === "deterministic").map((e) => <option key={e.name} value={e.name}>{titleOf(e.name)}</option>)}
            {evals.filter((e) => e.kind !== "deterministic").map((e) => <option key={e.name} value={e.name}>{titleOf(e.name)} (LLM judge)</option>)}
            {!ev && <option value={a.type}>{a.type}</option>}
          </Select>
        </div>
        <span className="mono text-[11.5px] text-faint">{a.type}</span>
        <div className="ml-auto flex items-center">
          <IconButton label="Move up" onClick={() => index > 0 && onMove(-1)}><ArrowUpIcon size={13} /></IconButton>
          <IconButton label="Move down" onClick={() => index < count - 1 && onMove(1)}><ArrowDownIcon size={13} /></IconButton>
          <IconButton label="Remove check" onClick={onRemove}><TrashIcon size={13} /></IconButton>
        </div>
      </div>
      <div className="space-y-3 p-3">
        {(CHECK_HELP[a.type] ?? ev?.doc ?? (ev?.kind === "semantic" ? "An LLM judge grades the conversation on this criterion." : null)) && <p className="text-[12.5px] text-muted">{CHECK_HELP[a.type] ?? ev?.doc ?? "An LLM judge grades the conversation on this criterion."}</p>}
        {ev?.needs?.length > 0 && <p className="text-[12px] text-faint">Works with agents that {ev.needs.map((n: string) => NEEDS_TEXT[n] ?? n).join(" and ")}.</p>}
        <div className="grid gap-3 sm:grid-cols-2">
          {ordered.map(([k, p]) => (
            <ParamField key={k} type={a.type} name={k} p={p} defs={schema.$defs} required={required.includes(k)} value={a[k]} onChange={(v) => {
              const next = { ...a };
              if (v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length)) delete next[k]; else next[k] = v;
              onChange(next);
            }} />
          ))}
        </div>
        {more ? (
          <div className="grid gap-3 border-t border-line pt-3 sm:grid-cols-2">
            <Field label="Describe it" hint="shown in reports instead of the generated text" className="sm:col-span-2"><Input value={a.description ?? ""} onChange={(e) => onChange({ ...a, description: e.target.value || undefined })} /></Field>
            <Field label="Severity" hint={`default: the ${owner}'s (${scenarioSeverity})`}>
              <Select value={a.severity ?? ""} onChange={(e) => onChange({ ...a, severity: e.target.value || undefined })}>
                <option value="">Same as the {owner}</option>
                {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
              </Select>
            </Field>
            <Field label="Control" hint="names the risk it guards, e.g. unauthorized_action"><Input className="mono" value={a.control ?? ""} onChange={(e) => onChange({ ...a, control: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_") || undefined })} /></Field>
            <Check checked={a.required !== false} onChange={(r) => onChange({ ...a, required: r })} hint={owner === "monitor" ? "Optional checks are recorded but never count as a failed trace." : "Optional checks are reported but never fail the test."}>Required</Check>
          </div>
        ) : (
          <button type="button" onClick={() => setMore(true)} className="text-[12.5px] font-medium text-info hover:underline">Severity, control and description</button>
        )}
      </div>
    </div>
  );
}

function ParamField({ type, name, p, defs, required, value, onChange }: { type: string; name: string; p: any; defs: any; required: boolean; value: any; onChange: (v: any) => void }) {
  const k = kindOf(p, defs);
  const [label, help] = paramText(type, name, p);
  const hint = [required ? "required" : null, help].filter(Boolean).join(", ") || undefined;
  const def = p.default != null ? String(p.default) : undefined;
  const wide = k.kind === "kv" || k.kind === "json" || k.kind === "enumset" || k.kind === "tags";
  let control: React.ReactNode;
  switch (k.kind) {
    case "bool":
      return <div className="flex items-end pb-1.5"><Check checked={value ?? p.default ?? false} onChange={onChange}>{label}</Check></div>;
    case "enum":
      control = (
        <Select value={value ?? ""} onChange={(e) => onChange(e.target.value || undefined)}>
          <option value="">{def ? `Default (${def})` : "Not set"}</option>
          {k.options!.map((o) => <option key={o} value={o}>{o.replace(/_/g, " ")}</option>)}
        </Select>
      );
      break;
    case "int":
    case "number":
      control = <NumberInput value={value ?? null} step={k.kind === "int" ? 1 : "any"} placeholder={def} onChange={onChange} />;
      break;
    case "tags":
      control = <TagInput value={value ?? []} onChange={onChange} placeholder="Enter or comma to add" />;
      break;
    case "enumset":
      control = (
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
          {k.options!.map((o) => <Check key={o} checked={(value ?? []).includes(o)} onChange={(on) => onChange(on ? [...(value ?? []), o] : (value ?? []).filter((x: string) => x !== o))}>{o.replace(/_/g, " ")}</Check>)}
        </div>
      );
      break;
    case "kv":
      control = <KeyValueEditor value={value} onChange={(v) => onChange(Object.keys(v).length ? v : undefined)} />;
      break;
    case "json":
      control = <JsonField value={value} onChange={onChange} />;
      break;
    default:
      control = <Input value={value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value)} placeholder={def} onChange={(e) => onChange(k.kind === "any" ? typed(e.target.value) : e.target.value)} />;
  }
  return <Field label={label} hint={hint} className={wide ? "sm:col-span-2" : undefined}>{control}</Field>;
}

/** Structured values with no simpler form (a JSON schema, an ordering list), typed as JSON. */
function JsonField({ value, onChange }: { value: any; onChange: (v: any) => void }) {
  const [text, setText] = useState(value == null ? "" : JSON.stringify(value, null, 2));
  const [bad, setBad] = useState(false);
  return (
    <div>
      <textarea
        rows={4} value={text} spellCheck={false}
        onChange={(e) => {
          setText(e.target.value);
          if (!e.target.value.trim()) { setBad(false); onChange(undefined); return; }
          try { onChange(JSON.parse(e.target.value)); setBad(false); } catch { setBad(true); }
        }}
        className={cx("mono w-full rounded-lg border bg-panel px-2.5 py-1.5 text-[12.5px] shadow-[var(--shadow-card)] focus:ring-3 focus:ring-info/15 focus:outline-none", bad ? "border-fail" : "border-line focus:border-info")}
      />
      {bad && <p className="mt-1 text-[12px] text-fail">Not valid JSON yet.</p>}
    </div>
  );
}
