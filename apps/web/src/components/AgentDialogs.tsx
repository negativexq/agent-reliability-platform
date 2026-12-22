import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckIcon as Check, CodeIcon, GlobeSimpleIcon } from "@phosphor-icons/react";
import { type ReactNode, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, post } from "../lib/api";
import { Button, cx, Dialog, ErrorState, Input, Label, Select, Textarea } from "./ui";
import { CodeEditor } from "./CodeEditor";

const RISKS = ["low", "medium", "high", "critical"] as const;
const TYPES = ["conversational", "rag", "tool_calling", "workflow", "autonomous", "multi_agent", "classification", "decision_support"] as const;

const slugify = (s: string) => s.toLowerCase().normalize("NFKD").replace(/[^\w\s-]/g, "").trim().replace(/[\s_]+/g, "-").replace(/-+/g, "-").slice(0, 64);

type Integration = "http" | "sdk";

type VersionDraft = {
  version: string;
  endpoint: string;
  health: string;
  secret: string;
  outputPath: string;
  baseUrl: string;
  trajectory: boolean;
  state: boolean;
  modelProxy: boolean;
  notes: string;
  model: string;
  promptVersion: string;
  advanced: boolean;
  raw: string;
};

const emptyVersion: VersionDraft = { version: "1.0.0", endpoint: "", health: "", secret: "", outputPath: "output", baseUrl: "", trajectory: true, state: false, modelProxy: false, notes: "", model: "", promptVersion: "", advanced: false, raw: "" };

/** Adapter config built from the simple fields (see docs/guides/agent-integration.md and sdk.md). */
function buildAdapter(kind: Integration, v: VersionDraft): Record<string, unknown> {
  const proxy = v.modelProxy ? { model_proxy: {} } : {};
  if (kind === "sdk") return { type: "sdk", base_url: v.baseUrl.trim(), capabilities: { trajectory: v.trajectory, state: v.state }, ...proxy };
  return {
    type: "http",
    endpoint: v.endpoint.trim(),
    method: "POST",
    ...(v.secret.trim() ? { headers: { Authorization: `secret:${v.secret.trim().toUpperCase()}` } } : {}),
    request_template: { message: "{{request.message}}", session_id: "{{session.id}}" },
    response_mapping: { output: v.outputPath.trim() || "output" },
    timeout_seconds: 30,
    ...(v.health.trim() ? { health_check: { url: v.health.trim() } } : {}),
    ...proxy,
  };
}

function versionPayload(kind: Integration, v: VersionDraft) {
  let adapter: Record<string, unknown>;
  if (v.advanced) {
    try { adapter = JSON.parse(v.raw); } catch { throw new Error("Adapter config is not valid JSON."); }
  } else adapter = buildAdapter(kind, v);
  return {
    version: v.version.trim(),
    adapter_config: adapter,
    notes: v.notes,
    // Shown on the version and compared between runs; empty means "not recorded".
    model_identifier: v.model.trim() || null,
    prompt_version: v.promptVersion.trim() || null,
  };
}

function versionReady(kind: Integration, v: VersionDraft) {
  if (!v.version.trim()) return false;
  if (v.advanced) return v.raw.trim().length > 0;
  return kind === "http" ? /^https?:\/\/.+/.test(v.endpoint.trim()) : /^https?:\/\/.+/.test(v.baseUrl.trim());
}

function Field({ label, hint, children, className }: { label: string; hint?: string; children: ReactNode; className?: string }) {
  return <div className={className}><Label hint={hint}>{label}</Label>{children}</div>;
}

