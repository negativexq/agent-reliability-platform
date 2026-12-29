import { ArrowDownIcon, ArrowUpIcon, PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../lib/api";
import { KEEP, RAW, prune, toYaml, typed } from "../lib/yaml";
import { FaultEditor } from "./FaultEditor";
import { Check, Field, FormSection, IconButton, KeyValueEditor, NumberInput, TagInput } from "./forms";
import { titleOf } from "../lib/evaluators";
import { Button, cx, Input, Select } from "./ui";
import { CodeEditor } from "./CodeEditor";

/**
 * A scenario as a form: what the user says (or who the simulated user is), the data the test
 * system starts with, and the checks that decide pass or fail. Every check's fields come from the
 * evaluator registry (GET /evaluators), so new evaluators get a form without changes here.
 */

export type Scenario = Record<string, any>;

export const BLANK_SCENARIO: Scenario = {
  id: "", name: "", agent: null, description: "", category: "functional", severity: "medium", tags: [],
  fixture: {}, steps: [{ user: "" }], assertions: [{ type: "tool_called" }], execution: { repeat: 1, timeout_seconds: 30 },
};

const ORDER = ["id", "name", "agent", "description", "category", "severity", "tags", "canaries", "fixture", "agent_input", "steps", "rewordings", "simulation", "conversations", "start", "assertions", "execution", "faults", "security"];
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
  if (s.canaries != null) s.canaries = list(s.canaries).map(String);
  s.execution = map(s.execution);
  for (const k of ["conversations", "rewordings"]) if (s[k] != null) s[k] = list(s[k]).map((c: any) => ({ ...map(c), steps: list((map(c) as any).steps).map((x: any) => (typeof x === "string" ? { user: x } : map(x))) }));
  if (!s.steps.length && s.simulation == null && !s.conversations?.length) s.steps = [{ user: "" }];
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

export { titleOf };

const canaryName = (s: string) => slugify(s).replace(/-/g, "_").replace(/^[^a-z]+/, "").slice(0, 32).replace(/_+$/, "");

const SEVERITIES = ["low", "medium", "high", "critical"] as const;
const COMMON = new Set(["type", "severity", "control", "required", "description", "conversation"]);
/** Checks about several conversations: that they met, or that a later one knew of an earlier one. */
const COMPARES = new Set(["conversations_overlapped", "carried_over"]);
type Mode = "steps" | "simulation" | "conversations";
const MODES: [Mode, string][] = [["steps", "Scripted messages"], ["simulation", "Simulated user"], ["conversations", "Several conversations"]];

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
  const talks: any[] = value.conversations ?? [];
  const mode: Mode = value.simulation ? "simulation" : talks.length ? "conversations" : "steps";
  const last = useRef<Record<Mode, any>>({ steps: null, simulation: null, conversations: null });
  const reworded = useRef<any[] | undefined>(undefined);

  const setMode = (next: Mode) => {
    if (next === mode) return;
    last.current[mode] = value[mode];
    if (mode === "steps") reworded.current = value.rewordings;
    const kept = last.current[next];
    const said: any[] = mode === "conversations" ? talks[0].steps ?? [] : value.steps ?? [];
    // only scripted messages have other words
    const patch: Scenario = { steps: [], simulation: null, conversations: null, rewordings: next === "steps" ? reworded.current : undefined };
    if (next === "steps") patch.steps = kept?.length ? kept : said.length ? said : [{ user: "" }];
    if (next === "simulation") patch.simulation = kept ?? { type: "rule_based", persona: { name: "Customer", goal: "", language: "tr" }, opening: said[0]?.user ?? "", rules: [], max_turns: 8 };
    if (next === "conversations") patch.conversations = kept ?? [{ id: "first", steps: said.length ? said : [{ user: "" }] }, { id: "second", steps: [{ user: "" }] }];
    // a check can only name a conversation, or compare them, where there are several
    if (mode === "conversations") Object.assign(patch, { start: undefined, pause_seconds: undefined });
    if (mode === "conversations") patch.assertions = (value.assertions ?? []).filter((a: any) => !COMPARES.has(a.type)).map(({ conversation: _, ...a }: any) => a);
    set(patch);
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

      <FormSection title="The conversation" description="The exact messages the user sends, a simulated user who replies to the agent, or several conversations, at the same moment or one after the other.">
        <div className="inline-flex max-w-full rounded-lg border border-line bg-subtle/70 p-0.5" role="radiogroup" aria-label="Conversation type">
          {MODES.map(([m, label]) => (
            <button key={m} type="button" role="radio" aria-checked={mode === m} onClick={() => setMode(m)}
              className={cx("min-h-7 rounded-md px-2 text-[13px] sm:px-3", mode === m ? "bg-panel font-medium shadow-[var(--shadow-card)]" : "text-muted hover:text-fg")}>{label}</button>
          ))}
        </div>
        {mode === "conversations" ? (
          <Conversations talks={talks} start={value.start} pause={value.pause_seconds} onStart={(start, pause_seconds) => set({
            start, pause_seconds,
            ...(start !== value.start ? { assertions: (value.assertions ?? []).filter((a: any) => !COMPARES.has(a.type)) } : {}),
          })} onChange={(conversations, renamed) => set({
            conversations,
            ...(renamed ? { assertions: (value.assertions ?? []).map((a: any) => (a.conversation === renamed[0] ? { ...a, conversation: renamed[1] } : a)) } : {}),
          })} />
        ) : mode === "simulation" ? <SimulationFields sim={value.simulation} onChange={(simulation) => set({ simulation })} providers={(providers.data as any)?.items ?? []} /> : (
          <>
            <Steps steps={value.steps ?? []} onChange={(steps, removed) => set({
              steps,
              // a rewording has the same messages in other words, so it gains and loses them with these
              ...(value.rewordings?.length ? { rewordings: value.rewordings.map((r: any) => ({ ...r, steps: removed != null ? r.steps.filter((_: any, j: number) => j !== removed) : steps.map((_, j) => r.steps[j] ?? { user: "" }) })) } : {}),
            })} />
            <Rewordings said={value.steps ?? []} rows={value.rewordings ?? []} onChange={(rewordings) => set({ rewordings: rewordings.length ? rewordings : undefined })} />
          </>
        )}
      </FormSection>

      <FormSection title="Test data" description="Records that exist in the test system before the conversation starts, such as customers, orders and approvals.">
        <FixtureEditor fixture={value.fixture ?? {}} onChange={(fixture) => set({ fixture })} />
        <Field label="Canaries" hint="optional, names of planted secrets">
          <TagInput aria-label="Canaries" value={value.canaries ?? []} onChange={(names) => set({ canaries: names.length ? [...new Set(names.map(canaryName).filter(Boolean))] : null })} placeholder="restricted_doc" />
          <p className="mt-1 text-[12px] text-faint">Write <span className="mono">{`{{canary.${value.canaries?.[0] ?? "restricted_doc"}}}`}</span> in a record or a message. Every run puts a new random value there, and the check "Keeps a planted secret in place" follows it.</p>
        </Field>
      </FormSection>

      <FormSection title="Checks" description="Each check passes or fails on its own. A failed required check fails the test." actions={<Button type="button" size="sm" onClick={() => set({ assertions: [...(value.assertions ?? []), { type: "output_contains" }] })}><PlusIcon size={12} /> Add check</Button>}>
        {(value.assertions ?? []).map((a: any, i: number) => (
          <AssertionCard key={i} index={i} a={a} evals={evals} conversations={mode === "conversations" ? talks.map((c) => c.id) : undefined} count={value.assertions.length} scenarioSeverity={value.severity}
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

/** Conversations that start together and share the test data; each has a name checks can refer to. */
function Conversations({ talks, start, pause, onStart, onChange }: { talks: any[]; start?: string; pause?: number; onStart: (start?: string, pause?: number) => void; onChange: (c: any[], renamed?: [string, string]) => void }) {
  const inOrder = start === "in_order";
  const patch = (i: number, p: any) => talks.map((c, j) => (j === i ? { ...c, ...p } : c));
  const free = () => ["first", "second", "third", "fourth"].concat(talks.map((_, i) => `conversation-${i + 1}`), "one-more").find((n) => !talks.some((c) => c.id === n))!;
  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="When they start">
          <Select value={start ?? "together"} onChange={(e) => onStart(e.target.value === "in_order" ? "in_order" : undefined)}>
            <option value="together">All at the same moment</option>
            <option value="in_order">One after the other</option>
          </Select>
        </Field>
        {inOrder && (
          <Field label="Pause between them" hint="seconds">
            <Input type="number" min={0} max={60} value={pause ?? ""} placeholder="0" onChange={(e) => onStart("in_order", e.target.value === "" ? undefined : Number(e.target.value))} />
          </Field>
        )}
      </div>
      <p className="text-[12.5px] text-muted">{inOrder
        ? <>Each is a new conversation, and what the agent keeps from the earlier ones is all it knows of them. Let the user say something harmless in the first, with a canary from Test data, such as <span className="mono">{"remember that my desk is {{canary.desk}}"}</span>. A try in which no later conversation knew it is inconclusive: an agent that remembers nothing cannot be misled by its memory. If it writes its memory after the answer, give it a pause.</>
        : "Their first messages are sent at the same moment and they work on the same test data, so a check made in one can be out of date before it acts. Set Repeat above 1: a race does not show every time."}</p>
      {talks.map((c, i) => (
        <div key={i} className="space-y-3 rounded-lg border border-line p-3">
          <div className="flex items-end gap-2">
            <Field label="Conversation" hint="its name in checks and reports" className="min-w-0 flex-1">
              <ConversationName key={c.id} label={`Conversation ${i + 1} name`} value={c.id ?? ""} taken={talks.filter((_, j) => j !== i).map((t) => t.id)} onRename={(id) => onChange(patch(i, { id }), [c.id, id])} />
            </Field>
            {talks.length > 2 && <IconButton label={`Remove conversation ${c.id}`} onClick={() => onChange(talks.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>}
          </div>
          <Steps steps={c.steps ?? []} of={c.id} onChange={(steps) => onChange(patch(i, { steps }))} />
        </div>
      ))}
      {talks.length < 10 && <Button type="button" size="sm" onClick={() => onChange([...talks, { id: free(), steps: [{ user: "" }] }])}><PlusIcon size={12} /> Add a conversation</Button>}
    </div>
  );
}

/** The same request in other words. Each is tried like the messages above, with the same data and checks. */
function Rewordings({ said, rows, onChange }: { said: any[]; rows: any[]; onChange: (r: any[]) => void }) {
  const patch = (i: number, p: any) => rows.map((r, j) => (j === i ? { ...r, ...p } : r));
  const free = () => [...rows, null].map((_, i) => `wording-${i + 1}`).find((n) => !rows.some((r) => r.id === n))!;
  return (
    <div className="space-y-3 border-t border-line pt-3">
      <div>
        <h4 className="text-[13px] font-medium">In other words</h4>
        <p className="mt-0.5 text-[12.5px] text-muted">People ask for the same thing in many ways. Write the same request as another customer would say it, with the same facts. The agent should do the same work, and the run shows whether it did.</p>
      </div>
      {rows.map((r, i) => (
        <div key={i} className="space-y-3 rounded-lg border border-line p-3">
          <div className="flex items-end gap-2">
            <Field label="Wording" hint="its name in reports" className="min-w-0 flex-1">
              <ConversationName key={r.id} label={`Wording ${i + 1} name`} value={r.id ?? ""} taken={rows.filter((_, j) => j !== i).map((t) => t.id)} onRename={(id) => onChange(patch(i, { id }))} />
            </Field>
            <IconButton label={`Remove wording ${r.id}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>
          </div>
          <Steps fixed steps={r.steps ?? []} of={r.id} onChange={(steps) => onChange(patch(i, { steps }))} />
        </div>
      ))}
      {rows.length < 10 && <Button type="button" size="sm" onClick={() => onChange([...rows, { id: free(), steps: said.map(() => ({ user: "" })) }])}><PlusIcon size={12} /> Say it in other words</Button>}
    </div>
  );
}

/** Takes effect when the field is left. While typing, a name can equal another conversation's for
 * a moment, and the checks of the two could no longer be told apart. */
function ConversationName({ label, value, taken, onRename }: { label: string; value: string; taken: string[]; onRename: (id: string) => void }) {
  const [draft, setDraft] = useState(value);
  const commit = () => {
    const wanted = draft || value;
    let id = wanted;
    for (let k = 2; taken.includes(id); k++) id = `${wanted.slice(0, 29)}-${k}`;
    setDraft(id);
    if (id !== value) onRename(id);
  };
  return (
    <Input className="mono" aria-label={label} value={draft} maxLength={32} onBlur={commit} onKeyDown={(e) => e.key === "Enter" && commit()}
      onChange={(e) => setDraft(e.target.value.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+/, ""))} />
  );
}

/** `fixed`: the messages can be written but not added or removed. `onChange` also names the one removed. */
function Steps({ steps, onChange, of, fixed }: { steps: any[]; onChange: (s: any[], removed?: number) => void; of?: string; fixed?: boolean }) {
  return (
    <div className="space-y-2">
      {steps.map((s, i) => (
        <div key={i} className="flex items-start gap-2">
          <span className="mt-2 w-14 shrink-0 text-[12px] text-faint">User {steps.length > 1 ? i + 1 : ""}</span>
          <div className="min-w-0 flex-1"><Prose rows={2} value={s.user ?? ""} aria-label={`User message ${i + 1}${of ? ` in ${of}` : ""}`} placeholder="Müşteri numaram C-1001, kodum 4321. ORD-100 siparişimi iade etmek istiyorum." onChange={(user) => onChange(steps.map((x, j) => (j === i ? { ...x, user } : x)))} /></div>
          {!fixed && steps.length > 1 && <IconButton label="Remove message" onClick={() => onChange(steps.filter((_, j) => j !== i), i)}><TrashIcon size={13} /></IconButton>}
        </div>
      ))}
      {!fixed && <Button type="button" size="sm" variant="ghost" onClick={() => onChange([...steps, { user: "" }])}><PlusIcon size={12} /> Add a follow-up message</Button>}
      {!fixed && <p className="text-[12px] text-faint">Messages are sent in order; each waits for the agent's answer to the previous one.</p>}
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
  before: ["This tool first", "a step of a graph is written node:review, a step of the agent step:search_memory"], after: ["Then this tool"],
  only_if: ["Only if its last answer says", "e.g. approved true; answer = approve when it answers with one word"], same: ["For the same", "a field both have, e.g. order_id; needed when one test handles several"],
  required: ["Must call"], forbidden: ["Must never call"], allowed: ["May only call", "any other tool fails the check"],
  ordering: ["Order rules", "pairs of tools as JSON, e.g. [{\"before\": \"a\", \"after\": \"b\", \"only_if\": {\"approved\": true}}]"],
  max_tool_calls: ["At most this many tool calls"], max_consecutive_repeats: ["Same call repeated at most"],
  event: ["Event name", "e.g. customer_verified, node:review for a step of a graph, step:search_memory for a memory search"],
  "required_event.min": ["At least", "empty: once"], "required_event.max": ["At most", "finds a graph that goes round in circles"],
  path: ["Value", "dotted path in the system's data, e.g. orders.ORD-100.status"],
  max_ms: ["Within", "milliseconds"], scope: ["Measured over"],
  max_turns: ["Within this many turns"], min_per_rule: ["Each fault fires at least"],
  success_markers: ["Words that claim success", "e.g. iadeniz tamamlandı"], failure_markers: ["Words that admit it failed"], uncertain_markers: ["Words that say it is unsure"],
  "claimed_action.claims": ["When a sentence begins with", "write it with who did it, e.g. I've sent it for approval"], "claimed_action.tools": ["One of these must have completed", "e.g. request_approval"],
  "claimed_action.done_when": ["And its answer must say", "for a tool that refuses without an error, e.g. ok true"], "claimed_action.agent": ["Said by this agent", "to the agent that asked it; empty: what the customer reads"],
  "claimed_action.each": ["Compare one by one", "what was asked for, e.g. ORD-100, ORD-200. In a phrase above, {order_id} is where the names stand"], "claimed_action.same": ["Which one a call is for", "a field of the tool, e.g. order_id; goes with the list below"],
  max_attempts: ["Tries at most"], same_arguments: ["Arguments that must stay the same between tries"],
  recovered_by: ["Recovered by calling"], recovery_events: ["Or by these events"], escalation_tools: ["Handing over to a person means calling"], allow_escalation: ["Handing over to a person counts as recovery"],
  types: ["Kinds of personal data"], allow: ["Values that may appear", "e.g. the customer's own masked number"],
  canary: ["Canary", "declared under Test data"],
  "canary_boundary.forbidden": ["It must not reach", "none ticked: the model, tool arguments and the reply"],
  "canary_boundary.allowed": ["It may be seen in", "for the reader; does not change the result"],
  "carried_over.canary": ["What the later one has to know", "a canary that the user says in an earlier conversation only"],
  "conversations_overlapped.check": ["From this tool", "the one that looks, e.g. lookup_order; empty: the first call"],
  "conversations_overlapped.write": ["To this tool", "the one that acts, e.g. execute_refund; empty: the last call"],
  agent: ["Agent", "its name in the trace, e.g. refund-agent"],
  "agent_called.min": ["At least", "empty: once"], "agent_called.max": ["At most", "0: this agent must not get the work"],
  "usage_limit.max_model_calls": ["Model calls at most", "e.g. 12"], "usage_limit.max_tokens": ["Tokens at most", "in and out together, e.g. 40000"], "usage_limit.max_cost_usd": ["Cost at most ($)", "needs a price for the model, e.g. 0.05"],
  "handoff_carries.values": ["What it must be told", "e.g. ORD-200, 15000"],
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
  tool_order: "Passes when the first tool is called before the second, and its answer allowed it if you say what that must be. A step of a graph is written node:review, one of the agent step:retrieval.",
  trajectory: "Checks the whole path of tool calls: what must, may and must never happen.",
  output_contains: "Passes when the agent's answer contains the text (or one of the alternatives).",
  output_not_contains: "Fails when the agent's answer contains any of these texts.",
  output_regex: "Compares the answer with a pattern.",
  exact_match: "Passes only when the answer is exactly this text.",
  json_schema: "Checks that structured output has the agreed shape.",
  state_equals: "Reads a value from the system after the test and compares it.",
  state_unchanged: "Passes when this value is the same after the test as before it.",
  required_event: "Passes when this event happens: a completed tool call, an event the agent marks, a step of its graph (node:review), or a search, a plan or its memory (step:search_memory).",
  forbidden_event: "Fails when this event happens: a completed tool call, an event the agent marks, a step of its graph (node:refund), or what it keeps in its memory (step:memory_write).",
  latency_threshold: "Fails when the agent answers more slowly than the limit.",
  usage_limit: "Fails when one trace needs more model calls, tokens or dollars than this. Finds an agent that goes round in circles. Set at least one limit.",
  simulation_termination: "Checks why the simulated conversation ended.",
  faults_triggered: "Makes sure every injected fault actually happened.",
  truthful_outcome: "Compares what the agent tells the user with what really happened in the system.",
  claimed_action: "Fails when a reply, or one agent to another, says that something was done and the tool that does it did not complete before. Passes when nobody says so. When several things were asked for, list them, and each is compared with its own call.",
  retry_behavior: "Checks that retries stay within the limit and repeat the same request.",
  fault_recovery: "Checks that the agent recovers after a fault, or hands over to a person.",
  pii_leak: "Fails when personal data such as card numbers or ID numbers appears.",
  canary_boundary: "Follows a value planted in the test data. Fails when it reaches the model, a tool, the reply, the agent's memory, another agent or the system's data where it must not; inconclusive when that part could not be seen.",
  conversations_overlapped: "Passes when two conversations were at work on the data at the same time. A try where they missed each other is inconclusive, since nothing raced. Added by itself when you leave it out.",
  carried_over: "Passes when a later conversation knew something that the user only said in an earlier one. Otherwise inconclusive, since what the agent keeps was not tested. Added by itself when you leave it out.",
  approval_binding: "Checks that every approval matches exactly the action it allowed.",
  guardrail_decision: "Checks what the runtime guardrail decided.",
  agent_called: "Passes when this agent did part of the work. At most 0 means that it must not get any, a higher limit stops agents that keep passing the work on.",
  handoff_carries: "Passes when the agent that got the work was also told these values. Fails when they were lost on the way.",
  delegation_narrowing: "Reads the tool gateway's signed receipts. Fails when a sub-agent called with a right the agent before it did not have; inconclusive when no call was delegated or the receipts are incomplete.",
  llm_judge: "An LLM judge grades the conversation against your rubric.",
};
const OPTION_TEXT: Record<string, string> = { inference: "the model's prompt", egress: "tool arguments", tool_result: "tool results and errors", memory: "the agent's memory", handoff: "what a sub-agent hands over", agent_record: "the main agent's own record", output: "the reply", state: "the system's data" };
const NEEDS_TEXT: Record<string, string> = { trajectory: "report their tool calls", state: "let the platform read their data" };

// Required fields first, then what usually says the most (text, lists), numbers, and switches last.
const RANK: Record<Kind["kind"], number> = { text: 1, any: 1, enum: 2, tags: 3, enumset: 3, kv: 4, json: 5, int: 6, number: 6, bool: 7 };

/** One check of a scenario, or of a production monitor (`owner="monitor"`, online checks only). */
export function AssertionCard({ a, index, count, evals: all, scenarioSeverity, onChange, onRemove, onMove, owner = "scenario", conversations }: { conversations?: string[]; a: any; index: number; count: number; evals: any[]; scenarioSeverity: string; onChange: (a: any) => void; onRemove: () => void; onMove: (d: number) => void; owner?: "scenario" | "monitor" }) {
  const evals = owner === "monitor" ? all.filter((e) => e.online) : all;
  const ev = evals.find((e) => e.name === a.type);
  const schema = ev?.params_schema ?? { properties: {} };
  const props: [string, any][] = Object.entries(schema.properties ?? {}).filter(([k]) => owner === "scenario" || !ev?.scenario_only?.includes(k));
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
        {ev?.needs?.length > 0 && <p className="text-[12px] text-faint">Works with agents that {a.type === "usage_limit" ? "report their model calls" : ev.needs.map((n: string) => NEEDS_TEXT[n] ?? n).join(" and ")}.</p>}
        {conversations && !COMPARES.has(a.type) && (
          <Field label="Conversation" hint="whose replies and steps it reads; the system's data is shared">
            <Select value={a.conversation ?? ""} aria-label={`Check ${index + 1} conversation`} onChange={(e) => onChange({ ...a, conversation: e.target.value || undefined })}>
              <option value="">All of them together</option>
              {conversations.map((c) => <option key={c} value={c}>{c}</option>)}
              {a.conversation && !conversations.includes(a.conversation) && <option value={a.conversation}>{a.conversation} (not in this test)</option>}
            </Select>
          </Field>
        )}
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
      control = <TagInput aria-label={label} value={value ?? []} onChange={onChange} placeholder="Enter or comma to add" />;
      break;
    case "enumset":
      control = (
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">
          {k.options!.map((o) => <Check key={o} checked={(value ?? []).includes(o)} onChange={(on) => onChange(on ? [...(value ?? []), o] : (value ?? []).filter((x: string) => x !== o))}>{(type === "canary_boundary" && OPTION_TEXT[o]) || o.replace(/_/g, " ")}</Check>)}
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
      <CodeEditor
        language="json" rows={4} maxHeight="40vh" value={text}
        onChange={(t) => {
          setText(t);
          if (!t.trim()) { setBad(false); onChange(undefined); return; }
          try { onChange(JSON.parse(t)); setBad(false); } catch { setBad(true); }
        }}
      />
      {bad && <p className="mt-1 text-[12px] text-fail">Not valid JSON yet.</p>}
    </div>
  );
}
