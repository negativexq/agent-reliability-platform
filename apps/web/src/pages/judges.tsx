import { type Phase, ProgressDialog, type Step } from "../components/ProgressDialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlayIcon as Play, PlugIcon as Plug, PlusIcon as Plus, StarIcon as Star, UploadSimpleIcon as Upload } from "@phosphor-icons/react";
import { PencilSimpleIcon, TrashIcon } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Check, Field, FormSection, IconButton, NumberInput } from "../components/forms";
import { Prose, slugify } from "../components/ScenarioForm";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  FileInput,
  Badge, Button, cx, DataTable, Dialog, Empty, ErrorState, FilterChips, Input, Json, KV, Label, Mono, PageHeader, Panel, Query, Select,
  Stat, Status, Tabs, Textarea, confirmAction,
} from "../components/ui";
import { api, post, put } from "../lib/api";
import { ago, dt, pct, short } from "../lib/format";
import { ApprovalBadge } from "../components/PolicyApproval";
import { TestApproval } from "../components/TestApproval";
import { CodeEditor } from "../components/CodeEditor";
import { useTab } from "../lib/useTab";

// ======================================================================== model providers

const EMPTY_PROVIDER = { slug: "", name: "", base_url: "", default_model: "", api_key_ref: "", structured_output: "json_schema", reasoning_effort: "", request_style: "chat", timeout_seconds: 60, input_price_per_mtok: "", output_price_per_mtok: "" };


/** 840 → "840 ms", 19399 → "19.4 s" so the value stays short in tight cells. */
const fmtLatency = (ms: number) => (ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`);
function ProviderTestDialog({ provider, result, onClose, onRetry }: { provider: any; result: any; onClose: () => void; onRetry: () => void }) {
  const pending = !result || result.pending;
  const reached = !pending && (result.ok || result.raw !== undefined || result.model);
  const phase: Phase = pending ? "running" : result.ok ? "success" : "failure";
  const steps: Step[] = [
    { label: <>Request sent to <span className="mono">{provider.base_url}</span></>, state: pending ? "active" : reached ? "done" : "fail", detail: !pending && !reached ? result.error : undefined },
    { label: <>Model <span className="mono">{result?.model ?? provider.default_model}</span> replied</>, state: pending ? "pending" : reached ? "done" : "skip", detail: reached && result.latency_ms != null ? `${fmtLatency(result.latency_ms)}${result.usage ? ` · ${result.usage.prompt_tokens} in / ${result.usage.completion_tokens} out tokens` : ""}` : undefined },
    { label: <>Reply is valid <span className="mono">{provider.structured_output}</span> output</>, state: pending ? "pending" : result.ok ? "done" : reached ? "fail" : "skip", detail: reached && !result.ok ? (result.error ?? "The reply was not the expected JSON object.") : undefined },
  ];
  return (
    <ProgressDialog
      open
      onClose={onClose}
      title={`Test ${provider.slug}`}
      phase={phase}
      headline={pending ? "Testing connection…" : result.ok ? "Connected" : "Connection failed"}
      subline={pending ? "Sending one small structured request, the same kind judges send." : result.ok ? "Judges and simulated users can use this provider." : "Judges using this provider will report INCONCLUSIVE until this is fixed."}
      steps={steps}
      actions={!pending && <Button onClick={onRetry}><Plug size={12} /> Test again</Button>}
    >
      {!pending && result.raw && <div><div className="mb-1 text-[12px] text-faint">Raw reply</div><pre className="mono max-h-40 overflow-auto rounded-lg border border-line bg-subtle/50 p-2.5 text-[11.5px] whitespace-pre-wrap">{result.raw}</pre></div>}
    </ProgressDialog>
  );
}

export function ProvidersPage() {
  const q = useQuery({ queryKey: ["providers"], queryFn: () => api("/model-providers") });
  const [edit, setEdit] = useState<any>(null);
  const [probe, setProbe] = useState<Record<string, any>>({});
  const [testing, setTesting] = useState<any>(null);
  const test = useMutation({
    mutationFn: (id: string) => post(`/model-providers/${id}/test`),
    onMutate: (id) => setProbe((p) => ({ ...p, [id]: { pending: true, started: Date.now() } })),
    onSuccess: (r, id) => setProbe((p) => ({ ...p, [id]: r })),
    onError: (e: any, id) => setProbe((p) => ({ ...p, [id]: { ok: false, error: e.message } })),
  });
  const runTest = (row: any) => { setTesting(row); test.mutate(row.id); };
  const openEdit = (r: any) => setEdit({ ...r, api_key_ref: r.api_key_ref ?? "", input_price_per_mtok: r.input_price_per_mtok ?? "", output_price_per_mtok: r.output_price_per_mtok ?? "" });
  return (
    <>
      <PageHeader
        title="Model providers"
        subtitle="The model servers used by LLM judges and simulated users, such as Ollama, vLLM or OpenAI."
        actions={<Button variant="primary" onClick={() => setEdit({ ...EMPTY_PROVIDER })}><Plus size={13} /> Add provider</Button>}
      />
      <Panel pad={false}>
        <Query q={q}>
          {(d: any) => (
            <DataTable<any> data={d.items} empty="No model providers. Semantic evaluators stay INCONCLUSIVE until a provider and judge exist." columns={[
              { header: "Provider", accessorKey: "slug", meta: { width: "10rem" }, cell: ({ row }) => <div className="min-w-0"><div className="mono truncate">{row.original.slug}</div><div className="truncate text-xs text-muted">{row.original.name}</div></div> },
              { header: "Endpoint", accessorKey: "base_url", cell: ({ row }) => <div className="min-w-0"><div className="mono truncate text-muted" title={row.original.base_url}>{row.original.base_url}</div><div className="mono truncate text-[11.5px] text-faint" title={row.original.api_key_ref ?? undefined}>key: {row.original.api_key_ref ?? "none"}</div></div> },
              { header: "Default model", accessorKey: "default_model", meta: { width: "9rem" }, cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
              { header: "Output", accessorKey: "structured_output", meta: { width: "9rem", hideBelow: "xl" }, cell: ({ row }) => <span className="flex flex-wrap gap-1"><Badge>{row.original.structured_output}</Badge>{row.original.reasoning_effort && <Badge tone="info">reasoning: {row.original.reasoning_effort}</Badge>}{row.original.request_style === "reasoning" && <Badge tone="info">reasoning model</Badge>}</span> },
              { header: "Price / 1M tok", id: "price", meta: { width: "8rem", hideBelow: "xl" }, cell: ({ row }) => row.original.input_price_per_mtok == null ? <span className="text-faint" title="Unknown cost is reported as unknown, never as zero">unknown</span> : <span className="tabular-nums">${row.original.input_price_per_mtok} / ${row.original.output_price_per_mtok}</span> },
              { header: "Connection", id: "probe", meta: { width: "9.5rem" }, cell: ({ row }) => {
                const p = probe[row.original.id];
                const dot = !p || p.pending ? null : p.ok ? "bg-pass" : "bg-fail";
                return (
                  <div className="flex items-center gap-2 whitespace-nowrap">
                    <Button size="sm" onClick={(e) => { e.stopPropagation(); runTest(row.original); }} disabled={p?.pending}><Plug size={11} /> {p?.pending ? "Testing…" : "Test"}</Button>
                    <span className="inline-flex w-[68px]">
                      {dot && (
                        <button onClick={(e) => { e.stopPropagation(); setTesting(row.original); }} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-0.5 text-[12px] text-muted tabular-nums hover:bg-subtle hover:text-fg" title={p.ok ? `Replied in ${Math.round(p.latency_ms)} ms. Show the last test result` : "Show the last test result"}>
                          <span className={cx("h-2 w-2 shrink-0 rounded-full", dot)} />{p.ok ? fmtLatency(p.latency_ms) : "failed"}
                        </button>
                      )}
                    </span>
                  </div>
                );
              } },
              { header: "", id: "edit", meta: { width: "3rem" }, cell: ({ row }) => (
                <button type="button" onClick={(e) => { e.stopPropagation(); openEdit(row.original); }} aria-label={`Edit ${row.original.slug}`} title="Edit provider" className="grid h-7 w-7 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fg">
                  <PencilSimpleIcon size={13} />
                </button>
              ) },
            ]} onRowClick={openEdit} />
          )}
        </Query>
      </Panel>
      <ModelPrices />
      {edit && <ProviderDialog value={edit} presets={q.data?.presets ?? []} onClose={() => setEdit(null)} />}
      {testing && <ProviderTestDialog provider={testing} result={probe[testing.id]} onClose={() => setTesting(null)} onRetry={() => runTest(testing)} />}
    </>
  );
}

/** USD per 1M tokens, as an operator writes it: no trailing zeros. */
const perM = (v: number) => v >= 0.01 && Number(v.toFixed(2)) === Number(v.toFixed(4)) ? `$${v.toFixed(2)}` : `$${Number(v.toFixed(4))}`;

/** What the models agents use cost. The traces of evaluations and of production are priced with
 *  these when they are recorded, and a release gate's cost rule reads that. */
function ModelPrices() {
  const q = useQuery<any[]>({ queryKey: ["model-prices"], queryFn: () => api("/model-prices") });
  const qc = useQueryClient();
  const [edit, setEdit] = useState<any>(null);
  const drop = useMutation({ meta: { success: "Price removed", errorToast: true }, mutationFn: (id: string) => api(`/model-prices/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["model-prices"] }) });
  return (
    <Panel className="mt-4" pad={false} title="Model prices"
      description="USD per 1M tokens for the models your agents call. A trace is priced when it is recorded; a model with no price leaves its cost unknown, never zero."
      actions={<Button size="sm" onClick={() => setEdit({ model: "", input_price_per_mtok: "", output_price_per_mtok: "" })}><Plus size={12} /> Add price</Button>}>
      <Query q={q}>
        {(rows: any[]) => (
          <DataTable<any> dense data={rows} empty="No prices yet. Add the models your agents call, e.g. gpt-4o-mini: a dated snapshot (gpt-4o-mini-2024-07-18) takes its base model's price." columns={[
            { header: "Model", accessorKey: "model", cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
            { header: "Input", id: "in", meta: { width: "5rem" }, cell: ({ row }) => <span className="tabular-nums">{perM(row.original.input_price_per_mtok)}</span> },
            { header: "Output", id: "out", meta: { width: "5rem" }, cell: ({ row }) => <span className="tabular-nums">{perM(row.original.output_price_per_mtok)}</span> },
            { header: "Set", id: "src", meta: { width: "9rem", hideBelow: "md" }, cell: ({ row }) => row.original.source === "price_list"
              ? <span className="block truncate text-muted" title={`${row.original.updated_by}, ${dt(row.original.updated_at)}`}>{ago(row.original.updated_at)}</span>
              : <span className="block truncate text-muted">provider <span className="mono">{row.original.source.replace("provider:", "")}</span></span> },
            { header: "", id: "a", meta: { width: "4.5rem" }, cell: ({ row }) => row.original.source === "price_list" && (
              <div className="flex justify-end gap-0.5">
                <button type="button" onClick={() => setEdit({ ...row.original })} aria-label={`Edit the price of ${row.original.model}`} className="grid h-7 w-7 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fg"><PencilSimpleIcon size={13} /></button>
                <button type="button" onClick={async () => { if (await confirmAction({ title: `Remove the price of ${row.original.model}?`, body: "Traces recorded from now on that use it have no cost, and a cost rule reading them is inconclusive. Costs already recorded stay.", confirmLabel: "Remove price" })) drop.mutate(row.original.id); }} aria-label={`Remove the price of ${row.original.model}`} className="grid h-7 w-7 place-items-center rounded-md text-faint hover:bg-subtle hover:text-fail"><TrashIcon size={13} /></button>
              </div>
            ) },
          ]} />
        )}
      </Query>
      {edit && <PriceDialog value={edit} onClose={() => setEdit(null)} />}
    </Panel>
  );
}

