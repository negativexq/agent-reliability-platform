import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button, confirmAction, ErrorState, Input, Label, Query, Select } from "./ui";
import { NumberInput } from "./forms";
import { api, post } from "../lib/api";
import { LOCALE } from "../lib/format";

type Retention = { trace_retention_days: number | null; check_retention_days: number | null };
type Deleted = { traces: number; spans: number; sessions_updated: number; not_told_apart?: number };
type Kind = {
  field: keyof Retention; title: string; what: string; about: string; forever: string; option: string;
  min: number; presets: number[]; note: string; shorter: string;
};

const KINDS: Kind[] = [
  {
    field: "trace_retention_days", title: "Production traces", what: "production traces",
    about: "Traces your agents send in production, with their spans and conversation summaries.",
    forever: "until they are deleted", option: "Until deleted", min: 7, presets: [30, 90, 180, 365],
    note: "Counted from when the platform received the trace. Expired traces are deleted once an hour. Test runs are never expired: their evidence backs release decisions, and it holds only synthetic data.",
    shorter: "Within the next hour, production traces stored longer ago than that are deleted, with their spans. This cannot be undone. Test runs, check results and findings are kept.",
  },
  {
    field: "check_retention_days", title: "Check results", what: "check results",
    about: "What the monitors found in each trace they checked. A million of them take about 1 GB.",
    forever: "for good", option: "For good", min: 30, presets: [90, 180, 365],
    note: "Some stay longer: the newest results of each agent version, which failure rates are compared with, and those an open finding points at. Findings and incidents are never deleted.",
    shorter: "Within the next hour, check results stored longer ago than that are deleted. This cannot be undone. Findings are kept, and so are the results that open findings and comparisons still need.",
  },
];

export function RetentionSettings({ isAdmin }: { isAdmin: boolean }) {
  const q = useQuery<Retention>({ queryKey: ["retention"], queryFn: () => api("/workspace/retention") });
  return (
    <div className="space-y-6">
      <Query q={q}>{(r: Retention) => (
        <div className="space-y-6">
          {KINDS.map((k) => <RetentionForm key={`${k.field}:${r[k.field]}`} kind={k} stored={r[k.field]} editable={isAdmin} />)}
        </div>
      )}</Query>
      {isAdmin && <ErasureForm />}
    </div>
  );
}

function RetentionForm({ kind, stored, editable }: { kind: Kind; stored: number | null; editable: boolean }) {
  const qc = useQueryClient();
  const initial = stored == null ? "" : kind.presets.includes(stored) ? String(stored) : "custom";
  const [choice, setChoice] = useState(initial);
  const [custom, setCustom] = useState<number | null>(stored);
  const days = choice === "" ? null : choice === "custom" ? custom : Number(choice);
  const dirty = days !== stored || (choice === "custom" && days == null);
  const valid = choice === "" || (days != null && Number.isInteger(days) && days >= kind.min && days <= 3650);
  const save = useMutation({
    meta: { success: "Retention period saved" },
    mutationFn: () => api("/workspace/retention", { method: "PUT", json: { [kind.field]: days } }),
    onSuccess: (data) => qc.setQueryData(["retention"], data),
  });

  async function submit() {
    if (!dirty || !valid) return;
    const shorter = days != null && (stored == null || days < stored);
    if (shorter && !(await confirmAction({
      title: `Keep ${kind.what} for ${days} days?`,
      body: kind.shorter,
      confirmLabel: `Save and delete older ${kind.what.split(" ").pop()}`,
    }))) return;
    save.mutate();
  }

  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }} aria-label={kind.title}>
      <div>
        <h3 className="text-[13.5px] font-semibold">{kind.title}</h3>
        <p className="mt-0.5 text-[12px] text-muted">{kind.about} They are kept {stored == null ? kind.forever : `for ${stored.toLocaleString(LOCALE)} days`}.</p>
      </div>
      <div className="rounded-xl border border-line bg-panel p-4">
        <div className="flex flex-wrap items-end gap-3">
          <div className="w-full sm:w-56">
            <Label>Keep for</Label>
            <Select value={choice} disabled={!editable} onChange={(e) => setChoice(e.target.value)} aria-label={`Keep ${kind.what} for`}>
              <option value="">{kind.option}</option>
              {kind.presets.map((d) => <option key={d} value={String(d)}>{d} days</option>)}
              <option value="custom">Another number of days</option>
            </Select>
          </div>
          {choice === "custom" && (
            <div className="w-32">
              <Label hint={`${kind.min} to 3650`}>Days</Label>
              <NumberInput value={custom} onChange={setCustom} min={kind.min} max={3650} step={1} aria-label={`Days to keep ${kind.what}`} />
            </div>
          )}
        </div>
        {!valid && <p className="mt-2 text-[12px] text-fail" role="alert">Choose a whole number of days from {kind.min} to 3650.</p>}
        <p className="mt-3 text-[12px] text-muted">{kind.note}</p>
      </div>
      {save.error && <ErrorState error={save.error} />}
      {editable ? (
        <div className="flex justify-end gap-2">
          <Button type="button" disabled={!dirty || save.isPending} onClick={() => { setChoice(initial); setCustom(stored); }}>Discard</Button>
          <Button type="submit" variant="primary" disabled={!dirty || !valid || save.isPending}>{save.isPending ? "Saving…" : "Save"}</Button>
        </div>
      ) : (
        <p className="text-[12px] text-faint">Only admins can change how long {kind.what} are kept.</p>
      )}
    </form>
  );
}

