import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon as Plus, TrashIcon as Trash } from "@phosphor-icons/react";
import { useEffect, useMemo, useState } from "react";
import { Button, ErrorState, Input, Query, Textarea } from "./ui";
import { Check, IconButton } from "./forms";
import { api, ApiError, post } from "../lib/api";

type Rule = { name: string; pattern: string };
type Policy = { types: string[]; rules: Rule[] };
type Stored = Policy & { built_in: string[] };

const BUILT_IN: Record<string, [string, string]> = {
  credit_card: ["Card numbers (Luhn checked)", "last 4 digits kept"],
  tr_national_id: ["Turkish national ids (check digits)", "[TR_NATIONAL_ID]"],
  iban: ["IBANs (mod-97 checked)", "last 4 characters kept"],
};
const OPTIONAL: { type: string; label: string; hint: string }[] = [
  { type: "email", label: "Email addresses", hint: "Also masks support and system addresses the agent is meant to share." },
  { type: "phone", label: "Turkish mobile numbers", hint: "Matched by shape only: an order or tracking number of the same shape is masked too." },
  { type: "person_name", label: "Names of people", hint: "Found where the data says it is a name (customer_name, “my name is …”, “Sayın …”) and wherever the same request repeats it. A name that nothing announces stays." },
  { type: "address", label: "Postal addresses", hint: "Address fields, and text with a street and a number, Turkish or English. City and country fields stay." },
];
const MAX_RULES = 20;
const SAMPLE = "Sayın Ayşe Yılmaz, kaydınız CUST-482913, onay ayse@example.com adresine gitti. Kart 4111 1111 1111 1111.";

