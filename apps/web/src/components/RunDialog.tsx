import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { useNavigate } from "react-router-dom";
import { z } from "zod";
import { api, post } from "../lib/api";
import { versionLabel } from "../lib/format";
import { Button, Dialog, ErrorState, Input, Label, Select } from "./ui";

const schema = z
  .object({
    agent_version_id: z.string().uuid("select a version"),
    suite_id: z.string().optional(),
    dataset_version_id: z.string().optional(),
    repeat: z.string().regex(/^\d*$/, "number").optional(),
    name: z.string().max(200).optional(),
    environment: z.string().optional(),
  })
  .refine((v) => v.suite_id || v.dataset_version_id, { message: "select a suite or a dataset", path: ["suite_id"] });

type Form = z.infer<typeof schema>;

export function RunDialog({ open, onClose, versions, defaultVersion }: { open: boolean; onClose: () => void; versions: { id: string; version: string }[]; defaultVersion?: string }) {
  const suites = useQuery({ queryKey: ["suites"], queryFn: () => api("/test-suites"), enabled: open });
  const datasets = useQuery({ queryKey: ["datasets"], queryFn: () => api("/datasets"), enabled: open });
  const envs = useQuery({ queryKey: ["environments"], queryFn: () => api("/environments"), enabled: open });
  const qc = useQueryClient();
  const nav = useNavigate();
  const { register, handleSubmit, formState, watch, setValue } = useForm<Form>({
    resolver: zodResolver(schema),
    defaultValues: { agent_version_id: defaultVersion ?? versions[0]?.id, suite_id: "", dataset_version_id: "", repeat: "", environment: "" },
  });
  const m = useMutation({ meta: { success: "Evaluation run started" }, 
    mutationFn: (f: Form) =>
      post("/evaluation-runs", {
        agent_version_id: f.agent_version_id,
        suite_id: f.suite_id || null,
        dataset_version_id: f.dataset_version_id || null,
        repeat: f.repeat ? Number(f.repeat) : null,
        name: f.name,
        environment: serving.some((e: any) => e.slug === f.environment) ? f.environment : null, // stale after a version change
      }),
    onSuccess: (run) => {
      qc.invalidateQueries();
      onClose();
      nav(`/runs/${run.id}`);
    },
  });
  const err = formState.errors;
  // Environments where the chosen version is the one serving now.
  const serving = ((envs.data as any[]) ?? []).filter((e) => e.active?.agent_version?.id === watch("agent_version_id") && ["DEPLOYED", "HEALTHY"].includes(e.active?.status));
  // Select is a controlled component (value + onChange(e.target.value)) without a name, so it
  // is bound through watch/setValue rather than register().
  const bind = (k: "agent_version_id" | "suite_id" | "dataset_version_id" | "environment") => ({
    value: watch(k) ?? "",
    onChange: (e: { target: { value: string } }) =>
      setValue(k, e.target.value, { shouldValidate: formState.isSubmitted, shouldDirty: true }),
  });
  return (
    <Dialog open={open} onClose={onClose} title="Run evaluation">
      <form className="space-y-3" onSubmit={handleSubmit((f) => m.mutate(f))}>
        <div>
          <Label>Agent version</Label>
          <Select aria-label="Agent version" {...bind("agent_version_id")}>
            {versions.map((v) => (
              <option key={v.id} value={v.id}>{versionLabel(v)}</option>
            ))}
          </Select>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label>Test suite</Label>
            <Select aria-label="Test suite" {...bind("suite_id")}>
              <option value="">—</option>
              {(suites.data ?? []).map((s: any) => (
                <option key={s.id} value={s.id}>{s.name} ({s.scenarios.length})</option>
              ))}
            </Select>
          </div>
          <div>
            <Label hint="latest version">Dataset</Label>
            <Select aria-label="Dataset" {...bind("dataset_version_id")}>
              <option value="">—</option>
              {(datasets.data ?? []).filter((d: any) => d.latest_version).map((d: any) => (
                <option key={d.id} value={d.latest_version.id}>{d.slug} v{d.latest_version.version}</option>
              ))}
            </Select>
          </div>
        </div>
        {err.suite_id && <div className="text-xs text-fail">{err.suite_id.message}</div>}
        {serving.length > 0 && (
          <div>
            <Label hint="where the scenarios send their requests">Run against</Label>
            <Select aria-label="Run against" {...bind("environment")}>
              <option value="">The version's registered endpoint</option>
              {serving.map((e: any) => <option key={e.slug} value={e.slug}>{e.name} deployment · {e.active.endpoint}</option>)}
            </Select>
            <p className="mt-1 text-[12px] text-muted">A release policy that requires artifact provenance only counts runs against a deployment of this exact image.</p>
          </div>
        )}
        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label hint="override scenario repeat">Repeat</Label>
            <Input placeholder="from scenario" {...register("repeat")} />
          </div>
          <div>
            <Label>Name</Label>
            <Input placeholder="optional" {...register("name")} />
          </div>
        </div>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2 pt-1">
          <Button type="button" onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={m.isPending}>{m.isPending ? "Queuing…" : "Start run"}</Button>
        </div>
      </form>
    </Dialog>
  );
}