function VersionFields({ kind, v, set }: { kind: Integration; v: VersionDraft; set: (p: Partial<VersionDraft>) => void }) {
  const toggleAdvanced = () => set(v.advanced ? { advanced: false } : { advanced: true, raw: JSON.stringify(buildAdapter(kind, v), null, 2) });
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-[140px_minmax(0,1fr)]">
        <Field label="Version"><Input value={v.version} onChange={(e) => set({ version: e.target.value })} placeholder="1.0.0" className="mono" /></Field>
        {!v.advanced && (kind === "http"
          ? <Field label="Endpoint" hint="POST, receives the user message"><Input value={v.endpoint} onChange={(e) => set({ endpoint: e.target.value })} placeholder="http://localhost:8100/invoke" className="mono" /></Field>
          : <Field label="SDK base URL" hint="where create_app() is served"><Input value={v.baseUrl} onChange={(e) => set({ baseUrl: e.target.value })} placeholder="http://localhost:8200" className="mono" /></Field>)}
      </div>
      {!v.advanced && kind === "http" && (
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-3">
          <Field label="Health URL" hint="optional"><Input value={v.health} onChange={(e) => set({ health: e.target.value })} placeholder="http://localhost:8100/health" className="mono" /></Field>
          <Field label="Output field" hint="in the response JSON"><Input value={v.outputPath} onChange={(e) => set({ outputPath: e.target.value })} placeholder="output" className="mono" /></Field>
          <Field label="Auth secret" hint="optional, name only"><Input value={v.secret} onChange={(e) => set({ secret: e.target.value })} placeholder="CS_AGENT_TOKEN" className="mono" /></Field>
        </div>
      )}
      {!v.advanced && kind === "sdk" && (
        <div className="flex flex-wrap gap-4 text-[13px]">
          <label className="inline-flex items-center gap-2"><input type="checkbox" checked={v.trajectory} onChange={(e) => set({ trajectory: e.target.checked })} className="accent-[var(--brand)]" /> Reports tool spans (trajectory)</label>
          <label className="inline-flex items-center gap-2"><input type="checkbox" checked={v.state} onChange={(e) => set({ state: e.target.checked })} className="accent-[var(--brand)]" /> Implements reset / snapshot (state)</label>
        </div>
      )}
      {!v.advanced && kind === "http" && v.secret.trim() && (
        <p className="text-[12px] text-muted">Sent as <span className="mono">Authorization: secret:{v.secret.trim().toUpperCase()}</span>. The worker reads the value from <span className="mono">AGENTREL_SECRET_{v.secret.trim().toUpperCase()}</span>; it is never stored.</p>
      )}
      {!v.advanced && (
        <label className="flex items-start gap-2 text-[13px]">
          <input type="checkbox" checked={v.modelProxy} onChange={(e) => set({ modelProxy: e.target.checked })} className="mt-0.5 accent-[var(--brand)]" />
          <span>Reaches its model through the model proxy<span className="block text-[12px] text-muted">Checks for planted secrets then read what the proxy saw as well as the agent's trace, and give no verdict while the proxy is not running.</span></span>
        </label>
      )}
      {v.advanced && (
        <Field label="Adapter config (JSON)" hint="full control: state endpoints, retries, templates, faults">
          <CodeEditor language="json" rows={12} maxHeight="50vh" value={v.raw} onChange={(raw) => set({ raw })} />
        </Field>
      )}
      <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
        <Field label="Model" hint="optional, e.g. gpt-4.1-mini"><Input value={v.model} onChange={(e) => set({ model: e.target.value })} placeholder="provider/model the agent calls" className="mono" /></Field>
        <Field label="Prompt version" hint="optional"><Input value={v.promptVersion} onChange={(e) => set({ promptVersion: e.target.value })} placeholder="e.g. refund-policy-v3" className="mono" /></Field>
      </div>
      <Field label="Notes" hint="optional"><Input value={v.notes} onChange={(e) => set({ notes: e.target.value })} placeholder="What changed in this version" /></Field>
      <button type="button" onClick={toggleAdvanced} className="text-[12.5px] font-medium text-brand hover:underline">
        {v.advanced ? "Back to simple fields" : "Edit the full adapter config as JSON"}
      </button>
      <p className="text-[12px] text-faint">Versions are immutable: the configuration is hashed into the artifact digest that releases approve. The endpoint host must be allowed by <span className="mono">AGENTREL_ALLOWED_AGENT_HOSTS</span>.</p>
    </div>
  );
}

function Steps({ step }: { step: 1 | 2 }) {
  const items = ["Agent", "First version"];
  return (
    <ol className="mb-5 flex items-center gap-2" aria-label="Steps">
      {items.map((t, i) => {
        const n = (i + 1) as 1 | 2;
        const done = step > n;
        const cur = step === n;
        return (
          <li key={t} className="flex items-center gap-2" aria-current={cur ? "step" : undefined}>
            {i > 0 && <span className={cx("h-px w-8", done || cur ? "bg-brand" : "bg-line-strong")} aria-hidden />}
            <span className={cx("grid h-6 w-6 place-items-center rounded-full text-[11.5px] font-semibold", done ? "bg-brand text-brand-fg" : cur ? "bg-brand text-brand-fg ring-4 ring-brand/15" : "bg-subtle text-muted")}>
              {done ? <Check size={12} weight="bold" /> : n}
            </span>
            <span className={cx("text-[13px]", cur ? "font-medium text-fg" : "text-muted")}>{t}</span>
          </li>
        );
      })}
    </ol>
  );
}