/** Validation messages from the API, by rule index and field: {"0.pattern": "..."} */
function ruleErrors(error: unknown, prefix: string[]): Record<string, string> {
  const out: Record<string, string> = {};
  const details = error instanceof ApiError && Array.isArray(error.details) ? error.details : [];
  for (const d of details as any[]) {
    const loc: unknown[] = (d.loc ?? []).filter((x: unknown) => x !== "body");
    if (prefix.every((p, i) => loc[i] === p) && typeof loc[prefix.length] === "number") {
      const key = `${loc[prefix.length]}.${loc[prefix.length + 1] ?? ""}`;
      out[key] = String(d.ctx?.error ?? d.msg ?? "invalid").replace(/^Value error, /, "");
    }
  }
  return out;
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function PiiPolicySettings({ isAdmin }: { isAdmin: boolean }) {
  const q = useQuery<Stored>({ queryKey: ["pii-policy"], queryFn: () => api("/workspace/pii-policy") });
  return <Query q={q}>{(stored: Stored) => <PolicyForm key={JSON.stringify(stored)} stored={stored} editable={isAdmin} />}</Query>;
}

function PolicyForm({ stored, editable }: { stored: Stored; editable: boolean }) {
  const qc = useQueryClient();
  const [types, setTypes] = useState<string[]>(stored.types);
  const [rules, setRules] = useState<Rule[]>(stored.rules);
  const [sample, setSample] = useState(SAMPLE);
  const policy: Policy = useMemo(() => ({ types, rules: rules.filter((r) => r.name || r.pattern) }), [types, rules]);
  const dirty = JSON.stringify(policy) !== JSON.stringify({ types: stored.types, rules: stored.rules });

  const save = useMutation({
    meta: { success: "Personal data policy saved" },
    mutationFn: () => api("/workspace/pii-policy", { method: "PUT", json: policy }),
    onSuccess: (data) => qc.setQueryData(["pii-policy"], data),
  });
  const previewInput = useDebounced({ policy, text: sample }, 300);
  const preview = useQuery({
    queryKey: ["pii-policy-preview", previewInput],
    queryFn: () => post("/workspace/pii-policy/preview", previewInput),
    enabled: previewInput.text.trim() !== "",
    retry: false,
    placeholderData: (prev) => prev,
  });
  // a rule the API refuses is shown on its row, from whichever call found it first
  const errors = { ...ruleErrors(preview.error, ["policy", "rules"]), ...ruleErrors(save.error, ["rules"]) };
  const setRule = (i: number, patch: Partial<Rule>) => setRules((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const toggle = (t: string, on: boolean) => setTypes((ts) => (on ? [...new Set([...ts, t])].sort() : ts.filter((x) => x !== t)));

  return (
    <form className="space-y-6" onSubmit={(e) => { e.preventDefault(); if (dirty) save.mutate(); }}>
      {!editable && <p className="rounded-lg border border-line bg-subtle/60 px-3 py-2 text-[12.5px] text-muted">Only admins can change what is masked.</p>}

      <div>
        <h3 className="text-[13.5px] font-semibold">Always masked</h3>
        <p className="mt-0.5 mb-2 text-[12px] text-muted">Validated by checksum, so they are rarely mistaken for something else. These cannot be turned off.</p>
        <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-panel">
          {stored.built_in.map((t) => (
            <li key={t} className="flex items-center justify-between gap-4 px-4 py-2.5 text-[13px]">
              <span>{BUILT_IN[t]?.[0] ?? t}</span>
              <span className="mono text-[11.5px] text-faint">{BUILT_IN[t]?.[1] ?? `[${t.toUpperCase()}]`}</span>
            </li>
          ))}
        </ul>
      </div>

      <div>
        <h3 className="text-[13.5px] font-semibold">Also mask</h3>
        <p className="mt-0.5 mb-2 text-[12px] text-muted">Without a checksum to prove them, so they are off unless you turn them on.</p>
        <div className="space-y-2.5 rounded-xl border border-line bg-panel p-4">
          {OPTIONAL.map((o) => (
            <Check key={o.type} checked={types.includes(o.type)} onChange={(v) => toggle(o.type, v)} disabled={!editable} hint={o.hint}>{o.label}</Check>
          ))}
        </div>
      </div>

      <div>
        <div className="mb-2 flex items-end justify-between gap-3">
          <div>
            <h3 className="text-[13.5px] font-semibold">Your own rules</h3>
            <p className="mt-0.5 text-[12px] text-muted">A name and an RE2 regular expression. A match is replaced by the name in capitals, such as [CUSTOMER_NO].</p>
          </div>
          {editable && (
            <Button type="button" size="sm" disabled={rules.length >= MAX_RULES} onClick={() => setRules((rs) => [...rs, { name: "", pattern: "" }])}>
              <Plus size={13} /> Add rule
            </Button>
          )}
        </div>
        {rules.length === 0 ? (
          <p className="rounded-xl border border-dashed border-line px-4 py-3 text-[12.5px] text-faint">No rules. Add one for identifiers only your business uses, such as customer or policy numbers.</p>
        ) : (
          <ul className="space-y-2">
            {rules.map((r, i) => (
              <li key={i} className="rounded-xl border border-line bg-panel p-3">
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,180px)_minmax(0,1fr)_auto]">
                  <Input aria-label={`Rule ${i + 1} name`} placeholder="customer_no" value={r.name} disabled={!editable} onChange={(e) => setRule(i, { name: e.target.value })} className="mono" />
                  <Input aria-label={`Rule ${i + 1} pattern`} placeholder="CUST-\d{6}" value={r.pattern} disabled={!editable} onChange={(e) => setRule(i, { pattern: e.target.value })} className="mono" />
                  {editable && <IconButton label={`Remove rule ${r.name || i + 1}`} onClick={() => setRules((rs) => rs.filter((_, j) => j !== i))}><Trash size={15} /></IconButton>}
                </div>
                {["name", "pattern", ""].map((f) => errors[`${i}.${f}`] && (
                  <p key={f} className="mt-1.5 text-[12px] text-fail" role="alert">{f ? `${f[0]!.toUpperCase()}${f.slice(1)}: ` : ""}{errors[`${i}.${f}`]!.replace(/^name: /, "")}</p>
                ))}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <h3 className="text-[13.5px] font-semibold">Try it</h3>
        <p className="mt-0.5 mb-2 text-[12px] text-muted">What the policy on this page, saved or not, would store for this text.</p>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <Textarea aria-label="Sample text" rows={4} value={sample} onChange={(e) => setSample(e.target.value)} />
          <div className="rounded-lg border border-line bg-subtle/50 px-3 py-2 text-[13px]" aria-live="polite">
            {preview.data ? (
              <>
                <p className="whitespace-pre-wrap break-words">{preview.data.masked}</p>
                <p className="mt-2 text-[12px] text-muted">
                  {preview.data.matches.length ? `${preview.data.matches.length} masked: ${[...new Set(preview.data.matches.map((m: any) => m.type))].join(", ")}` : "Nothing masked."}
                </p>
              </>
            ) : (
              <p className="text-faint">{preview.isError ? "Fix the rule above to see the result." : "Type some text to see what is masked."}</p>
            )}
          </div>
        </div>
      </div>

      {save.error && !Object.keys(ruleErrors(save.error, ["rules"])).length && <ErrorState error={save.error} />}
      {editable && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <p className="max-w-md text-[12px] text-muted">Applies to traces, test runs and judge prompts from the moment you save. Data stored earlier is not masked again.</p>
          <div className="flex gap-2">
            <Button type="button" disabled={!dirty || save.isPending} onClick={() => { setTypes(stored.types); setRules(stored.rules); save.reset(); }}>Discard</Button>
            <Button type="submit" variant="primary" disabled={!dirty || save.isPending}>{save.isPending ? "Saving…" : "Save policy"}</Button>
          </div>
        </div>
      )}
    </form>
  );
}