function PriceDialog({ value, onClose }: { value: any; onClose: () => void }) {
  const [v, setV] = useState<any>(value);
  const qc = useQueryClient();
  const save = useMutation({
    meta: { success: "Price saved" },
    mutationFn: () => put("/model-prices", { model: v.model.trim(), input_price_per_mtok: Number(v.input_price_per_mtok), output_price_per_mtok: Number(v.output_price_per_mtok) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["model-prices"] }); onClose(); },
  });
  const ok = v.model.trim() && v.input_price_per_mtok !== "" && v.output_price_per_mtok !== "" && Number(v.input_price_per_mtok) >= 0 && Number(v.output_price_per_mtok) >= 0;
  return (
    <Dialog open onClose={onClose} title={value.id ? `Price of ${value.model}` : "Add a model price"}>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (ok) save.mutate(); }}>
        <div><Label hint="as the agent's spans name it">Model</Label><Input aria-label="Model" className="mono" autoFocus={!value.id} readOnly={!!value.id} value={v.model} onChange={(e) => setV({ ...v, model: e.target.value })} placeholder="gpt-4o-mini" /></div>
        <div className="grid grid-cols-2 gap-3">
          <div><Label>Input $ / 1M tokens</Label><Input aria-label="Input $ / 1M tokens" type="number" min="0" step="any" autoFocus={!!value.id} value={v.input_price_per_mtok} onChange={(e) => setV({ ...v, input_price_per_mtok: e.target.value })} /></div>
          <div><Label>Output $ / 1M tokens</Label><Input aria-label="Output $ / 1M tokens" type="number" min="0" step="any" value={v.output_price_per_mtok} onChange={(e) => setV({ ...v, output_price_per_mtok: e.target.value })} /></div>
        </div>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2"><Button type="button" onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={!ok || save.isPending}>{save.isPending ? "Saving…" : "Save price"}</Button></div>
      </form>
    </Dialog>
  );
}

function ProviderDialog({ value, presets, onClose }: { value: any; presets: any[]; onClose: () => void }) {
  const [v, setV] = useState<any>(value);
  const qc = useQueryClient();
  const save = useMutation({ meta: { success: "Model provider saved" }, 
    mutationFn: () => {
      const num = (x: any) => (x === "" || x == null ? null : Number(x));
      const body = { ...v, api_key_ref: v.api_key_ref || null, reasoning_effort: v.reasoning_effort || null, timeout_seconds: Number(v.timeout_seconds), input_price_per_mtok: num(v.input_price_per_mtok), output_price_per_mtok: num(v.output_price_per_mtok) };
      for (const k of ["id", "created_by", "created_at", "updated_at", "kind"]) delete body[k];
      return v.id ? put(`/model-providers/${v.id}`, body) : post("/model-providers", body);
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["providers"] }); onClose(); },
  });
  const f = (k: string) => ({ value: v[k] ?? "", onChange: (e: any) => setV({ ...v, [k]: e.target.value }) });
  return (
    <Dialog open onClose={onClose} title={v.id ? `Edit ${v.slug}` : "Add model provider"} wide>
      {!v.id && presets.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5 text-xs text-muted">
          Presets:
          {presets.map((p: any) => <Button key={p.id} size="sm" onClick={() => setV({ ...v, slug: v.slug || `${p.id}-local`, name: v.name || p.name, base_url: p.base_url, default_model: p.model || v.default_model })}>{p.name}</Button>)}
        </div>
      )}
      <div className="grid grid-cols-2 gap-3">
        <div><Label>Slug</Label><Input {...f("slug")} disabled={!!v.id} placeholder="ollama-local" /></div>
        <div><Label>Name</Label><Input {...f("name")} /></div>
        <div className="col-span-2"><Label hint="…/v1, OpenAI-compatible">Base URL</Label><Input {...f("base_url")} placeholder="http://localhost:11434/v1" /></div>
        <div><Label>Default model</Label><Input {...f("default_model")} placeholder="qwen3.5:4b" /></div>
        <div><Label hint="secret:NAME → env AGENTREL_SECRET_NAME">API key reference</Label><Input {...f("api_key_ref")} placeholder="secret:OPENAI" /></div>
        <div><Label>Structured output</Label><Select {...f("structured_output")}><option value="json_schema">json_schema</option><option value="json_object">json_object</option><option value="prompt">prompt only</option></Select></div>
        <div><Label>Timeout (s)</Label><Input type="number" {...f("timeout_seconds")} /></div>
        <div className="col-span-2"><Label hint="sent as reasoning_effort; none = no thinking (much faster on local models, possibly less careful)">Reasoning effort</Label><Select {...f("reasoning_effort")}><option value="">not sent (model default)</option><option value="none">none</option><option value="low">low</option><option value="medium">medium</option><option value="high">high</option></Select></div>
        <div className="col-span-2"><Label hint="reasoning: OpenAI reasoning models (gpt-5, gpt-6, o-series) refuse temperature and max_tokens; they get max_completion_tokens with room for reasoning">Request style</Label><Select {...f("request_style")}><option value="chat">chat (temperature, max_tokens)</option><option value="reasoning">reasoning model (max_completion_tokens)</option></Select></div>
        <div><Label hint="optional">Input $ / 1M tokens</Label><Input type="number" step="0.01" {...f("input_price_per_mtok")} /></div>
        <div><Label hint="optional">Output $ / 1M tokens</Label><Input type="number" step="0.01" {...f("output_price_per_mtok")} /></div>
      </div>
      <p className="mt-3 text-xs text-faint">Keys are never stored here: only a reference resolved from the server environment. Changes are audit-logged. Admin role required.</p>
      {save.error && <div className="mt-3"><ErrorState error={save.error} /></div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>Save</Button></div>
    </Dialog>
  );
}