function IntegrationChoice({ value, onChange }: { value: Integration; onChange: (v: Integration) => void }) {
  const opts: { id: Integration; icon: typeof CodeIcon; title: string; body: string }[] = [
    { id: "http", icon: GlobeSimpleIcon, title: "HTTP endpoint", body: "Any agent that answers a POST request. No code changes." },
    { id: "sdk", icon: CodeIcon, title: "Python SDK", body: "Wrap your agent with agentrel-sdk for tool spans and state checks." },
  ];
  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Integration">
      {opts.map((o) => (
        <button
          key={o.id}
          type="button"
          role="radio"
          aria-checked={value === o.id}
          onClick={() => onChange(o.id)}
          className={cx("flex items-start gap-3 rounded-lg border p-3 text-left transition-colors", value === o.id ? "border-brand bg-brand-soft/25 ring-3 ring-brand/10 dark:bg-brand-soft/30" : "border-line hover:border-line-strong hover:bg-subtle/50")}
        >
          <span className={cx("grid h-8 w-8 shrink-0 place-items-center rounded-md", value === o.id ? "bg-brand text-brand-fg" : "bg-subtle text-muted")}><o.icon size={16} weight="duotone" /></span>
          <span className="min-w-0">
            <span className="block text-[13px] font-semibold">{o.title}</span>
            <span className="mt-0.5 block text-[12px] leading-snug text-muted">{o.body}</span>
          </span>
        </button>
      ))}
    </div>
  );
}

