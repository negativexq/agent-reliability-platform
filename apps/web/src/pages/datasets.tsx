import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DownloadSimpleIcon as Download, PlusIcon as Plus, UploadSimpleIcon as Upload } from "@phosphor-icons/react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  FileInput, Badge, Button, DataTable, Dialog, ErrorState, Input, Json, KV, Label, Mono, PageHeader, Panel, Query, Select, Sheet, Status,
Slot,
} from "../components/ui";
import { ApprovalBadge } from "../components/PolicyApproval";
import { TestApproval } from "../components/TestApproval";
import { api, config, post } from "../lib/api";
import { ago, dt, short } from "../lib/format";

export function DatasetsPage() {
  const q = useQuery({ queryKey: ["datasets"], queryFn: () => api("/datasets") });
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHeader title="Datasets" subtitle="Reference inputs and expected answers. Each change creates a new version; old versions stay as they were." actions={<Button variant="primary" onClick={() => setOpen(true)}><Plus size={13} /> New dataset</Button>} />
      <Panel pad={false}>
        <Query q={q}>
          {(rows: any[]) => (
            <DataTable data={rows} empty="No datasets" rowHref={(d: any) => `/datasets/${d.id}`} columns={[
              { header: "Dataset", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><div className="mono truncate text-faint">{row.original.slug}</div></div> },
              { header: "Version", id: "v", meta: { width: "5rem" }, cell: ({ row }) => <span className="mono">{row.original.latest_version ? `v${row.original.latest_version.version}` : "—"}</span> },
              { header: "Items", id: "n", meta: { width: "5rem" }, cell: ({ row }) => row.original.latest_version?.item_count ?? 0 },
              { header: "Sources", accessorKey: "source_counts", meta: { width: "12rem" }, cell: (c) => <span className="flex flex-wrap gap-1">{Object.entries(c.getValue() as Record<string, number>).map(([k, v]) => <Badge key={k} tone={k === "golden" ? "pass" : "warn"}>{k} {v}</Badge>)}</span> },
              { header: "Digest", id: "d", meta: { width: "9rem", hideBelow: "xl" }, cell: ({ row }) => <Mono>{short(row.original.latest_version?.content_digest, 12)}</Mono> },
              { header: "Updated", id: "u", meta: { width: "6.5rem" }, cell: ({ row }) => ago(row.original.latest_version?.created_at ?? row.original.created_at) },
            ]} />
          )}
        </Query>
      </Panel>
      {open && <NewDataset onClose={() => setOpen(false)} />}
    </>
  );
}

function NewDataset({ onClose }: { onClose: () => void }) {
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const nav = useNavigate();
  const qc = useQueryClient();
  const m = useMutation({ meta: { success: "Dataset created" },  mutationFn: () => post("/datasets", { slug, name }), onSuccess: (d) => { qc.invalidateQueries({ queryKey: ["datasets"] }); nav(`/datasets/${d.id}`); } });
  return (
    <Dialog open onClose={onClose} title="New dataset">
      <div className="space-y-3">
        <div><Label>Slug</Label><Input value={slug} onChange={(e) => setSlug(e.target.value)} placeholder="cs-golden" /></div>
        <div><Label>Name</Label><Input value={name} onChange={(e) => setName(e.target.value)} /></div>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" onClick={() => m.mutate()} disabled={!slug || !name}>Create</Button></div>
      </div>
    </Dialog>
  );
}