function ErasureForm() {
  const qc = useQueryClient();
  const [by, setBy] = useState<"user_id" | "session_id">("user_id");
  const [value, setValue] = useState("");
  const erase = useMutation({
    mutationFn: (): Promise<Deleted> => post("/traces/deletions", { [by]: value.trim() }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["traces"] }); qc.invalidateQueries({ queryKey: ["sessions"] }); },
  });
  const what = by === "user_id" ? "end user" : "conversation";

  async function submit() {
    const id = value.trim();
    if (!id) return;
    if (!(await confirmAction({
      title: `Delete every production trace of this ${what}?`,
      body: by === "user_id"
        ? "Their traces and whole conversations are deleted, including turns that did not repeat the user id. This cannot be undone. The audit log records how many traces were deleted, not the id."
        : "Every trace of the conversation is deleted. This cannot be undone. The audit log records how many traces were deleted, not the id.",
      confirmLabel: "Delete traces",
    }))) return;
    erase.mutate();
  }

  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <div>
        <h3 className="text-[13.5px] font-semibold">Delete an end user's data</h3>
        <p className="mt-0.5 text-[12px] text-muted">For an erasure request: deletes the production traces that carry this <span className="mono">user.id</span> or <span className="mono">session.id</span>. Check results and findings are not deleted with them; they hold masked previews only.</p>
      </div>
      <div className="grid grid-cols-1 gap-3 rounded-xl border border-line bg-panel p-4 sm:flex sm:flex-wrap sm:items-end">
        <div className="sm:w-44">
          <Label>Find traces by</Label>
          <Select value={by} onChange={(e) => { setBy(e.target.value as typeof by); erase.reset(); }} aria-label="Find traces by">
            <option value="user_id">End user id</option>
            <option value="session_id">Conversation id</option>
          </Select>
        </div>
        <div className="min-w-0 sm:min-w-[12rem] sm:flex-1">
          <Label>{by === "user_id" ? "End user id" : "Conversation id"}</Label>
          <Input value={value} onChange={(e) => { setValue(e.target.value); erase.reset(); }} maxLength={200} className="mono w-full" aria-label={by === "user_id" ? "End user id" : "Conversation id"} />
        </div>
        <Button type="submit" variant="danger" disabled={!value.trim() || erase.isPending}>{erase.isPending ? "Deleting…" : "Delete traces"}</Button>
      </div>
      {erase.error && <ErrorState error={erase.error} />}
      {erase.data && (
        <p className="text-[12.5px] text-muted" role="status">
          {erase.data.traces === 0 ? `No production traces carry that ${what} id.` : `Deleted ${erase.data.traces} trace${erase.data.traces === 1 ? "" : "s"} and ${erase.data.spans} span${erase.data.spans === 1 ? "" : "s"}.`}
        </p>
      )}
      {!!erase.data?.not_told_apart && (
        <p className="text-[12.5px] text-warn" role="alert">
          {erase.data.not_told_apart === 1 ? "1 trace holds" : `${erase.data.not_told_apart} traces hold`} only the masked form of this id, and may belong to other people. {erase.data.not_told_apart === 1 ? "It was" : "They were"} not deleted. To find such ids in new traces, set <span className="mono">AGENTREL_IDENTITY_KEY</span>.
        </p>
      )}
    </form>
  );
}