// ======================================================================== judges

const JUDGE_TEMPLATE = {
  slug: "", name: "", provider: "", model: "", rubric_version: "1",
  score_scale: { min: 1, max: 5 }, pass_threshold: 4, temperature: 0, max_tokens: 1200,
  guidelines: "", include_tool_calls: true, include_state_changes: true, examples: [],
};

export function JudgesPage() {
  const q = useQuery({ queryKey: ["judges"], queryFn: () => api("/judges") });
  const crit = useQuery({ queryKey: ["criteria"], queryFn: () => api("/judges/criteria") });
  const [create, setCreate] = useState(false);
  return (
    <>
      <PageHeader
        title="LLM judges"
        subtitle="AI graders that score answers against a rubric. A judge can only block a release after it has been checked against human labels."
        actions={<Button variant="primary" onClick={() => setCreate(true)}><Plus size={13} /> New judge</Button>}
      />
      <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Panel title="Judges" description="Latest version of each judge and its calibration." pad={false}>
          <Query q={q}>
            {(rows: any[]) => (
              <DataTable<any> data={rows} empty="No judges yet" rowHref={(r: any) => `/judges/${r.id}`} columns={[
                { header: "Judge", accessorKey: "slug", cell: ({ row }) => (
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 whitespace-nowrap"><span className="mono font-medium">{row.original.slug}</span><span className="mono text-faint">v{row.original.latest_version}</span>{row.original.is_default && <Badge tone="info"><Star size={10} /> default</Badge>}</div>
                    <div className="mono mt-0.5 truncate text-[11.5px] text-muted">{row.original.latest?.definition.provider} · {row.original.latest?.definition.model || "default model"}</div>
                  </div>
                ) },
                { header: "Pass threshold", id: "t", meta: { width: "8.5rem" }, cell: ({ row }) => { const d = row.original.latest?.definition; return d ? <span className="whitespace-nowrap tabular-nums">≥ {d.pass_threshold} <span className="text-faint">of {d.score_scale.min}–{d.score_scale.max}</span></span> : "—"; } },
                { header: "Calibration", id: "cal", meta: { width: "13rem" }, cell: ({ row }) => <div className="min-w-0"><CalibrationBadge run={row.original.latest_calibration} /></div> },
              ]} />
            )}
          </Query>
        </Panel>
        <Panel title={<span>Criteria <span className="mono font-normal text-faint">{crit.data?.prompt_version}</span></span>} description="What every judge scores, with its rubric.">
          <Query q={crit}>
            {(d: any) => (
              <ul className="divide-y divide-line">
                {d.criteria.map((c: any) => (
                  <li key={c.id} className="flex gap-2.5 py-2.5 first:pt-0 last:pb-0">
                    <span className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-cat-violet" aria-hidden />
                    <div className="min-w-0">
                      <div className="mono w-fit rounded bg-brand-soft/45 px-1.5 py-px text-[12px] font-semibold text-brand dark:bg-brand-soft/60">{c.id}</div>
                      <p className="mt-1 text-[12.5px] leading-snug text-muted">{c.rubric}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Query>
        </Panel>
      </div>
      {create && <JudgeDialog initial={JUDGE_TEMPLATE} onClose={() => setCreate(false)} />}
    </>
  );
}

/** What the current prompt does and an older one does not. */
function promptLacks(version: string): string[] {
  return [
    ...(["judge-v1", "judge-v2", "judge-v3"].includes(version) ? ["shows the judge the documents the agent looked up", "shows long tool results whole"] : []),
    "names each statement that nothing supports",
  ];
}

const inWords = (list: string[]) => (list.length < 2 ? list.join("") : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`);

/** The prompt a new judge gets. */
function useCurrentPrompt(): string | undefined {
  return useQuery({ queryKey: ["criteria"], queryFn: () => api("/judges/criteria") }).data?.prompt_version;
}

function CalibrationBadge({ run }: { run: any }) {
  if (!run) return <Badge tone="warn">uncalibrated</Badge>;
  const m = run.metrics ?? {};
  return (
    <Link to={`/calibration-runs/${run.id}`} onClick={(e) => e.stopPropagation()} className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-0.5 whitespace-nowrap hover:underline">
      <span className="tabular-nums">agree {pct(m.agreement?.rate, 0)}</span>
      <span className="tabular-nums text-muted">κ {m.kappa == null ? "—" : m.kappa.toFixed(2)}</span>
      <span className="tabular-nums text-muted">FP {pct(m.false_pass_rate?.rate, 0)}</span>
      <span className="text-faint">n={m.conclusive}</span>
    </Link>
  );
}

/**
 * A judge as a form: which model grades, the house rubric it applies, the score scale and the
 * pass mark, and a few graded examples. Saves the same definition the API takes (POST /judges).
 */
function JudgeDialog({ initial, onClose, locked }: { initial: any; onClose: () => void; locked?: boolean }) {
  const [d, setD] = useState<any>(() => ({ ...JUDGE_TEMPLATE, ...initial, score_scale: { ...JUDGE_TEMPLATE.score_scale, ...initial.score_scale }, examples: initial.examples ?? [] }));
  const [slugTouched, setSlugTouched] = useState(!!locked);
  const set = (patch: any) => setD((x: any) => ({ ...x, ...patch }));
  const providers = useQuery({ queryKey: ["providers"], queryFn: () => api("/model-providers") });
  const current = useCurrentPrompt();
  const items: any[] = (providers.data as any)?.items ?? [];
  const provider = items.find((p) => p.slug === d.provider);
  useEffect(() => { if (!d.provider && items[0]) set({ provider: items[0].slug }); }, [items.length]);
  const qc = useQueryClient();
  const nav = useNavigate();
  const save = useMutation({ meta: { success: "Judge version saved" },
    mutationFn: () => post("/judges", { ...d, model: d.model || null }),
    onSuccess: (r: any) => { qc.invalidateQueries({ queryKey: ["judges"] }); qc.invalidateQueries({ queryKey: ["judge"] }); onClose(); if (!locked && r?.judge_id) nav(`/judges/${r.judge_id}`); },
  });
  const { min, max } = d.score_scale;
  const problems = [
    !/^[a-z0-9][a-z0-9-]{1,63}$/.test(d.slug) && "The ID needs 2–64 lowercase letters, digits or dashes.",
    !d.name.trim() && "Give the judge a name.",
    !d.provider && "Choose a model provider.",
    !(max > min) && "The highest score must be above the lowest.",
    !(d.pass_threshold >= min && d.pass_threshold <= max) && `The pass mark must lie between ${min} and ${max}.`,
    d.examples.some((e: any) => !e.conversation.trim() || !(e.score >= min && e.score <= max)) && "Every example needs a conversation and a score on the scale.",
  ].filter(Boolean) as string[];
  const ex = (i: number, patch: any) => set({ examples: d.examples.map((e: any, j: number) => (j === i ? { ...e, ...patch } : e)) });
  return (
    <Dialog open onClose={onClose} title={locked ? `New version of ${d.slug}` : "New LLM judge"} wide>
      <div className="space-y-5">
        <FormSection title="Judge">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Name"><Input value={d.name} onChange={(e) => set({ name: e.target.value, ...(slugTouched ? {} : { slug: slugify(e.target.value).replace(/[._]/g, "-") }) })} placeholder="Customer service judge" /></Field>
            <Field label="ID" hint={locked ? "fixed for new versions" : "lowercase, used in scenarios"}><Input className="mono" value={d.slug} disabled={locked} onChange={(e) => { setSlugTouched(true); set({ slug: e.target.value }); }} /></Field>
            <Field label="Model provider">
              <Select value={d.provider} onChange={(e) => set({ provider: e.target.value })}>
                <option value="">Choose a provider</option>
                {items.map((p) => <option key={p.slug} value={p.slug}>{p.name}</option>)}
                {d.provider && !provider && <option value={d.provider}>{d.provider}</option>}
              </Select>
              {!providers.isLoading && !items.length && <p className="mt-1 text-[12px] text-faint">No provider yet. Add one under <Link to="/model-providers" className="text-info hover:underline">Model providers</Link>.</p>}
            </Field>
            <Field label="Model" hint="empty: the provider's default"><Input className="mono" value={d.model ?? ""} onChange={(e) => set({ model: e.target.value })} placeholder={provider?.default_model ?? ""} /></Field>
          </div>
        </FormSection>
        <FormSection title="How it grades" description="The guidelines are added to every criterion's rubric, for example what counts as a complete answer in your domain.">
          <Field label="Guidelines" hint="optional"><Prose rows={4} value={d.guidelines ?? ""} onChange={(guidelines) => set({ guidelines })} placeholder="Answers must be in Turkish. A refund promise without a completed refund is a failure." /></Field>
          <div className="grid gap-3 sm:grid-cols-4">
            <Field label="Lowest score"><NumberInput value={min} onChange={(v) => set({ score_scale: { ...d.score_scale, min: v ?? 0 } })} /></Field>
            <Field label="Highest score"><NumberInput value={max} onChange={(v) => set({ score_scale: { ...d.score_scale, max: v ?? 0 } })} /></Field>
            <Field label="Pass mark" hint="at least"><NumberInput value={d.pass_threshold} onChange={(v) => set({ pass_threshold: v ?? 0 })} /></Field>
            <Field label="Rubric version"><Input className="mono" value={d.rubric_version} onChange={(e) => set({ rubric_version: e.target.value })} /></Field>
          </div>
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            <Check checked={d.include_tool_calls} onChange={(include_tool_calls) => set({ include_tool_calls })}>Show the judge the tool calls and what the agent looked up</Check>
            <Check checked={d.include_state_changes} onChange={(include_state_changes) => set({ include_state_changes })}>Show the judge what changed in the system</Check>
          </div>
          {current && initial.prompt_version && initial.prompt_version !== current && (
            <div>
              <Check checked={d.prompt_version === current} onChange={(on) => set({ prompt_version: on ? current : initial.prompt_version })}>Move to the current prompt, {current}</Check>
              <p className="mt-1 text-[12px] text-muted">This judge uses {initial.prompt_version}. The current prompt also {inWords(promptLacks(initial.prompt_version))}.</p>
            </div>
          )}
          <details className="rounded-lg border border-line">
            <summary className="cursor-pointer px-3 py-2 text-[12.5px] text-muted select-none hover:text-fg">Model settings</summary>
            <div className="grid gap-3 border-t border-line p-3 sm:grid-cols-2">
              <Field label="Temperature" hint="0 gives the most repeatable grades"><NumberInput value={d.temperature} min={0} max={2} step={0.1} onChange={(v) => set({ temperature: v ?? 0 })} /></Field>
              <Field label="Max tokens" hint="64–8000"><NumberInput value={d.max_tokens} min={64} max={8000} step={1} onChange={(v) => set({ max_tokens: v ?? 800 })} /></Field>
            </div>
          </details>
        </FormSection>
        <FormSection title="Graded examples" description="Up to 10 short conversations with the score you would give. They are sent with every call, so keep them brief."
          actions={<Button type="button" size="sm" disabled={d.examples.length >= 10} onClick={() => set({ examples: [...d.examples, { conversation: "", score: max, rationale: "" }] })}><Plus size={12} /> Add example</Button>}>
          {d.examples.length === 0 && <p className="text-[12.5px] text-faint">No examples. The judge grades from the rubric alone.</p>}
          {d.examples.map((e: any, i: number) => (
            <div key={i} className="space-y-2 rounded-lg border border-line p-3">
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1"><Prose rows={3} aria-label={`Example ${i + 1} conversation`} value={e.conversation} onChange={(conversation) => ex(i, { conversation })} placeholder={"User: ORD-100 iadesi istiyorum\nAgent: İadeniz tamamlandı."} /></div>
                <IconButton label="Remove example" onClick={() => set({ examples: d.examples.filter((_: any, j: number) => j !== i) })}><TrashIcon size={13} /></IconButton>
              </div>
              <div className="grid gap-2 sm:grid-cols-[7rem_minmax(0,1fr)]">
                <NumberInput aria-label="Score" value={e.score} onChange={(score) => ex(i, { score: score ?? min })} />
                <Input aria-label="Why this score" value={e.rationale} onChange={(ev) => ex(i, { rationale: ev.target.value })} placeholder="Why this score" />
              </div>
            </div>
          ))}
        </FormSection>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex flex-wrap items-center justify-end gap-3 border-t border-line pt-4">
          {problems[0] && <p className="mr-auto text-[12.5px] text-fail">{problems[0]}</p>}
          {!problems[0] && <p className="mr-auto text-[12px] text-faint">An unchanged definition saves nothing; any change becomes a new version.</p>}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={problems.length > 0 || save.isPending} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Save judge"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

export function JudgeDetail() {
  const current = useCurrentPrompt();
  const { id } = useParams();
  const q = useQuery({ queryKey: ["judge", id], queryFn: () => api(`/judges/${id}`) });
  const qc = useQueryClient();
  const [ver, setVer] = useState<number | null>(null);
  const linked = useSearchParams()[0].get("version"); // a release links to the version that graded it
  const [edit, setEdit] = useState(false);
  const [dry, setDry] = useState(false);
  const def = useMutation({ meta: { success: "Default judge updated", errorToast: true },  mutationFn: () => post(`/judges/${id}/default`), onSuccess: () => { qc.invalidateQueries({ queryKey: ["judge", id] }); qc.invalidateQueries({ queryKey: ["judges"] }); } });
  return (
    <Query q={q} skeleton="page">
      {(j: any) => {
        const v = j.versions.find((x: any) => (ver === null && linked ? x.id === linked : x.version === (ver ?? j.latest_version))) ?? j.versions[0];
        return (
          <>
            <PageHeader
              crumbs={<Link to="/judges" className="hover:text-fg">LLM judges</Link>}
              title={<span className="flex items-center gap-2"><span className="mono">{j.slug}</span>{j.is_default && <Badge tone="info"><Star size={10} /> default</Badge>}</span>}
              subtitle={j.name}
              actions={<>
                {!j.is_default && <Button onClick={() => def.mutate()} disabled={def.isPending}><Star size={12} /> Make default</Button>}
                <Button onClick={() => setDry(true)}><Play size={12} /> Dry run</Button>
                <Button variant="primary" onClick={() => setEdit(true)}><Plus size={12} /> New version</Button>
              </>}
            />
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
              <Panel title="Versions" actions={<Select value={v.version} onChange={(e) => setVer(Number(e.target.value))} className="w-24">{j.versions.map((x: any) => <option key={x.id} value={x.version}>v{x.version}</option>)}</Select>}>
                <KV items={[
                  ["Approval", <ApprovalBadge approval={v.approval} />],
                  ["Digest", <Mono copy={v.digest}>{short(v.digest, 16)}</Mono>],
                  ["Created", `${dt(v.created_at)} · ${v.created_by}`],
                  ["Provider / model", <span><span className="mono">{v.definition.provider}</span>{v.definition.model ? <span className="mono"> · {v.definition.model}</span> : <span className="text-muted"> · the provider's default model</span>}</span>],
                  ["Prompt / rubric", <span>
                    <span className="mono">{v.definition.prompt_version} / rubric {v.definition.rubric_version}</span>
                    {current && v.definition.prompt_version !== current && <span className="block text-xs text-muted">An older prompt. The current one also {inWords(promptLacks(v.definition.prompt_version))}. Move with New version, then calibrate it again.</span>}
                  </span>],
                  ["Scale", `${v.definition.score_scale.min}–${v.definition.score_scale.max}, pass ≥ ${v.definition.pass_threshold}`],
                  ["Temperature", v.definition.temperature],
                ]} />
                <div className="mt-3"><Json value={v.definition} maxHeight={300} /></div>
              </Panel>
              <div className="space-y-4">
              <Panel title="Calibration runs" pad={false}>
                <DataTable<any> data={j.calibration_runs} dense empty="Not calibrated. Import human labels in Calibration and run this judge against them." columns={[
                  { header: "Run", accessorKey: "id", meta: { width: "7rem" }, cell: ({ row }) => (
                    <div className="whitespace-nowrap">
                      <Link className="mono text-info hover:underline" to={`/calibration-runs/${row.original.id}`}>{short(row.original.id)}</Link>
                      <div className="text-[11.5px] text-faint"><span className="mono">v{row.original.judge?.version}</span> · {ago(row.original.created_at)}</div>
                    </div>
                  ) },
                  { header: "Set", id: "s", meta: { width: "8rem" }, cell: ({ row }) => <span className="mono block truncate" title={row.original.set?.slug}>{row.original.set?.slug}</span> },
                  { header: "Status", accessorKey: "status", meta: { width: "5rem" }, cell: (c) => <Status value={c.getValue()} /> },
                  { header: "Agreement", id: "a", meta: { width: "6rem" }, cell: ({ row }) => <span className="block text-right tabular-nums">{pct(row.original.metrics?.agreement?.rate, 0)}</span> },
                  { header: "κ", id: "k", meta: { width: "3.5rem" }, cell: ({ row }) => <span className="block text-right tabular-nums">{row.original.metrics?.kappa?.toFixed?.(2) ?? "—"}</span> },
                ]} />
              </Panel>
              <Panel title={`Approval of version ${v.version}`} description="An environment that takes only approved tests also asks that a second person read the judge."><TestApproval path={`/judge-versions/${v.id}`} /></Panel>
              </div>
            </div>
            {edit && <JudgeDialog initial={v.definition} locked onClose={() => setEdit(false)} />}
            {dry && <DryRunDialog judgeId={j.id} versionId={v.id} onClose={() => setDry(false)} />}
          </>
        );
      }}
    </Query>
  );
}

function DryRunDialog({ judgeId, versionId, onClose }: { judgeId: string; versionId: string; onClose: () => void }) {
  const [executionId, setExecutionId] = useState("");
  const [criterion, setCriterion] = useState("task_completion");
  const [rubric, setRubric] = useState("");
  const crit = useQuery({ queryKey: ["criteria"], queryFn: () => api("/judges/criteria") });
  const run = useMutation({ mutationFn: () => post(`/judges/${judgeId}/dry-run`, { execution_id: executionId.trim(), criterion, rubric: rubric || null, judge_version_id: versionId }) });
  return (
    <Dialog open onClose={onClose} title="Dry run on a recorded execution" wide>
      <p className="mb-3 text-xs text-muted">Calls the model now and shows the verdict. Nothing is recorded; use it to iterate on rubrics.</p>
      <div className="grid grid-cols-2 gap-3">
        <div className="col-span-2"><Label hint="from a run's execution detail">Execution ID</Label><Input value={executionId} onChange={(e) => setExecutionId(e.target.value)} className="mono" /></div>
        <div><Label>Criterion</Label><Select value={criterion} onChange={(e) => setCriterion(e.target.value)}>{(crit.data?.criteria ?? []).map((c: any) => <option key={c.id}>{c.id}</option>)}</Select></div>
        <div className="col-span-2"><Label hint="optional, overrides the criterion rubric">Rubric</Label><Textarea rows={3} value={rubric} onChange={(e) => setRubric(e.target.value)} /></div>
      </div>
      {run.error && <div className="mt-3"><ErrorState error={run.error} /></div>}
      {run.data && <div className="mt-3"><JudgeEvidence status={run.data.status} reason={run.data.reason} evidence={run.data.evidence} /></div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Close</Button><Button variant="primary" disabled={!executionId || run.isPending} onClick={() => run.mutate()}><Play size={12} /> {run.isPending ? "Judging…" : "Run judge"}</Button></div>
    </Dialog>
  );
}

function UnsupportedStatement({ x }: { x: any }) {
  const contradicted = x.finding === "contradicted";
  return (
    <li className="space-y-1 text-xs">
      <span className="flex items-center gap-2">
        <Badge tone={!x.verified ? "neutral" : contradicted ? "fail" : "warn"}>{contradicted ? "contradicted" : "not in the evidence"}</Badge>
        <span className="text-faint">turn {String(x.turn)}</span>
      </span>
      <span className="block break-words">
        <span className="italic">“{x.statement}”</span>
        {contradicted && x.evidence_quote && <span className="block text-muted">{x.verified ? "The evidence says" : "The judge quotes"} “{x.evidence_quote}”</span>}
        {!x.verified && <span className="block text-faint">{x.in_other_turn ? "Not counted: another reply says this, and only one was judged." : "The platform did not find these words where the judge says they are."}</span>}
      </span>
    </li>
  );
}

/** Human-readable rendering of an LLM-judge evidence record. */
export function JudgeEvidence({ status, reason, evidence, hideRationale }: { status?: string; reason?: string; evidence: any; hideRationale?: boolean }) {
  if (!evidence) return null;
  if (evidence.turns) {  // scope: each_turn, one call of the judge for each reply
    return (
      <div className="space-y-2">
        {evidence.turns.map((t: any, i: number) => (
          <div key={i}>
            <div className="mb-1 text-xs text-faint">Reply in turn {t.focus_turn ?? i}</div>
            <JudgeEvidence evidence={t} />
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="space-y-2 rounded-md border border-line p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        {status && <Status value={status} />}
        {evidence.score != null && <span className="font-medium tabular-nums">score {evidence.score} <span className="text-faint">/ {evidence.scale?.[1]} · pass ≥ {evidence.threshold}</span></span>}
        <span className="mono text-xs text-muted">{evidence.judge} v{evidence.judge_version} · {evidence.model} · {evidence.prompt_version}</span>
        {evidence.evidence_verified === false && <Badge tone="warn">unverified quote</Badge>}
        {evidence.turns_left_out?.length > 0 && <Badge tone="warn">{evidence.turns_left_out.length} {evidence.turns_left_out.length === 1 ? "turn" : "turns"} not read</Badge>}
      </div>
      {reason && <div className="text-xs text-muted">{reason}</div>}
      {evidence.rationale && !hideRationale && <div className="text-[13px]">{evidence.rationale}</div>}
      {evidence.unsupported?.length > 0 && (
        <section aria-label="Statements without support" className="space-y-1">
          <div className="text-xs text-muted">Statements the judge found no support for</div>
          <ul className="space-y-1.5">
            {evidence.unsupported.map((x: any, i: number) => <UnsupportedStatement key={i} x={x} />)}
          </ul>
        </section>
      )}
      {evidence.quotes?.length > 0 && (
        <div className="space-y-1">
        <div className="text-xs text-muted">What the judge quotes from the conversation</div>
        <ul className="space-y-1">
          {evidence.quotes.map((q: any, i: number) => (
            <li key={i} className="flex items-start gap-2 text-xs">
              <Badge tone={q.verified ? "pass" : "warn"}>{q.verified ? "verified" : q.found_in_other_turn ? "other turn" : "not found"}</Badge>
              <span className="shrink-0 text-faint">turn {String(q.turn)}</span>
              <span className="italic">“{q.quote}”</span>
            </li>
          ))}
        </ul>
        </div>
      )}
      <div className="text-xs text-faint">
        tokens {evidence.usage?.prompt_tokens ?? "?"} in / {evidence.usage?.completion_tokens ?? "?"} out · cost {evidence.cost_usd == null ? "unknown" : `$${evidence.cost_usd.toFixed(5)}`} · {evidence.latency_ms}ms · attempts {evidence.attempts}
      </div>
      {evidence.raw_output && <details><summary className="cursor-pointer text-xs text-muted">Raw model output</summary><Json value={evidence.raw_output} maxHeight={160} /></details>}
    </div>
  );
}

// ======================================================================== calibration

export function CalibrationPage() {
  const q = useQuery({ queryKey: ["cal-sets"], queryFn: () => api("/calibration-sets") });
  const crit = useQuery({ queryKey: ["criteria"], queryFn: () => api("/judges/criteria") });
  const [create, setCreate] = useState(false);
  const [form, setForm] = useState({ slug: "", name: "", criterion: "task_completion", description: "", rubric: "" });
  const qc = useQueryClient();
  const nav = useNavigate();
  const save = useMutation({ meta: { success: "Calibration set created" },  mutationFn: () => post("/calibration-sets", { ...form, rubric: form.criterion === "custom" ? form.rubric : null }), onSuccess: (s: any) => { qc.invalidateQueries({ queryKey: ["cal-sets"] }); nav(`/calibration/${s.id}`); } });
  return (
    <>
      <PageHeader title="Judge calibration" subtitle="Examples labelled by people, used to measure how often a judge agrees with them."
        actions={<Button variant="primary" onClick={() => setCreate(true)}><Plus size={13} /> New set</Button>} />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable<any> data={rows} empty="No calibration sets" rowHref={(r: any) => `/calibration/${r.id}`} columns={[
              { header: "Set", accessorKey: "slug", cell: ({ row }) => <div><div className="mono">{row.original.slug}</div><div className="text-xs text-muted">{row.original.name}</div></div> },
              { header: "Criterion", accessorKey: "criterion", cell: (c) => <span className="mono">{c.getValue()}</span> },
              { header: "Items", accessorKey: "items" },
              { header: "Human labels", accessorKey: "label_counts", cell: (c) => <span className="tabular-nums"><span className="text-pass">{c.getValue().pass ?? 0} pass</span> · <span className="text-fail">{c.getValue().fail ?? 0} fail</span></span> },
              { header: "Created", accessorKey: "created_at", cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
            ]} />
          )}
        </Query>
      </Panel>
      <Dialog open={create} onClose={() => setCreate(false)} title="New calibration set">
        <div className="space-y-3">
          <div><Label>Slug</Label><Input value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} /></div>
          <div><Label>Name</Label><Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
          <div><Label>Criterion</Label><Select value={form.criterion} onChange={(e) => setForm({ ...form, criterion: e.target.value })}>{(crit.data?.criteria ?? []).map((c: any) => <option key={c.id}>{c.id}</option>)}</Select></div>
          {form.criterion === "custom" && <div><Label hint="what the human labels judge; use the same rubric as the llm_judge checks it should vouch for">Rubric</Label><Textarea rows={3} value={form.rubric} onChange={(e) => setForm({ ...form, rubric: e.target.value })} /></div>}
          <div><Label>Description</Label><Input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></div>
          {save.error && <ErrorState error={save.error} />}
          <div className="flex justify-end gap-2"><Button onClick={() => setCreate(false)}>Cancel</Button><Button variant="primary" onClick={() => save.mutate()} disabled={save.isPending || (form.criterion === "custom" && !form.rubric.trim())}>Create</Button></div>
        </div>
      </Dialog>
    </>
  );
}

export function CalibrationSetDetail() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["cal-set", id], queryFn: () => api(`/calibration-sets/${id}`), refetchInterval: (qq) => ((qq.state.data as any)?.runs?.some((r: any) => ["queued", "running"].includes(r.status)) ? 2000 : false) });
  const judges = useQuery({ queryKey: ["judges"], queryFn: () => api("/judges") });
  const [tab, setTab] = useTab(["items", "runs"]);
  const [imp, setImp] = useState(false);
  const [jv, setJv] = useState("");
  const [cmp, setCmp] = useState<string[]>([]);
  const qc = useQueryClient();
  const nav = useNavigate();
  const run = useMutation({ meta: { success: "Calibration run started", errorToast: true },  mutationFn: () => post("/calibration-runs", { set_id: id, judge_version_id: jv }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["cal-set", id] }); setTab("runs"); } });
  const versions = (judges.data ?? []).filter((j: any) => j.latest).map((j: any) => ({ id: j.latest.id, label: `${j.slug} v${j.latest_version}` }));
  return (
    <Query q={q} skeleton="page">
      {(s: any) => (
        <>
          <PageHeader crumbs={<Link to="/calibration" className="hover:text-fg">Calibration</Link>}
            title={<span className="mono">{s.slug}</span>}
            subtitle={<span>{s.name} · criterion <span className="mono">{s.criterion}</span> · {s.items} items{s.rubric ? <span className="mt-1 block max-w-prose text-[12.5px]">Rubric: {s.rubric}</span> : null}</span>}
            actions={<>
              <Button onClick={() => setImp(true)}><Upload size={12} /> Import labels</Button>
              <Select value={jv} onChange={(e) => setJv(e.target.value)} className="w-48"><option value="">Judge version…</option>{versions.map((v: any) => <option key={v.id} value={v.id}>{v.label}</option>)}</Select>
              <Button variant="primary" disabled={!jv || !s.items || run.isPending} onClick={() => run.mutate()}><Play size={12} /> Run calibration</Button>
            </>} />
          {run.error && <div className="mb-3"><ErrorState error={run.error} /></div>}
          {s.description && <p className="mb-3 text-muted">{s.description}</p>}
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "items", label: `Items (${s.items})` }, { id: "runs", label: `Runs (${s.runs.length})` }]} />
          {tab === "items" && (
            <Panel pad={false}>
              <DataTable<any> data={s.item_list} dense empty="No items. Import JSONL/JSON/CSV or promote resolved review tasks." columns={[
                { header: "ID", accessorKey: "external_id", meta: { width: "8rem" }, cell: (c) => <span className="mono block truncate" title={c.getValue()}>{c.getValue()}</span> },
                { header: "Conversation", id: "c", cell: ({ row }) => <span className="line-clamp-2 text-xs text-muted">{row.original.turns.map((t: any) => `${t.role === "user" ? "U" : "A"}: ${t.content}`).join("  ·  ")}</span> },
                { header: "Evidence", id: "ts", meta: { width: "10rem", hideBelow: "lg" }, cell: ({ row }) => {
                  const i = row.original;
                  return (
                    <span className="text-xs text-muted">
                      <span className="whitespace-nowrap">{i.tool_calls.length} tools · {i.state_changes.length} changes</span>
                      {i.looked_up.length > 0 && <span className="block whitespace-nowrap">{i.looked_up.length} {i.looked_up.length === 1 ? "search" : "searches"}</span>}
                      {(i.observed_state || i.request_context) && (
                        <span className="block whitespace-nowrap text-faint" title="not shown to a judge on the prompt judge-v1">
                          {[i.observed_state && "state", i.request_context && "context"].filter(Boolean).join(" · ")} 
                        </span>
                      )}
                    </span>
                  );
                } },
                { header: "Human", accessorKey: "human_verdict", meta: { width: "6rem" }, cell: ({ row }) => <span className="whitespace-nowrap"><Status value={row.original.human_verdict === "pass" ? "PASS" : "FAIL"} /> {row.original.human_score != null && <span className="text-xs text-muted">{row.original.human_score}</span>}</span> },
                { header: "Labelled by", accessorKey: "labeled_by", meta: { width: "9rem", hideBelow: "xl" }, cell: (c) => <span className="block truncate text-xs text-muted" title={c.getValue()}>{c.getValue()}</span> },
                { header: "Source", accessorKey: "source", meta: { width: "6rem", hideBelow: "md" }, cell: (c) => <span className="mono text-xs text-faint">{c.getValue()?.type}</span> },
              ]} />
            </Panel>
          )}
          {tab === "runs" && (
            <Panel pad={false} actions={cmp.length === 2 && <Button size="sm" onClick={() => nav(`/calibration-runs/${cmp[0]}?compare=${cmp[1]}`)}>Compare selected</Button>} title="Select two runs to compare">
              <DataTable<any> data={s.runs} empty="No calibration runs" columns={[
                { header: "", id: "sel", meta: { width: "2.5rem" }, cell: ({ row }) => <input type="checkbox" checked={cmp.includes(row.original.id)} onChange={(e) => setCmp(e.target.checked ? [...cmp, row.original.id].slice(-2) : cmp.filter((x) => x !== row.original.id))} /> },
                { header: "Run", accessorKey: "id", meta: { width: "6rem" }, cell: ({ row }) => <Link className="mono text-info hover:underline" to={`/calibration-runs/${row.original.id}`}>{short(row.original.id)}</Link> },
                { header: "Judge", id: "j", cell: ({ row }) => <span className="mono block truncate" title={`${row.original.judge?.slug} v${row.original.judge?.version}`}>{row.original.judge?.slug} v{row.original.judge?.version}</span> },
                { header: "Status", accessorKey: "status", meta: { width: "7.5rem" }, cell: (c) => <Status value={c.getValue()} /> },
                { header: "Progress", id: "p", meta: { width: "5.5rem", hideBelow: "lg" }, cell: ({ row }) => <span className="tabular-nums">{row.original.items_done}/{row.original.items_total}</span> },
                { header: "Agreement", id: "a", meta: { width: "6rem" }, cell: ({ row }) => <span className="tabular-nums">{pct(row.original.metrics?.agreement?.rate, 0)}</span> },
                { header: "κ", id: "k", meta: { width: "4rem" }, cell: ({ row }) => <span className="tabular-nums">{row.original.metrics?.kappa?.toFixed?.(2) ?? "—"}</span> },
                { header: "False pass", id: "fp", meta: { width: "6rem" }, cell: ({ row }) => <span className="tabular-nums">{pct(row.original.metrics?.false_pass_rate?.rate, 0)}</span> },
                { header: "Created", accessorKey: "created_at", meta: { width: "6rem", hideBelow: "xl" }, cell: (c) => <span className="text-muted">{ago(c.getValue())}</span> },
              ]} />
            </Panel>
          )}
          {imp && <ImportDialog setId={s.id} onClose={() => setImp(false)} />}
        </>
      )}
    </Query>
  );
}

function ImportDialog({ setId, onClose }: { setId: string; onClose: () => void }) {
  const [format, setFormat] = useState("jsonl");
  const [content, setContent] = useState("");
  const [picked, setPicked] = useState<File | null>(null);
  const qc = useQueryClient();
  const imp = useMutation({ meta: { success: "Items imported" },  mutationFn: () => post(`/calibration-sets/${setId}/import`, { format, content }), onSuccess: () => qc.invalidateQueries({ queryKey: ["cal-set", setId] }) });
  return (
    <Dialog open onClose={onClose} title="Import human labels" wide>
      <p className="mb-2 text-xs text-muted">Each item: <span className="mono">id</span>, <span className="mono">turns</span> (or <span className="mono">conversation</span> with USER:/AGENT: lines), optional <span className="mono">tool_calls</span>, <span className="mono">looked_up</span> (a list of <span className="mono">{"{"}name, query, documents: [{"{"}id, content{"}"}]{"}"}</span>), <span className="mono">state_changes</span> (a list of <span className="mono">{"{"}path, before, after{"}"}</span>), <span className="mono">reference</span>, and <span className="mono">human_verdict</span> pass|fail, <span className="mono">human_score</span>, <span className="mono">labeled_by</span>. Existing IDs are skipped; invalid rows reject the whole import.</p>
      <div className="mb-2 flex items-center gap-2">
        <Select value={format} onChange={(e) => setFormat(e.target.value)} className="w-28"><option>jsonl</option><option>json</option><option>csv</option></Select>
        <FileInput accept=".jsonl,.json,.csv" file={picked} onFile={async (f) => { setPicked(f); if (f) { setContent(await f.text()); setFormat(f.name.split(".").pop() ?? "jsonl"); } }} />
      </div>
      <CodeEditor language={format === "json" ? "json" : "text"} rows={12} maxHeight="50vh" value={content} onChange={setContent} aria-label="Labels to import" />
      {imp.error && <div className="mt-3"><ErrorState error={imp.error} /></div>}
      {imp.data && <div className="mt-3 text-pass">{imp.data.inserted} inserted, {imp.data.skipped_existing} already present.</div>}
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Close</Button><Button variant="primary" disabled={!content || imp.isPending} onClick={() => imp.mutate()}>Import</Button></div>
    </Dialog>
  );
}

function Confusion({ cm }: { cm: any }) {
  const cell = (v: number, good: boolean) => <td className={cx("px-3 py-2 text-center text-base font-semibold tabular-nums", good ? "text-pass" : v ? "text-fail" : "text-faint")}>{v}</td>;
  return (
    <table className="text-left">
      <thead><tr className="text-xs text-muted"><th /><th className="px-3 py-1">Human PASS</th><th className="px-3 py-1">Human FAIL</th></tr></thead>
      <tbody>
        <tr className="border-t border-line"><th className="pr-3 text-xs font-medium text-muted">Judge PASS</th>{cell(cm.judge_pass_human_pass, true)}{cell(cm.judge_pass_human_fail, false)}</tr>
        <tr className="border-t border-line"><th className="pr-3 text-xs font-medium text-muted">Judge FAIL</th>{cell(cm.judge_fail_human_pass, false)}{cell(cm.judge_fail_human_fail, true)}</tr>
      </tbody>
    </table>
  );
}

export function CalibrationRunDetail() {
  const { id } = useParams();
  const compareWith = new URLSearchParams(location.search).get("compare");
  const q = useQuery({ queryKey: ["cal-run", id], queryFn: () => api(`/calibration-runs/${id}`), refetchInterval: (qq) => (["queued", "running"].includes((qq.state.data as any)?.status) ? 2000 : false) });
  const cmp = useQuery({ queryKey: ["cal-cmp", id, compareWith], queryFn: () => api(`/calibration-runs/compare?a=${id}&b=${compareWith}`), enabled: !!compareWith });
  const [filter, setFilter] = useState("disagree");
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Query q={q} skeleton="page">
      {(r: any) => {
        const m = r.metrics ?? {};
        const rows = r.results.filter((x: any) => (filter === "all" ? true : filter === "disagree" ? x.agrees === false : x.agrees === null));
        return (
          <>
            <PageHeader crumbs={<span><Link to="/calibration" className="hover:text-fg">Calibration</Link> / <Link className="hover:text-fg" to={`/calibration/${r.set?.id}`}>{r.set?.slug}</Link></span>}
              title={<span className="flex items-center gap-2">Calibration run <Mono>{short(r.id)}</Mono><Status value={r.status} /></span>}
              subtitle={<span>judge <Link to={`/judges/${r.judge?.id}`} className="mono hover:text-fg">{r.judge?.slug} v{r.judge?.version}</Link> · criterion <span className="mono">{r.set?.criterion}</span> · {r.items_done}/{r.items_total} items · {dt(r.created_at)}{r.runtime ? <> · <span className="mono" title="Provider settings this calibration measured. It counts only for judge results produced with the same settings.">{r.runtime.provider} / {r.runtime.model}{r.runtime.reasoning_effort ? ` (reasoning ${r.runtime.reasoning_effort})` : ""}</span></> : r.status === "completed" ? <span className="text-warn" title="Recorded before provider settings were tracked, or the provider changed while it ran"> · provider settings unknown: counts for no release</span> : null}</span>} />
            {r.error && <div className="mb-3"><ErrorState error={{ message: r.error }} /></div>}
            {r.status !== "completed" ? <Panel><Empty title={`Run ${r.status}`}>Metrics appear when all items are judged.</Empty></Panel> : (
              <>
                <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-5">
                  <Stat label="Agreement with humans" value={pct(m.agreement?.rate)} hint={`${m.agreement?.successes}/${m.agreement?.n} · CI ${pct(m.agreement?.ci_low, 0)}–${pct(m.agreement?.ci_high, 0)}`} />
                  <Stat label="Cohen's κ" value={m.kappa == null ? "—" : m.kappa.toFixed(3)} hint="chance-corrected agreement" />
                  <Stat label="False pass rate" value={pct(m.false_pass_rate?.rate)} hint={`judge PASS where human FAIL (${m.false_pass_rate?.successes}/${m.false_pass_rate?.n})`} tone={m.false_pass_rate?.rate > 0.1 ? "fail" : undefined} />
                  <Stat label="False fail rate" value={pct(m.false_fail_rate?.rate)} hint={`${m.false_fail_rate?.successes}/${m.false_fail_rate?.n}`} />
                  <Stat label="Coverage" value={pct(m.coverage)} hint={`${m.inconclusive} inconclusive · ${m.errors} errors`} tone={m.coverage < 1 ? "warn" : undefined} />
                </div>
                <div className="mb-4 grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-[max-content_minmax(0,1fr)]">
                  <Panel title="Confusion matrix"><Confusion cm={m.confusion} /></Panel>
                  <Panel title="Notes">
                    <KV items={[
                      ["Score correlation", m.score_correlation == null ? "—" : `Pearson r = ${m.score_correlation.toFixed(3)}`],
                      ["Tokens", `${m.usage?.prompt_tokens ?? 0} in / ${m.usage?.completion_tokens ?? 0} out`],
                    ]} />
                    <p className="mt-2 text-xs text-faint">Agreement is measured on this labelled set only. Small sets give wide intervals; labels from a single annotator carry that annotator's bias.</p>
                  </Panel>
                </div>
              </>
            )}
            {compareWith && (
              <Panel title="Comparison with another run" className="mb-4">
                <Query q={cmp}>
                  {(c: any) => (
                    <div className="space-y-2">
                      {!c.comparable && <div className="text-warn">Not directly comparable: {c.reasons.join("; ")}</div>}
                      <div className="grid grid-cols-2 gap-3">
                        {[c.a, c.b].map((x: any, i: number) => <div key={i} className="rounded-md border border-line p-2"><Mono>{short(x.id)}</Mono> agreement {pct(x.metrics?.agreement?.rate)} · κ {x.metrics?.kappa?.toFixed?.(3) ?? "—"} · FP {pct(x.metrics?.false_pass_rate?.rate)}</div>)}
                      </div>
                      <div className="text-xs text-muted">{c.items_compared} common items · {c.disagreements.length} changed verdicts</div>
                      <DataTable<any> data={c.disagreements} dense empty="Identical verdicts" columns={[
                        { header: "Item", accessorKey: "external_id", cell: (cc) => <span className="mono">{cc.getValue()}</span> },
                        { header: "Human", accessorKey: "human_verdict" },
                        { header: "Run A", id: "a", cell: ({ row }) => <Status value={row.original.a.status} /> },
                        { header: "Run B", id: "b", cell: ({ row }) => <Status value={row.original.b.status} /> },
                        { header: "B rationale", id: "br", cell: ({ row }) => <span className="line-clamp-2 text-xs text-muted">{row.original.b.rationale}</span> },
                      ]} />
                    </div>
                  )}
                </Query>
              </Panel>
            )}
            <Panel pad={false} title={
              <FilterChips label="Item filter" options={["disagree", "inconclusive", "all"]} value={filter} onChange={setFilter} render={(k) => ({ disagree: "Disagreements", inconclusive: "Inconclusive", all: "All" } as Record<string, string>)[k]} />
            }>
              <div className="divide-y divide-line">
                  <div className="grid w-full grid-cols-[minmax(0,1fr)_3.5rem_7rem_4.5rem] md:grid-cols-[5rem_6rem_4.5rem_7rem_minmax(0,1fr)_5.5rem] items-center gap-2 bg-subtle/50 px-3 py-1.5 text-[11.5px] font-medium text-muted" aria-hidden>
                    <span>Item</span>
                    <span className="text-center">Human<span className="max-md:hidden"> label</span></span>
                    <span className="text-center max-md:hidden" title="Score the judge gave, out of the top of its scale">Judge score</span>
                    <span className="text-center">Judge verdict</span>
                    <span className="max-md:hidden">Judge rationale</span>
                    <span className="text-right">Agreement</span>
                  </div>
                  {rows.length === 0 && <Empty title={r.status !== "completed" && !(r.results ?? []).length ? (r.status === "failed" ? "No verdicts: the run failed before judging any item" : "No verdicts yet") : filter === "disagree" ? "The judge agrees with every human label" : filter === "inconclusive" ? "No inconclusive verdicts" : "No items in this run"} />}
                  {rows.map((x: any) => (
                    <div key={x.item_id}>
                      <button className="grid w-full grid-cols-[minmax(0,1fr)_3.5rem_7rem_4.5rem] md:grid-cols-[5rem_6rem_4.5rem_7rem_minmax(0,1fr)_5.5rem] items-center gap-2 px-3 py-1.5 text-left hover:bg-subtle" onClick={() => setOpen(open === x.item_id ? null : x.item_id)}>
                        <span className="mono truncate">{x.external_id}</span>
                        <span className="text-center text-xs font-medium">{x.human_verdict}</span>
                        <span className="text-center tabular-nums text-xs text-muted max-md:hidden" title={x.score != null ? `Judge score ${x.score}${x.evidence?.scale ? ` of ${x.evidence.scale[1]}` : ""}` : undefined}>{x.score ?? ""}{x.score != null && x.evidence?.scale && <span className="text-faint">/{x.evidence.scale[1]}</span>}</span>
                        <span className="flex justify-center"><Status value={x.status} /></span>
                        <span className="truncate text-xs text-muted max-md:hidden">{x.rationale}</span>
                        <span className="flex justify-end">{x.agrees === false && <Badge tone="fail">disagrees</Badge>}</span>
                      </button>
                      {open === x.item_id && (
                        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 bg-subtle/50 px-3 pb-3 md:grid-cols-2">
                          <div className="space-y-1">{x.turns.map((t: any, i: number) => <div key={i} className={cx("rounded-md px-2 py-1 text-xs", t.role === "user" ? "bg-subtle" : "border border-line")}><span className="mr-1 text-faint">{t.role}</span>{t.content}</div>)}</div>
                          <JudgeEvidence status={x.status} evidence={x.evidence} />
                        </div>
                      )}
                    </div>
                  ))}
              </div>
            </Panel>
          </>
        );
      }}
    </Query>
  );
}