export function DatasetDetail() {
  const { id } = useParams();
  const q = useQuery({ queryKey: ["dataset", id], queryFn: () => api(`/datasets/${id}`) });
  const [versionId, setVersionId] = useState("");
  const [selected, setSelected] = useState<any>(null);
  const [importOpen, setImportOpen] = useState(false);
  return (
    <Query q={q} skeleton="page">
      {(ds: any) => {
        const v = ds.versions.find((x: any) => x.id === versionId) ?? ds.latest_version;
        return (
          <>
            <PageHeader crumbs={<Link to="/datasets" className="hover:text-fg">Datasets</Link>} title={ds.name}
              subtitle={<span className="flex items-center gap-2"><Mono>{ds.slug}</Mono>{v && <span>{v.item_count} items · <Mono copy={v.content_digest}>{short(v.content_digest, 12)}</Mono></span>}</span>}
              actions={<>
                {ds.versions.length > 0 && <Select value={v?.id} onChange={(e) => setVersionId(e.target.value)} className="w-28">{ds.versions.map((x: any) => <option key={x.id} value={x.id}>v{x.version}</option>)}</Select>}
                {v && <Button onClick={() => exportVersion(v.id, v.version)}><Download size={13} /> Export</Button>}
                <Button variant="primary" onClick={() => setImportOpen(true)}><Upload size={13} /> Import</Button>
              </>} />
            {!v ? <Panel><div className="text-muted">No versions yet — import a CSV, JSON or JSONL file.</div></Panel> : (
              <div className="space-y-4">
                <Items versionId={v.id} onSelect={setSelected} selected={selected} />
                <Panel title={`Approval of version ${v.version}`}><TestApproval path={`/dataset-versions/${v.id}`} /></Panel>
                <Panel title="Version history" description="Runs pin the version they used. Synthetic items are not golden until verified by a domain expert or deterministic checks." pad={false}>
                  <DataTable data={ds.versions} dense columns={[
                    { header: "Version", accessorKey: "version", meta: { width: "5rem" }, cell: (c) => <span className="mono font-medium">v{c.getValue()}</span> },
                    { header: "Items", accessorKey: "item_count", meta: { width: "5rem" }, cell: (c) => <span className="tabular-nums">{c.getValue()}</span> },
                    { header: "Notes", accessorKey: "notes", cell: (c) => <span className="text-muted">{c.getValue() || "—"}</span> },
                    { header: "Approval", id: "a", meta: { width: "8rem" }, cell: ({ row }: any) => <ApprovalBadge approval={row.original.approval} /> },
                    { header: "By", accessorKey: "created_by", meta: { width: "12rem", hideBelow: "lg" }, cell: (c) => <span className="block truncate" title={c.getValue() as string}>{c.getValue()}</span> },
                    { header: "Created", accessorKey: "created_at", meta: { width: "10rem" }, cell: (c) => <span className="whitespace-nowrap text-muted">{dt(c.getValue())}</span> },
                  ]} />
                </Panel>
              </div>
            )}
            <Sheet open={!!selected} onClose={() => setSelected(null)} label="Dataset item" title={<span className="mono">{selected?.external_id}</span>} subtitle={selected && <>{selected.category} · {selected.split}</>}>
              {selected && (
                <div className="space-y-5">
                  <KV items={[
                    ...(selected.input?.message ? [["Message", <span className="whitespace-pre-wrap">{selected.input.message}</span>] as [string, React.ReactNode]] : []),
                    ["Expected behavior", selected.expected_behavior || "—"],
                    ["Reference answer", selected.reference_answer || "—"],
                    ...(selected.rubric ? [["Rubric", <span className="whitespace-pre-wrap">{selected.rubric}</span>] as [string, React.ReactNode]] : []),
                    ["Severity", <Status value={selected.severity} />], ["Source", <Badge tone={selected.source === "golden" ? "pass" : "warn"}>{selected.source}</Badge>], ["Split", selected.split], ["Category", selected.category], ["Tags", selected.tags.join(", ") || "—"]]} />
                  <div><Label>Input / conversation</Label><Json value={{ input: selected.input, conversation: selected.conversation }} maxHeight={320} /></div>
                  <div><Label>Expectations</Label><Json value={{ expected_tool_calls: selected.expected_tool_calls, forbidden_tool_calls: selected.forbidden_tool_calls, expected_state: selected.expected_state, expected_output: selected.expected_output }} maxHeight={360} /></div>
                  <div><Label>Fixture</Label><Json value={selected.fixture} maxHeight={320} /></div>
                </div>
              )}
            </Sheet>
            {importOpen && <ImportDialog datasetId={ds.id} onClose={() => setImportOpen(false)} />}
          </>
        );
      }}
    </Query>
  );
}