export function RegisterAgentDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const [step, setStep] = useState<1 | 2>(1);
  const [a, setA] = useState({ name: "", slug: "", slugEdited: false, description: "", team: "", owner: "", domain: "", risk_level: "medium", agent_type: "tool_calling", framework: "", integration_method: "http" as Integration });
  const [v, setV] = useState<VersionDraft>(emptyVersion);
  const [created, setCreated] = useState<any>(null);
  const slug = a.slugEdited ? a.slug : slugify(a.name);
  const slugOk = /^[a-z0-9][a-z0-9-]{1,63}$/.test(slug);

  const createAgent = useMutation({ meta: { success: "Agent registered" }, 
    mutationFn: () => post("/agents", { slug, name: a.name.trim(), description: a.description, team: a.team, owner: a.owner, domain: a.domain, risk_level: a.risk_level, agent_type: a.agent_type, framework: a.framework || "custom", integration_method: a.integration_method }),
    onSuccess: (agent) => { setCreated(agent); qc.invalidateQueries({ queryKey: ["agents"] }); setStep(2); },
  });
  const createVersion = useMutation({ meta: { success: "Version created" }, 
    mutationFn: () => post(`/agents/${created.id}/versions`, versionPayload(a.integration_method, v)),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["agents"] }); nav(`/agents/${created.id}`); onClose(); },
  });
  const finishLater = () => { nav(`/agents/${created.id}`); onClose(); };

  return (
    <Dialog open onClose={onClose} title="Register an agent" wide>
      <Steps step={step} />
      {step === 1 ? (
        <div className="space-y-4">
          <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
            <Field label="Name"><Input value={a.name} onChange={(e) => setA({ ...a, name: e.target.value })} placeholder="Customer Service Agent" autoFocus /></Field>
            <Field label="Slug" hint="lowercase, used in CLI and CI">
              <Input value={slug} onChange={(e) => setA({ ...a, slug: e.target.value, slugEdited: true })} placeholder="customer-service" className={cx("mono", slug && !slugOk && "border-fail")} />
            </Field>
          </div>
          <Field label="Description" hint="optional"><Textarea rows={2} value={a.description} onChange={(e) => setA({ ...a, description: e.target.value })} placeholder="What the agent does and for whom" /></Field>
          <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-3">
            <Field label="Risk level"><Select value={a.risk_level} onChange={(e) => setA({ ...a, risk_level: e.target.value })}>{RISKS.map((r) => <option key={r}>{r}</option>)}</Select></Field>
            <Field label="Type"><Select value={a.agent_type} onChange={(e) => setA({ ...a, agent_type: e.target.value })}>{TYPES.map((t) => <option key={t} value={t}>{t.replace(/_/g, " ")}</option>)}</Select></Field>
            <Field label="Framework" hint="optional"><Input value={a.framework} onChange={(e) => setA({ ...a, framework: e.target.value })} placeholder="langgraph, custom…" /></Field>
            <Field label="Team" hint="optional"><Input value={a.team} onChange={(e) => setA({ ...a, team: e.target.value })} placeholder="Customer Experience" /></Field>
            <Field label="Owner" hint="optional"><Input value={a.owner} onChange={(e) => setA({ ...a, owner: e.target.value })} placeholder="name@company.com" /></Field>
            <Field label="Domain" hint="optional"><Input value={a.domain} onChange={(e) => setA({ ...a, domain: e.target.value })} placeholder="refunds" /></Field>
          </div>
          <div>
            <Label>How does the platform call it?</Label>
            <IntegrationChoice value={a.integration_method} onChange={(m) => setA({ ...a, integration_method: m })} />
          </div>
          {createAgent.error && <ErrorState error={createAgent.error} />}
          <div className="flex items-center justify-end gap-2 border-t border-line pt-4">
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="primary" disabled={!a.name.trim() || !slugOk || createAgent.isPending} onClick={() => createAgent.mutate()}>{createAgent.isPending ? "Creating…" : "Continue"}</Button>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex items-center gap-2 rounded-lg border border-pass/30 bg-pass/8 px-3 py-2 text-[12.5px] text-pass">
            <Check size={13} weight="bold" /> <span><span className="font-medium">{created?.name}</span> is registered. Add the first version so it can be evaluated.</span>
          </div>
          <VersionFields kind={a.integration_method} v={v} set={(p) => setV({ ...v, ...p })} />
          {createVersion.error && <ErrorState error={createVersion.error} />}
          <div className="flex items-center justify-between gap-2 border-t border-line pt-4">
            <Button variant="ghost" onClick={finishLater}>Add a version later</Button>
            <Button variant="primary" disabled={!versionReady(a.integration_method, v) || createVersion.isPending} onClick={() => createVersion.mutate()}>{createVersion.isPending ? "Saving…" : "Create version"}</Button>
          </div>
        </div>
      )}
    </Dialog>
  );
}

const RISK_ORDER = ["low", "medium", "high", "critical"];

