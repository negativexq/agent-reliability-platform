import { useQuery } from "@tanstack/react-query";
import { WarningOctagonIcon as AlertOctagon, RobotIcon as Bot, FlaskIcon as FlaskConical, ShieldSlashIcon as ShieldX, WarningIcon as TriangleAlert } from "@phosphor-icons/react";
import { Link, useNavigate } from "react-router-dom";
import { DataTable, Empty, PageHeader, Panel, Progress, Query, Stat, Status } from "../components/ui";
import { api } from "../lib/api";
import { ago, pct } from "../lib/format";

export function OverviewPage() {
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api("/overview"), refetchInterval: 10_000 });
  const nav = useNavigate();
  return (
    <>
      <PageHeader title="Fleet overview" subtitle="Every number on this page is computed from recorded evaluation data." />
      <Query q={q}>
        {(d: any) => {
          const dec = d.counts.release_decisions;
          return (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
                <Stat icon={Bot} label="Registered agents" value={d.counts.agents} foot={[["With a release", d.fleet.filter((a: any) => a.release_status).length]]} />
                <Stat icon={TriangleAlert} label="Needs attention" value={d.counts.agents_attention} tone={d.counts.agents_attention ? "warn" : undefined} hint="critical failures or a blocked release" />
                <Stat icon={FlaskConical} label="Evaluation runs" value={d.counts.runs} bars={[...d.recent_runs].reverse().map((r: any) => r.pass_rate ?? null)} hint="pass rate of the latest runs" />
                <Stat icon={ShieldX} label="Blocked releases" value={dec.BLOCK ?? 0} tone={dec.BLOCK ? "fail" : undefined} foot={[["Passed", dec.PASS ?? 0], ["In review", dec.REVIEW ?? 0]]} />
                <Stat icon={AlertOctagon} label="Critical findings" value={d.critical_findings.length} tone={d.critical_findings.length ? "fail" : "pass"} hint="most recent 10" />
              </div>

              <Panel title="Agent fleet" description="Latest version, last evaluation and release state of every agent." pad={false}>
                {d.fleet.length === 0 ? (
                  <Empty title="No agents registered">Run <code className="mono">make demo</code> or register an agent from the Agents page.</Empty>
                ) : (
                  <DataTable
                    data={d.fleet}
                    onRowClick={(a: any) => nav(`/agents/${a.id}`)}
                    columns={[
                      { header: "Agent", accessorKey: "name", cell: ({ row }) => <div><div className="font-medium">{row.original.name}</div><div className="mono text-faint">{row.original.slug}</div></div> },
                      { header: "Version", accessorKey: "latest_version", cell: (c) => <span className="mono">{c.getValue() ?? "—"}</span> },
                      { header: "Risk", accessorKey: "risk_level", cell: (c) => <Status value={c.getValue()} /> },
                      { header: "Team", accessorKey: "team" },
                      { header: "Last evaluation", id: "run", cell: ({ row }) => { const r = row.original.last_run; return r ? <span className="flex items-center gap-2"><Status value={r.status} /><span className="text-muted">{ago(r.created_at)}</span></span> : <span className="text-faint">never</span>; } },
                      { header: "Pass rate", id: "pass", cell: ({ row }) => <span className="tabular-nums">{pct(row.original.last_run?.pass_rate)}</span> },
                      { header: "Critical", id: "crit", cell: ({ row }) => { const n = row.original.last_run?.critical_failures; return n == null ? "—" : <span className={n ? "font-medium text-fail" : "text-pass"}>{n}</span>; } },
                      { header: "Release", accessorKey: "release_status", cell: (c) => <Status value={c.getValue()} /> },
                    ]}
                  />
                )}
              </Panel>

              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-2">
                <Panel title="Recent evaluation runs" description="Latest runs across agents, newest first." actions={<Link to="/runs" className="text-[12.5px] font-medium text-muted hover:text-fg">All runs</Link>} pad={false}>
                  <DataTable
                    data={d.recent_runs}
                    empty="No runs yet"
                    dense
                    onRowClick={(r: any) => nav(`/runs/${r.id}`)}
                    columns={[
                      { header: "Run", id: "a", cell: ({ row }) => (
                        <div className="flex min-w-0 items-center gap-2">
                          <Status value={row.original.status} compact />
                          <span className="truncate whitespace-nowrap">{row.original.agent?.slug}<span className="mono ml-1 text-faint">@{row.original.agent_version?.version}</span></span>
                        </div>
                      ) },
                      { header: "Results", id: "p", cell: ({ row }) => (
                        <div className="flex items-center gap-2.5">
                          <div className="w-20 lg:w-24"><Progress counts={row.original.progress} total={row.original.total_executions} /></div>
                          <span className="w-11 text-right text-[12px] tabular-nums text-muted">{pct(row.original.pass_rate)}</span>
                        </div>
                      ) },
                      { header: "", accessorKey: "created_at", cell: (c) => <span className="block text-right whitespace-nowrap text-faint">{ago(c.getValue())}</span> },
                    ]}
                  />
                </Panel>
                <Panel title="Critical findings" description="Critical evaluator failures, newest first." pad={false}>
                  {d.critical_findings.length === 0 ? (
                    <Empty title="No critical failures recorded" />
                  ) : (
                    <ul className="divide-y divide-line">
                      {d.critical_findings.map((f: any, i: number) => (
                        <li key={i} className="px-4 py-3 transition-colors hover:bg-subtle/40">
                          <div className="flex items-center gap-2">
                            <Status value="FAIL" />
                            <span className="mono">{f.evaluator}</span>
                            {f.control && <span className="mono text-warn">{f.control}</span>}
                            <span className="ml-auto text-xs text-faint">{ago(f.created_at)}</span>
                          </div>
                          <div className="mt-0.5 text-muted">{f.reason}</div>
                          <div className="mt-0.5 flex gap-3 text-xs">
                            <Link className="text-info hover:underline" to={`/runs/${f.run_id}?execution=${f.execution_id}`}>{f.case_key}</Link>
                            {f.trace_id && <Link className="text-info hover:underline" to={`/traces/${f.trace_id}`}>trace</Link>}
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
              </div>
            </div>
          );
        }}
      </Query>
    </>
  );
}