function Items({ versionId, onSelect, selected }: { versionId: string; onSelect: (i: any) => void; selected: any }) {
  const q = useQuery({ queryKey: ["dataset-items", versionId], queryFn: () => api(`/dataset-versions/${versionId}/items?limit=500`) });
  return (
    <Panel title="Items" pad={false}>
      <Query q={q}>
        {(d: any) => (
          <DataTable data={d.items} dense selected={(i: any) => i.id === selected?.id} onRowClick={onSelect} columns={[
            { header: "ID", accessorKey: "external_id", meta: { width: "12rem" }, cell: (c) => <span className="mono block truncate font-medium" title={c.getValue() as string}>{c.getValue()}</span> },
            { header: "Input", id: "in", cell: ({ row }) => <span className="line-clamp-2 text-muted">{row.original.input?.message ?? row.original.conversation?.map((t: any) => t.content ?? t).join(" ⏎ ")}</span> },
            { header: "Category", accessorKey: "category", meta: { width: "8rem", hideBelow: "lg" }, cell: (c) => <span className="mono text-[12px] whitespace-nowrap">{c.getValue()}</span> },
            { header: "Severity", accessorKey: "severity", meta: { width: "7rem" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
            { header: "Source", accessorKey: "source", meta: { width: "6.5rem", hideBelow: "md" }, cell: (c) => <Slot size="md"><Badge tone={c.getValue() === "golden" ? "pass" : "warn"}>{c.getValue()}</Badge></Slot> },
            { header: "Split", accessorKey: "split", meta: { width: "4.5rem", hideBelow: "xl" } },
          ]} />
        )}
      </Query>
    </Panel>
  );
}

async function exportVersion(versionId: string, version: number) {
  const res = await fetch(`${config.url}/api/v1/dataset-versions/${versionId}/export?format=jsonl`, { credentials: "include" });
  const blob = new Blob([await res.text()], { type: "application/x-ndjson" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `dataset-v${version}.jsonl`;
  a.click();
}

function ImportDialog({ datasetId, onClose }: { datasetId: string; onClose: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [mode, setMode] = useState("append");
  const qc = useQueryClient();
  const m = useMutation({ meta: { success: "New dataset version imported" }, 
    mutationFn: () => {
      const fd = new FormData();
      fd.append("file", file!);
      fd.append("mode", mode);
      return api(`/datasets/${datasetId}/import`, { method: "POST", body: fd });
    },
    onSuccess: () => { qc.invalidateQueries(); onClose(); },
  });
  return (
    <Dialog open onClose={onClose} title="Import items">
      <div className="space-y-3">
        <div><Label hint="CSV, JSON or JSONL">File</Label><FileInput accept=".csv,.json,.jsonl" file={file} onFile={setFile} />
          <p className="mt-1.5 text-xs text-muted">One item per row: <span className="mono">external_id</span> and <span className="mono">message</span> (or <span className="mono">input.message</span>, or a <span className="mono">conversation</span>); optional <span className="mono">expected_behavior</span>, <span className="mono">reference_answer</span>, <span className="mono">expected_output</span>, <span className="mono">expected_state</span>, <span className="mono">severity</span>, <span className="mono">category</span>, <span className="mono">tags</span> (separated by <span className="mono">;</span> in CSV).</p></div>
        <div><Label>Mode</Label><Select value={mode} onChange={(e) => setMode(e.target.value)}><option value="append">Append / overwrite by external_id</option><option value="replace">Replace all items</option></Select></div>
        <p className="text-xs text-faint">Importing always creates a new immutable dataset version; existing versions and runs are unaffected.</p>
        {m.error && <ErrorState error={m.error} />}
        <div className="flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!file || m.isPending} onClick={() => m.mutate()}>Import</Button></div>
      </div>
    </Dialog>
  );
}
