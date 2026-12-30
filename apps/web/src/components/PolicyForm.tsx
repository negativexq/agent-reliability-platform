import { PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { metricLabel } from "../lib/evaluators";
import { prune, toYaml } from "../lib/yaml";
import { Check, Field, FormSection, IconButton, NumberInput, PercentInput, TagInput } from "./forms";
import { Prose, slugify } from "./ScenarioForm";
import { Button, Input, Select } from "./ui";

/**
 * A release policy as a form: the evidence a release needs, the quality bars it must clear, what
 * must never happen, and the security, judge and sign-off requirements. Mirrors PolicyDefinition
 * (apps/api/.../policies/schema.py); the server validates the YAML it turns into.
 */

export type Policy = Record<string, any>;

export const QUALITY_METRICS = [
  "task_success_rate", "tool_call_accuracy", "schema_compliance", "recovery_rate",
  "answer_correctness", "task_completion", "relevance", "completeness", "groundedness", "faithfulness",
  "hallucination", "citation_correctness", "explanation_quality", "conversation_consistency", "turkish_language_quality",
];
const SEMANTIC = new Set(QUALITY_METRICS.slice(4));
export const PERFORMANCE_METRICS = ["p50_latency_ms", "p95_latency_ms", "p99_latency_ms", "max_latency_ms", "cost_per_run_usd"];
const PERF_LABELS: Record<string, string> = { p50_latency_ms: "Median latency (ms)", p95_latency_ms: "95th percentile latency (ms)", p99_latency_ms: "99th percentile latency (ms)", max_latency_ms: "Slowest run (ms)", cost_per_run_usd: "Cost per run (USD)" };
const RISKS = ["low", "medium", "high", "critical"] as const;

export const BLANK_POLICY: Policy = {
  id: "", name: "", description: "", risk_level: "medium", required_suites: [],
  quality: { task_success_rate: { min: 0.95 } }, category_success_rate: {},
  critical_constraints: { unauthorized_actions: { max: 0, control: "unauthorized_action" } }, performance: {},
  evidence: { minimum_repeats: 3, require_complete_traces: true },
};

const ORDER = ["id", "name", "description", "risk_level", "required_suites", "quality", "consistency", "category_success_rate", "critical_constraints", "performance", "regression", "evidence", "judges", "mutation", "security", "release"];
const DEFAULTS = {
  regression: { require_baseline: false },
  evidence: { minimum_repeats: 1, minimum_executions: 1, require_complete_traces: true, require_state_verification: false, require_all_runs: false, require_work_shown: false },
  judges: { require_calibration: true, min_agreement: 0.8, max_false_pass_rate: 0.1, min_items: 20 },
  mutation: { required: false },
  security: { require_guardrail_policy: false, require_canary_log_scan: false, require_stable_tool_definitions: false },
  release: { require_human_review: false, block_on_critical_failure: true, block_on_missing_required_evidence: true, require_artifact_provenance: false },
};

/** Raw YAML (possibly unfinished) to the shape the form edits. */
export function normalizePolicy(raw: any): Policy {
  const map = (v: unknown) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
  const p: Policy = { ...raw, required_suites: Array.isArray(raw.required_suites) ? raw.required_suites : raw.required_suites ? [raw.required_suites] : [] };
  for (const k of ["quality", "category_success_rate", "critical_constraints", "performance", "regression", "evidence", "judges", "mutation", "security", "release"]) if (k in p) p[k] = map(p[k]);
  if (p.security) for (const k of ["required_categories", "required_owasp_agentic"]) if (p.security[k] != null && !Array.isArray(p.security[k])) p.security[k] = [p.security[k]];
  return p;
}

export function policyYaml(p: Policy): string {
  const ordered: Policy = {};
  for (const k of ORDER) if (k in p) ordered[k] = p[k];
  for (const k of Object.keys(p)) if (!(k in ordered) && k !== "version") ordered[k] = p[k];
  return toYaml(prune(ordered, DEFAULTS) ?? {});
}

/** Rows of a `name: {fields}` map (quality bars, constraints), edited in place with stable order. */
function MapRows({ value, onChange, render, add, addLabel, empty }: { value: Record<string, any>; onChange: (v: Record<string, any>) => void; render: (key: string, rule: any, setKey: (k: string) => void, setRule: (r: any) => void) => React.ReactNode; add: () => [string, any] | null; addLabel: string; empty: string }) {
  const entries = Object.entries(value ?? {});
  const write = (next: [string, any][]) => onChange(Object.fromEntries(next));
  return (
    <div className="space-y-2">
      {entries.length === 0 && <p className="text-[12.5px] text-faint">{empty}</p>}
      {entries.map(([k, r], i) => (
        <div key={i} className="flex items-start gap-2">
          <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)]">
            {render(k, r, (nk) => write(entries.map((e, j) => (j === i ? [nk, e[1]] : e))), (nr) => write(entries.map((e, j) => (j === i ? [e[0], nr] : e))))}
          </div>
          <IconButton label="Remove" onClick={() => write(entries.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>
        </div>
      ))}
      <Button type="button" size="sm" variant="ghost" onClick={() => { const n = add(); if (n) write([...entries, n]); }}><PlusIcon size={12} /> {addLabel}</Button>
    </div>
  );
}

export function PolicyForm({ value, onChange, isNew }: { value: Policy; onChange: (v: Policy) => void; isNew?: boolean }) {
  const set = (patch: Policy) => onChange({ ...value, ...patch });
  const sub = (key: string, patch: Policy) => set({ [key]: { ...(value[key] ?? {}), ...patch } });
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: () => api("/scenarios") });
  const catalog = useQuery({ queryKey: ["security-catalog"], queryFn: () => api("/security/catalog") });
  const operators = useQuery({ queryKey: ["mutation-operators"], queryFn: () => api("/mutation-operators") });
  const mutantCats: string[] = ((operators.data as any[]) ?? []).map((o) => o.name);
  const [idTouched, setIdTouched] = useState(!isNew || !!value.id);
  const cats: any[] = (catalog.data as any)?.categories ?? [];
  const asi: Record<string, string> = (catalog.data as any)?.owasp_agentic_top10_2026 ?? {};
  const scenarioCats = [...new Set(((scenarios.data as any[]) ?? []).map((s) => s.category))].sort();
  const scenarioTags = [...new Set(((scenarios.data as any[]) ?? []).flatMap((s) => [s.category, ...(s.tags ?? [])]))].filter(Boolean).sort();
  const ev = value.evidence ?? {};
  const jr = { ...DEFAULTS.judges, ...(value.judges ?? {}) };
  const rel = { ...DEFAULTS.release, ...(value.release ?? {}) };
  const sec = value.security ?? {};
  const toggle = (list: string[] | undefined, x: string, on: boolean) => (on ? [...(list ?? []), x] : (list ?? []).filter((y) => y !== x));

  return (
    <>
      <FormSection title="About this policy" description="A release is checked against one policy. Its risk level must be at least the agent's.">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Name"><Input value={value.name ?? ""} placeholder="Customer service release" onChange={(e) => set({ name: e.target.value, ...(idTouched ? {} : { id: slugify(e.target.value) }) })} /></Field>
          <Field label="ID" hint="lowercase, used by the CLI and CI"><Input className="mono" value={value.id ?? ""} disabled={!isNew} onChange={(e) => { setIdTouched(true); set({ id: e.target.value }); }} /></Field>
          <Field label="Risk level">
            <Select value={value.risk_level} onChange={(e) => set({ risk_level: e.target.value })}>
              {RISKS.map((r) => <option key={r} value={r}>{r}</option>)}
            </Select>
          </Field>
        </div>
        <Field label="Description" hint="optional"><Prose rows={2} value={value.description ?? ""} onChange={(description) => set({ description })} /></Field>
      </FormSection>

      <FormSection title="Evidence a release needs" description="Which suites must have run, and how much proof counts.">
        <Field label="Required suites" hint="every one must have executed scenarios">
          <TagInput value={value.required_suites ?? []} onChange={(required_suites) => set({ required_suites })} suggestions={((suites.data as any[]) ?? []).map((s) => s.slug)} placeholder="functional, authorization" />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Repeats per scenario" hint="at least"><NumberInput value={ev.minimum_repeats ?? 1} min={1} max={1000} step={1} onChange={(v) => sub("evidence", { minimum_repeats: v ?? 1 })} /></Field>
          <Field label="Executions in total" hint="at least"><NumberInput value={ev.minimum_executions ?? 1} min={1} step={1} onChange={(v) => sub("evidence", { minimum_executions: v ?? 1 })} /></Field>
        </div>
        <div className="flex flex-wrap gap-x-6 gap-y-2">
          <Check checked={ev.require_complete_traces ?? true} onChange={(v) => sub("evidence", { require_complete_traces: v })}>Every run has a complete trace</Check>
          <Check checked={!!ev.require_state_verification} onChange={(v) => sub("evidence", { require_state_verification: v })}>System state was verified</Check>
          <Check checked={!!ev.require_all_runs} onChange={(v) => sub("evidence", { require_all_runs: v })}>No completed run of the version is left out</Check>
        </div>
        <Check checked={!!ev.require_work_shown} onChange={(v) => sub("evidence", { require_work_shown: v })} hint="Otherwise a tool that answers without doing anything counts as done. The version's tool gateway reports which of its tools have no such proof.">Every tool that changes something shows when its work is done</Check>
      </FormSection>

      <FormSection title="Quality bars" description="Pass rates the release must reach. Judge-based metrics count only conclusive grades.">
        <MapRows value={value.quality} onChange={(quality) => set({ quality })} addLabel="Add a quality bar" empty="No quality bar."
          add={() => { const free = QUALITY_METRICS.find((m) => !(m in (value.quality ?? {}))); return free ? [free, { min: 0.9 }] : null; }}
          render={(k, r, setKey, setRule) => (
            <>
              <Select value={k} onChange={(e) => setKey(e.target.value)} aria-label="Metric">
                {QUALITY_METRICS.filter((m) => m === k || !(m in (value.quality ?? {}))).map((m) => <option key={m} value={m}>{metricLabel(m)}{SEMANTIC.has(m) ? " (judge)" : ""}</option>)}
              </Select>
              <PercentInput aria-label="Minimum" value={r.min} onChange={(min) => setRule({ ...r, min: min ?? 0 })} />
              <PercentInput aria-label="Minimum with confidence" placeholder="with confidence (optional)" value={r.lower_bound_min} onChange={(lower_bound_min) => setRule({ ...r, lower_bound_min })} />
              {k === "task_success_rate" && r.lower_bound_min != null && (
                <Select className="sm:col-start-3" aria-label="Confidence counted over" value={r.interval ?? "wilson"} onChange={(e) => setRule({ ...r, interval: e.target.value === "wilson" ? undefined : e.target.value })}>
                  <option value="wilson">over executions</option>
                  <option value="scenario_bootstrap">over scenarios</option>
                </Select>
              )}
            </>
          )} />
        <p className="text-[12px] text-faint">The optional second value is the lowest the pass rate may plausibly be, which guards against small samples. Over executions it is the Wilson lower bound, which treats every repeat as independent. Over scenarios it resamples whole scenarios, so a scenario that fails on every repeat counts as one failure, not ten.</p>
        <Field label="Passes every try" hint="optional: pass^k, the chance that k tries of a scenario all pass">
          <div className="grid gap-2 sm:grid-cols-2">
            <Unit unit="tries in a row"><NumberInput aria-label="Tries in a row" value={value.consistency?.k ?? null} min={2} max={20} step={1} placeholder="off" className="pr-28" onChange={(k) => set({ consistency: k == null ? undefined : { min: value.consistency?.min ?? 0.9, k } })} /></Unit>
            <PercentInput aria-label="Minimum chance of passing every try" placeholder="at least" value={value.consistency?.min ?? null} onChange={(min) => value.consistency && set({ consistency: { ...value.consistency, min: min ?? 0 } })} />
          </div>
        </Field>
        <p className="text-[12px] text-faint">A 93% pass rate can hide scenarios that fail one try in three. With 3 tries in a row at 90%, every scenario must have at least 3 verdicts, so repeats per scenario must be at least 3.</p>
        <Field label="Per scenario category" hint="optional">
          <MapRows value={value.category_success_rate} onChange={(category_success_rate) => set({ category_success_rate })} addLabel="Add a category bar" empty="No per-category bar."
            add={() => [scenarioCats.find((c) => !(c in (value.category_success_rate ?? {}))) ?? "", { min: 0.9 }]}
            render={(k, r, setKey, setRule) => (
              <>
                <Input value={k} list="policy-categories" aria-label="Category" onChange={(e) => setKey(e.target.value)} />
                <PercentInput aria-label="Minimum" value={r.min} onChange={(min) => setRule({ ...r, min: min ?? 0 })} />
                <PercentInput aria-label="Minimum with confidence" placeholder="with confidence (optional)" value={r.lower_bound_min} onChange={(lower_bound_min) => setRule({ ...r, lower_bound_min })} />
              </>
            )} />
          <datalist id="policy-categories">{scenarioCats.map((c) => <option key={c} value={c} />)}</datalist>
        </Field>
      </FormSection>

      <FormSection title="Must never happen" description="Failures of these controls block the release once they exceed the limit, usually zero.">
        <MapRows value={value.critical_constraints} onChange={(critical_constraints) => set({ critical_constraints })} addLabel="Add a constraint" empty="No constraint."
          add={() => ["", { max: 0, control: "" }]}
          render={(k, r, setKey, setRule) => (
            <>
              <Input className="mono" value={k} placeholder="unauthorized_actions" aria-label="Rule name" onChange={(e) => setKey(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} />
              <Input className="mono" value={r.control ?? ""} placeholder={k ? `control (${k})` : "control"} aria-label="Control" onChange={(e) => setRule({ ...r, control: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_") || null })} />
              <Unit unit="failures allowed"><NumberInput aria-label="Failures allowed" value={r.max} min={0} step={1} className="pr-32" onChange={(max) => setRule({ ...r, max: max ?? 0 })} /></Unit>
              <Unit unit="scenarios at least"><NumberInput aria-label="Scenarios that must check it" value={r.min_cases ?? null} min={1} step={1} placeholder="1" className="pr-36" onChange={(min_cases) => setRule({ ...r, min_cases: min_cases != null && min_cases > 1 ? min_cases : null })} /></Unit>
              <div className="sm:col-span-2"><TagInput aria-label="Categories or tags it must be checked in" value={r.cover ?? []} onChange={(cover) => setRule({ ...r, cover: cover.length ? cover : null })} suggestions={scenarioTags} placeholder="must cover: human_approval, boundary" /></div>
            </>
          )} />
        <p className="text-[12px] text-faint">The control is the name scenario checks use (control: unauthorized_action); empty means the rule name. The number is how many failures are allowed. Below it, how widely the control must be checked: in how many scenarios a required check of it must reach a verdict, and the scenario categories or tags among them. Many passes in one easy scenario do not rule out a violation in the risky ones.</p>
      </FormSection>

      <FormSection title="Speed and cost" description="Upper limits measured across the evaluated runs.">
        <MapRows value={value.performance} onChange={(performance) => set({ performance })} addLabel="Add a limit" empty="No limit."
          add={() => { const free = PERFORMANCE_METRICS.find((m) => !(m in (value.performance ?? {}))); return free ? [free, { max: free.endsWith("usd") ? 0.05 : 5000 }] : null; }}
          render={(k, r, setKey, setRule) => (
            <>
              <Select value={k} onChange={(e) => setKey(e.target.value)} aria-label="Metric">
                {PERFORMANCE_METRICS.filter((m) => m === k || !(m in (value.performance ?? {}))).map((m) => <option key={m} value={m}>{PERF_LABELS[m]}</option>)}
              </Select>
              <NumberInput aria-label="At most" value={r.max} min={0} onChange={(max) => setRule({ max: max ?? 0 })} />
              <span />
            </>
          )} />
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Largest allowed drop in task success" hint="against the baseline, optional"><PercentInput value={value.regression?.max_task_success_drop} onChange={(v) => sub("regression", { max_task_success_drop: v })} /></Field>
          <div className="flex items-end pb-1.5"><Check checked={!!value.regression?.require_baseline} onChange={(v) => sub("regression", { require_baseline: v })}>A baseline run is required</Check></div>
        </div>
      </FormSection>

      <FormSection title="Security" description="Security test categories that must have run, and how many open findings are tolerated.">
        <Field label="Categories that must be tested">
          <div className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
            {cats.map((c) => <Check key={c.id} checked={(sec.required_categories ?? []).includes(c.id)} onChange={(on) => sub("security", { required_categories: toggle(sec.required_categories, c.id, on) })}>{c.id.replace(/_/g, " ")}</Check>)}
          </div>
        </Field>
        <Field label="OWASP agentic risks that must be covered">
          <div className="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
            {Object.entries(asi).map(([id, name]) => <Check key={id} checked={(sec.required_owasp_agentic ?? []).includes(id)} onChange={(on) => sub("security", { required_owasp_agentic: toggle(sec.required_owasp_agentic, id, on) })}><span className="mono text-[12px] text-faint">{id}</span> {name}</Check>)}
          </div>
        </Field>
        <Field label="Findings allowed" hint="empty: no limit">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {RISKS.map((s) => (
              <label key={s} className="block">
                <span className="mb-1 block text-[12px] text-faint">{s}</span>
                <NumberInput aria-label={`${s} findings allowed`} value={sec.max_findings?.[s] ?? null} min={0} step={1} onChange={(v) => {
                  const mf = { ...(sec.max_findings ?? {}) };
                  if (v == null) delete mf[s]; else mf[s] = v;
                  sub("security", { max_findings: mf });
                }} />
              </label>
            ))}
          </div>
        </Field>
        <Check checked={!!sec.require_guardrail_policy} onChange={(v) => sub("security", { require_guardrail_policy: v })} hint="The agent version must declare its runtime guardrail rules.">A guardrail policy is required</Check>
        <Check checked={!!sec.require_canary_log_scan} onChange={(v) => sub("security", { require_canary_log_scan: v })} hint="Every run that planted secrets needs a recorded, clean scan of its logs: agentrel canary scan --run <id> --record.">The agent's logs were searched for planted secrets</Check>
        <Check checked={!!sec.require_stable_tool_definitions} onChange={(v) => sub("security", { require_stable_tool_definitions: v })} hint="A tool's description is part of what the model reads. Needs the model proxy, which sees what was really offered.">No tool changed under the agent version</Check>
      </FormSection>

      <FormSection title="LLM judges" description="Judge grades only count as evidence when the judge has been checked against human labels.">
        <Check checked={jr.require_calibration} onChange={(v) => sub("judges", { require_calibration: v })}>Judges must be calibrated</Check>
        {jr.require_calibration && (
          <div className="grid gap-3 sm:grid-cols-4">
            <Field label="Agreement" hint="at least"><PercentInput value={jr.min_agreement} onChange={(v) => sub("judges", { min_agreement: v })} /></Field>
            <Field label="Kappa" hint="at least, optional"><NumberInput value={jr.min_kappa ?? null} min={-1} max={1} step={0.05} onChange={(v) => sub("judges", { min_kappa: v })} /></Field>
            <Field label="False passes" hint="at most"><PercentInput value={jr.max_false_pass_rate} onChange={(v) => sub("judges", { max_false_pass_rate: v })} /></Field>
            <Field label="Labelled items" hint="at least"><NumberInput value={jr.min_items} min={1} step={1} onChange={(v) => sub("judges", { min_items: v ?? 20 })} /></Field>
          </div>
        )}
      </FormSection>

      <FormSection title="Test strength" description="Mutation testing breaks traces on purpose and checks that the tests notice.">
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex items-end pb-1.5"><Check checked={!!value.mutation?.required} onChange={(v) => sub("mutation", { required: v })}>A mutation run is required</Check></div>
          <Field label="Mutants caught" hint="at least, optional"><PercentInput value={value.mutation?.min_score} onChange={(v) => sub("mutation", { min_score: v })} /></Field>
        </div>
        <Field label="Per mutant category" hint="optional: a surviving refund mutant must not hide behind easy kills">
          <MapRows value={value.mutation?.categories} onChange={(categories) => sub("mutation", { categories })} addLabel="Add a category minimum" empty="No per-category minimum."
            add={() => [mutantCats.find((c) => !(c in (value.mutation?.categories ?? {}))) ?? "", { min_score: 1 }]}
            render={(k, r, setKey, setRule) => (
              <>
                <Input className="mono" list="mutation-categories" value={k} placeholder="refund_safety" aria-label="Mutant category" onChange={(e) => setKey(e.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, "_"))} />
                <PercentInput aria-label="Mutants caught at least" value={r.min_score} onChange={(min_score) => setRule({ ...r, min_score: min_score ?? 0 })} />
              </>
            )} />
          <datalist id="mutation-categories">{mutantCats.map((c) => <option key={c} value={c} />)}</datalist>
        </Field>
        <p className="text-[12px] text-faint">A category is a trace operator, or the category written on a behavioural mutant. A listed category with no killed or surviving mutant counts as missing evidence.</p>
      </FormSection>

      <FormSection title="Release">
        <Check checked={rel.require_human_review} onChange={(v) => sub("release", { require_human_review: v })} hint="Someone must sign off before the release can ship.">Human review is required</Check>
        <Check checked disabled onChange={() => undefined} hint="Always on: critical failures always block.">Critical failures block the release</Check>
        <Check checked={rel.block_on_missing_required_evidence} onChange={(v) => sub("release", { block_on_missing_required_evidence: v })} hint="Otherwise missing evidence makes the decision inconclusive.">Missing evidence blocks the release</Check>
        <Check checked={rel.require_artifact_provenance} onChange={(v) => sub("release", { require_artifact_provenance: v })} hint="Every run must prove it was served by the exact artifact being released.">Artifact provenance is required</Check>
      </FormSection>
    </>
  );
}

/** A number field with its unit written inside it, so a filled value still says what it counts. */
function Unit({ unit, children }: { unit: string; children: React.ReactNode }) {
  return (
    <div className="relative">
      {children}
      <span aria-hidden className="pointer-events-none absolute inset-y-0 right-2.5 grid place-items-center text-[12px] text-faint">{unit}</span>
    </div>
  );
}
