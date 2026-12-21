import { PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { Field, IconButton, NumberInput, TagInput } from "./forms";
import { Button, Input, Select } from "./ui";

/**
 * Faults to inject (Chaos Lab), as rows: where it happens, what goes wrong, and when. The fault
 * types and what each does come from GET /chaos/catalog, filtered by the kind of target.
 * Produces the same objects as the `faults:` list of a scenario (FaultSpec).
 */

export type Fault = Record<string, any>;

const kindOf = (target: string) => (target === "agent" ? "agent" : target === "worker" ? "worker" : "service");
const human = (t: string) => t.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"];

/** Catalog text names parameters (`status_code`); say them as the form labels them instead. */
const plain = (t: string) => t.replace(/`status_code`/g, "the status code").replace(/`delay_ms`/g, "the delay").replace(/`fields`/g, "the chosen fields").replace(/`wait_for` conversations/g, "the chosen number of conversations").replace(/`/g, "");

export const NEW_FAULT: Fault = { target: "agent", type: "http_error", status_code: 503, occurrences: 1 };

export function FaultEditor({ value, onChange, targets }: { value: Fault[]; onChange: (v: Fault[]) => void; targets?: string[] }) {
  const cat = useQuery({ queryKey: ["chaos-catalog"], queryFn: () => api("/chaos/catalog") });
  const kinds: Record<string, Record<string, string>> = Object.fromEntries(Object.entries((cat.data as any)?.targets ?? {}).map(([k, v]: any) => [k, v.faults]));
  const set = (i: number, f: Fault) => onChange(value.map((x, j) => (j === i ? f : x)));
  return (
    <div className="space-y-2">
      {value.map((f, i) => {
        const kind = kindOf(f.target ?? "");
        const types = kinds[kind] ?? {};
        const patch = (p: Fault) => {
          const next: Fault = { ...f, ...p };
          for (const [k, v] of Object.entries(p)) if (v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length)) delete next[k];
          set(i, next);
        };
        // Waiting for others only works when it sees every request; the count belongs to it alone.
        const typed = (type: string): Fault => (type === f.type ? {} : type === "wait_for_others" ? { type, occurrences: 0 } : f.type === "wait_for_others" ? { type, occurrences: 1, wait_for: null } : { type });
        const changeType = (type: string) => patch(typed(type));
        const changeTarget = (target: string) => {
          const k = kindOf(target);
          const allowed = Object.keys(kinds[k] ?? {});
          const type = allowed.includes(f.type) ? f.type : allowed[0] ?? f.type;
          const { match, ...rest } = f;
          // A turn applies to the agent only, a method / path to services only.
          const keep = match && (k === "agent" ? (match.turn != null ? { turn: match.turn } : null) : k === "service" ? (match.method || match.path ? { method: match.method, path: match.path } : null) : null);
          const next: Fault = { ...rest, ...typed(type), target, type, ...(keep ? { match: keep } : {}) };
          if (next.wait_for == null) delete next.wait_for;
          set(i, next);
        };
        const match = f.match ?? {};
        const setMatch = (p: Fault) => {
          const m = { ...match, ...p };
          for (const k of Object.keys(m)) if (m[k] == null || m[k] === "") delete m[k];
          patch({ match: Object.keys(m).length ? m : null });
        };
        return (
          <div key={i} className="rounded-lg border border-line">
            <div className="flex items-start gap-2 border-b border-line bg-subtle/40 px-3 py-2">
              <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-2">
                {targets ? (
                  <Select value={f.target} onChange={(e) => changeTarget(e.target.value)} aria-label={`Fault ${i + 1} target`}>
                    <option value="agent">The agent (connection to it)</option>
                    <option value="worker">The platform worker</option>
                    {targets.map((t) => <option key={t} value={t}>{t}</option>)}
                    {f.target && !["agent", "worker", ...targets].includes(f.target) && <option value={f.target}>{f.target}</option>}
                  </Select>
                ) : (
                  <>
                    <Input className="mono" value={f.target ?? ""} list="fault-targets" aria-label={`Fault ${i + 1} target`} placeholder="agent, worker or a service such as refund-service" onChange={(e) => changeTarget(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-"))} />
                    <datalist id="fault-targets"><option value="agent" /><option value="worker" /></datalist>
                  </>
                )}
                <Select value={f.type} onChange={(e) => changeType(e.target.value)} aria-label={`Fault ${i + 1} type`}>
                  {Object.keys(types).map((t) => <option key={t} value={t}>{human(t)}</option>)}
                  {!(f.type in types) && <option value={f.type}>{human(f.type ?? "")}</option>}
                </Select>
              </div>
              <IconButton label="Remove fault" onClick={() => onChange(value.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton>
            </div>
            <div className="space-y-3 p-3">
              {types[f.type] && <p className="text-[12.5px] text-muted">{plain(types[f.type] ?? "")}</p>}
              {kind === "service" && targets === undefined && <p className="text-[12px] text-faint">A service target only works when the agent version declares it as a test target.</p>}
              <div className="grid gap-3 sm:grid-cols-3">
                {["http_error", "partial_success"].includes(f.type) && (
                  <Field label="Status code" hint={f.type === "http_error" ? "default 503" : "default 500"}><NumberInput value={f.status_code ?? null} min={400} max={599} step={1} onChange={(status_code) => patch({ status_code })} /></Field>
                )}
                {f.type === "slow_response" && (
                  <Field label="Delay" hint="milliseconds, default 1500"><NumberInput value={f.delay_ms ?? null} min={0} max={120000} step={100} onChange={(delay_ms) => patch({ delay_ms })} /></Field>
                )}
                {f.type === "wait_for_others" ? (
                  <>
                    <Field label="Conversations to wait for" hint="default 2"><NumberInput value={f.wait_for ?? null} min={2} max={10} step={1} onChange={(wait_for) => patch({ wait_for })} /></Field>
                    <Field label="Longest wait" hint="milliseconds, default 2000; below the agent's own timeout"><NumberInput value={f.delay_ms ?? null} min={0} max={120000} step={100} onChange={(delay_ms) => patch({ delay_ms })} /></Field>
                  </>
                ) : (
                  <Field label="How many times" hint="0 = every time"><NumberInput value={f.occurrences ?? 1} min={0} max={100} step={1} onChange={(occurrences) => patch({ occurrences: occurrences ?? 1 })} /></Field>
                )}
                <Field label="Let through first" hint="requests before it starts"><NumberInput value={f.after ?? 0} min={0} max={100} step={1} onChange={(after) => patch({ after: after || null })} /></Field>
              </div>
              {f.type === "missing_fields" && (
                <Field label="Fields removed from the answer" hint="default: status"><TagInput value={f.fields ?? []} onChange={(fields) => patch({ fields })} placeholder="status, refund_id" /></Field>
              )}
              {kind === "agent" && (
                <Field label="Only on turn" hint="optional, 0 = the first message" className="sm:w-1/3"><NumberInput value={match.turn ?? null} min={0} max={49} step={1} onChange={(turn) => setMatch({ turn })} /></Field>
              )}
              {kind === "service" && (
                <div className="grid gap-3 sm:grid-cols-[10rem_minmax(0,1fr)]">
                  <Field label="Only for method" hint="optional">
                    <Select value={match.method ?? ""} onChange={(e) => setMatch({ method: e.target.value || null })}>
                      <option value="">Any</option>
                      {METHODS.map((m) => <option key={m} value={m}>{m}</option>)}
                    </Select>
                  </Field>
                  <Field label="Only for path" hint="optional, e.g. /refunds"><Input className="mono" value={match.path ?? ""} onChange={(e) => setMatch({ path: e.target.value || null })} /></Field>
                </div>
              )}
              <Field label="Note" hint="optional"><Input value={f.description ?? ""} onChange={(e) => patch({ description: e.target.value || null })} placeholder="Refund service is down for the first request" /></Field>
            </div>
          </div>
        );
      })}
      <Button type="button" size="sm" variant="ghost" disabled={value.length >= 20} onClick={() => onChange([...value, { ...NEW_FAULT }])}><PlusIcon size={12} /> Add a fault</Button>
    </div>
  );
}
