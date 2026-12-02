import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheckIcon as ShieldCheck } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, post, put } from "../lib/api";
import { controlLabel, evaluatorLabel } from "../lib/evaluators";
import { Button, Dialog, ErrorState, Label, Loading, Select } from "./ui";
import { CodeEditor } from "./CodeEditor";

/**
 * "Make regression test": turns one failed execution into a saved scenario that replays it.
 * The server drafts the YAML (same fixture, inputs, faults and checks; simulated conversations
 * frozen into scripted turns); the author can edit it, pick a suite, and save.
 */
export function RegressionButton({ executionId, status }: { executionId: string; status: string }) {
  const [open, setOpen] = useState(false);
  if (!["failed", "error", "inconclusive"].includes(status)) return null;
  return (
    <>
      <Button size="sm" className="shrink-0 whitespace-nowrap" onClick={() => setOpen(true)} title="Save this situation as a scenario so the failure is tested in every future run">
        <ShieldCheck size={12} /> Make regression test
      </Button>
      {open && <RegressionDialog draftUrl={`/scenario-executions/${executionId}/regression-draft`} onClose={() => setOpen(false)} />}
    </>
  );
}

/**
 * "Make regression test" for a failed production trace (a monitor's check): the draft replays the
 * conversation up to the failed turn. `afterSave` offers a follow-up, such as resolving the finding.
 */
export function ProductionRegressionButton({ evaluationId, afterSave, size = "sm" }: { evaluationId: string; afterSave?: (scenario: any) => React.ReactNode; size?: "sm" | "md" }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size={size} className="shrink-0 whitespace-nowrap" onClick={() => setOpen(true)} title="Save this production conversation as a scenario so the failure is tested before every release">
        <ShieldCheck size={12} /> Make regression test
      </Button>
      {open && (
        <RegressionDialog
          draftUrl={`/online-evaluations/${evaluationId}/regression-draft`}
          intro="This scenario replays the production conversation up to the turn that failed, with the monitor's checks. Before saving, add the data the test system should start with (fixture): production data is not copied."
          afterSave={afterSave}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

export function RegressionDialog({ draftUrl, intro, afterSave, onClose }: { draftUrl: string; intro?: string; afterSave?: (scenario: any) => React.ReactNode; onClose: () => void }) {
  const qc = useQueryClient();
  const draft = useQuery({ queryKey: ["regression-draft", draftUrl], queryFn: () => api(draftUrl), staleTime: Infinity });
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites") });
  const [yaml, setYaml] = useState("");
  const [suiteId, setSuiteId] = useState("");
  useEffect(() => { if (draft.data && !yaml) setYaml(draft.data.yaml); }, [draft.data, yaml]);

  const save = useMutation({
    mutationFn: async () => {
      const sc = await post("/scenarios", { yaml });
      if (suiteId) {
        // Read the suite fresh so scenarios added meanwhile are kept.
        const suite = await api(`/test-suites/${suiteId}`);
        await put(`/test-suites/${suiteId}/scenarios`, { scenario_ids: [...suite.scenarios.map((s: any) => s.id), sc.id] });
      }
      return sc;
    },
    meta: { success: "Regression test saved" },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["suites"] });
      qc.invalidateQueries({ queryKey: ["scenarios"] });
    },
  });

  return (
    <Dialog open onClose={onClose} title="Make regression test" wide>
      {draft.isLoading ? <Loading rows={5} /> : draft.error ? <ErrorState error={draft.error} /> : save.data ? (
        <div className="space-y-3">
          <p className="text-[13.5px]">
            Saved as <span className="mono font-medium">{save.data.slug}</span>
            {suiteId ? <> and added to <span className="font-medium">{(suites.data ?? []).find((s: any) => s.id === suiteId)?.name ?? "the suite"}</span>. It runs in every future run of that suite.</> : ". Add it to a suite to run it automatically."}
          </p>
          {afterSave?.(save.data)}
          <div className="flex justify-end gap-2">
            <Button onClick={onClose}>Close</Button>
            <Link to={`/scenarios/${save.data.id}`} className={afterSave ? "inline-flex h-8 items-center rounded-lg border border-line px-3 text-[13px] hover:bg-subtle" : "inline-flex h-8 items-center rounded-lg border border-brand bg-brand px-3 text-[13px] font-medium text-brand-fg hover:opacity-90"}>Open scenario</Link>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <p className="text-[13px] text-muted">
            {intro ?? "This scenario replays the failed execution with the same data, inputs and checks. Once saved, the failure is tested in every run, so it cannot come back unnoticed."}
          </p>
          {draft.data.failed_checks?.length > 0 && (
            <div>
              <Label>What failed</Label>
              <ul className="space-y-1 rounded-lg border border-line bg-subtle/40 px-3 py-2 text-[12.5px]">
                {draft.data.failed_checks.map((c: any, i: number) => (
                  <li key={i}><span className="font-medium">{c.control ? controlLabel(c.control) : evaluatorLabel(c.evaluator)}</span> <span className="text-muted">— {c.reason}</span></li>
                ))}
              </ul>
            </div>
          )}
          {draft.data.notes?.length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-[12.5px] text-muted">
              {draft.data.notes.map((n: string, i: number) => <li key={i}>{n}</li>)}
            </ul>
          )}
          <div>
            <Label hint="you can edit it before saving">Scenario</Label>
            <CodeEditor value={yaml} onChange={setYaml} rows={14} maxHeight="50vh" aria-label="Scenario YAML" />
          </div>
          <div>
            <Label hint="optional">Add to suite</Label>
            <Select value={suiteId} onChange={(e) => setSuiteId(e.target.value)} aria-label="Add to suite">
              <option value="">Don't add to a suite</option>
              {(suites.data ?? []).map((s: any) => <option key={s.id} value={s.id}>{s.name} ({s.scenarios.length} scenarios)</option>)}
            </Select>
          </div>
          {save.error && <ErrorState error={save.error} />}
          <div className="flex justify-end gap-2">
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="primary" disabled={save.isPending || !yaml.trim()} onClick={() => save.mutate()}>{save.isPending ? "Saving…" : "Save regression test"}</Button>
          </div>
        </div>
      )}
    </Dialog>
  );
}