/** Descriptive metadata of an agent. Slug and integration stay fixed: versions, releases and deployments refer to them. */
export function EditAgentDialog({ agent, isAdmin, onClose }: { agent: any; isAdmin: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [a, setA] = useState({ name: agent.name ?? "", description: agent.description ?? "", team: agent.team ?? "", owner: agent.owner ?? "", domain: agent.domain ?? "", risk_level: agent.risk_level, agent_type: agent.agent_type, framework: agent.framework ?? "" });
  const changed = Object.fromEntries(Object.entries(a).filter(([k, v]) => v !== (agent[k] ?? "")));
  const lowersRisk = RISK_ORDER.indexOf(a.risk_level) < RISK_ORDER.indexOf(agent.risk_level);
  const save = useMutation({
    meta: { success: "Agent updated" },
    mutationFn: () => api(`/agents/${agent.id}`, { method: "PATCH", json: changed }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agent", agent.id] });
      qc.invalidateQueries({ queryKey: ["agents"] });
      qc.invalidateQueries({ queryKey: ["agents-lite"] });
      onClose();
    },
  });
  const blocked = !a.name.trim() || !a.framework.trim() || (lowersRisk && !isAdmin);
  return (
    <Dialog open onClose={onClose} title={`Edit ${agent.name}`} wide>
      <div className="space-y-4">
        <Field label="Name"><Input value={a.name} onChange={(e) => setA({ ...a, name: e.target.value })} autoFocus /></Field>
        <Field label="Description" hint="optional"><Textarea rows={2} value={a.description} onChange={(e) => setA({ ...a, description: e.target.value })} /></Field>
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-3">
          <Field label="Risk level"><Select value={a.risk_level} onChange={(e) => setA({ ...a, risk_level: e.target.value })}>{RISKS.map((r) => <option key={r}>{r}</option>)}</Select></Field>
          <Field label="Type"><Select value={a.agent_type} onChange={(e) => setA({ ...a, agent_type: e.target.value })}>{TYPES.map((t) => <option key={t} value={t}>{t.replace(/_/g, " ")}</option>)}</Select></Field>
          <Field label="Framework"><Input value={a.framework} onChange={(e) => setA({ ...a, framework: e.target.value })} /></Field>
          <Field label="Team" hint="optional"><Input value={a.team} onChange={(e) => setA({ ...a, team: e.target.value })} /></Field>
          <Field label="Owner" hint="optional"><Input value={a.owner} onChange={(e) => setA({ ...a, owner: e.target.value })} /></Field>
          <Field label="Domain" hint="optional"><Input value={a.domain} onChange={(e) => setA({ ...a, domain: e.target.value })} /></Field>
        </div>
        {"risk_level" in changed && (
          <p className={cx("rounded-lg border px-3 py-2 text-[12.5px]", lowersRisk && !isAdmin ? "border-fail/30 bg-fail/8 text-fail" : "border-line bg-subtle text-muted")}>
            {lowersRisk && !isAdmin
              ? "Only an admin can lower the risk level: it picks the release policy, so lowering it loosens the gate."
              : `The next release gate uses the ${a.risk_level}-risk policy. Decisions already made keep the risk level they were made under.`}
          </p>
        )}
        <p className="text-[12px] text-faint">The slug <span className="mono">{agent.slug}</span> and the integration ({agent.integration_method}) cannot change; versions, releases and deployments refer to them. Changes are audit-logged.</p>
        {save.error && <ErrorState error={save.error} />}
        <div className="flex items-center justify-end gap-2 border-t border-line pt-4">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={blocked || !Object.keys(changed).length || save.isPending} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Save changes"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

const CARRY = ["agent_config", "model_identifier", "model_parameters", "prompt_version", "tool_schemas", "contract", "guardrail_config"] as const;

/** New immutable version of an existing agent; starts from the latest version's adapter config. */
export function NewVersionDialog({ agent, onClose, onCreated }: { agent: any; onClose: () => void; onCreated: (id: string) => void }) {
  const qc = useQueryClient();
  const kind: Integration = agent.integration_method === "sdk" ? "sdk" : "http";
  const latest = agent.versions?.[0];
  const initial = useMemo<VersionDraft>(() => {
    if (!latest) return emptyVersion;
    const bump = latest.version.replace(/(\d+)(?!.*\d)/, (d: string) => String(Number(d) + 1));
    return { ...emptyVersion, version: bump, model: latest.model_identifier ?? "", promptVersion: latest.prompt_version ?? "", advanced: true, raw: JSON.stringify(latest.adapter_config, null, 2) };
  }, [latest]);
  const [v, setV] = useState<VersionDraft>(initial);
  const save = useMutation({ meta: { success: "Version created" }, 
    mutationFn: () => {
      // Everything except the adapter carries over from the latest version; the artifact binding does not.
      const keep = latest ? Object.fromEntries(CARRY.filter((k) => latest[k] != null).map((k) => [k, latest[k]])) : {};
      return post(`/agents/${agent.id}/versions`, { ...keep, ...versionPayload(kind, v) });
    },
    onSuccess: (ver: any) => { qc.invalidateQueries({ queryKey: ["agent", agent.id] }); qc.invalidateQueries({ queryKey: ["agents"] }); onCreated(ver.id); onClose(); },
  });
  return (
    <Dialog open onClose={onClose} title={`New version of ${agent.name}`} wide>
      <div className="space-y-4">
        {latest && <p className="text-[12.5px] text-muted">Starts from <span className="mono">v{latest.version}</span>: its agent config, tool schemas, contract and guardrails carry over. The image binding does not; bind one through the API or CLI.</p>}
        <VersionFields kind={kind} v={v} set={(p) => setV({ ...v, ...p })} />
        {save.error && <ErrorState error={save.error} />}
        <div className="flex justify-end gap-2 border-t border-line pt-4">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!versionReady(kind, v) || save.isPending} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Create version"}</Button>
        </div>
      </div>
    </Dialog>
  );
}

