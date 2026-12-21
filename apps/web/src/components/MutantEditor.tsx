import { PlusIcon, TrashIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { Field, IconButton, KeyValueEditor } from "./forms";
import { slugify } from "./ScenarioForm";
import { Button, Input } from "./ui";

/**
 * Behavioural mutants (Mutation Lab) as a form. Each mutant is a deliberate defect: a change to
 * the agent's config for one isolated run. Settings are written as dotted paths
 * (overrides.check_ownership = false) and sent as the nested `patch` the API expects.
 */

export type Mutant = { id: string; description: string; patch: Record<string, any>; expected_detection: string; category?: string | null };

const ID = /^[a-z0-9][a-z0-9\-_]{0,63}$/;
export const mutantsReady = (ms: Mutant[]) => ms.length > 0 && ms.every((m) => ID.test(m.id) && (!m.category || ID.test(m.category)) && Object.keys(m.patch).length > 0) && new Set(ms.map((m) => m.id)).size === ms.length;

/** {overrides: {a: false}} → {"overrides.a": false}. Lists and empty maps stay whole. */
function flatten(o: Record<string, any>, prefix = ""): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [k, v] of Object.entries(o)) {
    if (v && typeof v === "object" && !Array.isArray(v) && Object.keys(v).length) Object.assign(out, flatten(v, `${prefix}${k}.`));
    else out[`${prefix}${k}`] = v;
  }
  return out;
}

function unflatten(flat: Record<string, any>): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [path, v] of Object.entries(flat)) {
    const parts = path.split(".").filter(Boolean);
    if (!parts.length) continue;
    let node = out;
    parts.slice(0, -1).forEach((p) => { node = node[p] = node[p] && typeof node[p] === "object" ? node[p] : {}; });
    node[parts[parts.length - 1]!] = v;
  }
  return out;
}

export function MutantEditor({ value, onChange }: { value: Mutant[]; onChange: (v: Mutant[]) => void }) {
  const scenarios = useQuery({ queryKey: ["scenarios"], queryFn: () => api("/scenarios") });
  const set = (i: number, m: Partial<Mutant>) => onChange(value.map((x, j) => (j === i ? { ...x, ...m } : x)));
  return (
    <div className="space-y-2">
      {value.map((m, i) => {
        const autoId = !m.id || m.id === `m-${slugify(value[i]!.description)}`;
        const dup = value.some((x, j) => j !== i && x.id === m.id);
        return (
          <div key={i} className="space-y-3 rounded-lg border border-line p-3">
            <div className="flex items-start gap-2">
              <Field label="What goes wrong" className="min-w-0 flex-1">
                <Input value={m.description} placeholder="Refunds are allowed on orders of other customers"
                  onChange={(e) => set(i, { description: e.target.value, ...(autoId ? { id: `m-${slugify(e.target.value)}`.slice(0, 64) } : {}) })} />
              </Field>
              <div className="pt-5"><IconButton label="Remove defect" onClick={() => onChange(value.filter((_, j) => j !== i))}><TrashIcon size={13} /></IconButton></div>
            </div>
            <Field label="Agent settings it changes" hint="a dotted path the agent reads from its config, e.g. overrides.check_ownership">
              <KeyValueEditor value={flatten(m.patch)} onChange={(flat) => set(i, { patch: unflatten(flat) })} keyLabel="overrides.check_ownership" valueLabel="false" addLabel="Add a setting" minRows={1} />
            </Field>
            <div className="grid gap-3 sm:grid-cols-3">
              <Field label="Test that should catch it" hint="optional">
                <Input value={m.expected_detection} list="mutant-scenarios" onChange={(e) => set(i, { expected_detection: e.target.value })} />
              </Field>
              <Field label="Category" hint="optional, own score">
                <Input className="mono" value={m.category ?? ""} placeholder="refund_safety" list="mutant-categories" onChange={(e) => set(i, { category: e.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, "_") || null })} />
              </Field>
              <Field label="ID" hint={dup ? "already used by another defect" : "lowercase, shown in results"}>
                <Input className="mono" value={m.id} onChange={(e) => set(i, { id: e.target.value.toLowerCase() })} />
              </Field>
            </div>
          </div>
        );
      })}
      <datalist id="mutant-scenarios">{((scenarios.data as any[]) ?? []).map((s) => <option key={s.slug} value={s.slug} />)}</datalist>
      <datalist id="mutant-categories">{[...new Set(value.map((m) => m.category).filter(Boolean))].map((c) => <option key={c} value={c!} />)}</datalist>
      <Button type="button" size="sm" variant="ghost" onClick={() => onChange([...value, { id: "", description: "", patch: {}, expected_detection: "" }])}><PlusIcon size={12} /> Add a defect</Button>
    </div>
  );
}
