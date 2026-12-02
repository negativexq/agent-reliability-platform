import { useQuery } from "@tanstack/react-query";
import { WarningOctagonIcon as AlertOctagon, RobotIcon as Bot, FlaskIcon as FlaskConical, ShieldSlashIcon as ShieldX, WarningIcon as TriangleAlert } from "@phosphor-icons/react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, DataTable, Empty, KV, Mono, PageHeader, Panel, Progress, Query, Sheet, Stat, Status } from "../components/ui";
import { GettingStarted } from "../components/GettingStarted";
import { controlLabel, evaluatorLabel } from "../lib/evaluators";
import { ReasonText } from "../components/ReasonText";
import { api } from "../lib/api";
import { ago, pct } from "../lib/format";
import { RateSpark } from "../components/Sparkline";

export function OverviewPage() {
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api("/overview"), refetchInterval: 10_000 });
  const [finding, setFinding] = useState<any>(null);
  return (
    <>
      <PageHeader title="Fleet overview" subtitle="How your agents are doing right now, from their latest test results." />
      <Query q={q} skeleton="content">
        {(d: any) => {
          const dec = d.counts.release_decisions;
          // Open critical failures: those in each agent's latest run. The findings list below is
          // capped at the 10 newest, so its length is not a count.
          const openCritical = d.fleet.reduce((n: number, a: any) => n + (a.last_run?.critical_failures ?? 0), 0);
          return (
            <div className="space-y-4">
              <GettingStarted />
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
                <Stat icon={Bot} label="Registered agents" value={d.counts.agents} foot={[["With a release", d.fleet.filter((a: any) => a.release_status).length]]} />
                <Stat icon={TriangleAlert} label="Needs attention" value={d.counts.agents_attention} tone={d.counts.agents_attention ? "warn" : undefined} hint="critical failures or a blocked release" />
                <Stat icon={FlaskConical} label="Evaluation runs" value={d.counts.runs} bars={[...d.recent_runs].reverse().map((r: any) => r.pass_rate ?? null)} hint={`in total · bars: pass rate of the last ${d.recent_runs.length}`} />
                <Stat icon={ShieldX} label="Blocked releases" value={dec.BLOCK ?? 0} tone={dec.BLOCK ? "fail" : undefined} foot={[["Passed", dec.PASS ?? 0], ["In review", dec.REVIEW ?? 0]]} />
                <Stat icon={AlertOctagon} label="Critical failures" value={openCritical} tone={openCritical ? "fail" : "pass"} hint="in each agent's latest run" />
              </div>

              <Panel title="Agent fleet" description="Latest version, last evaluation and release state of every agent." pad={false}>
                {d.fleet.length === 0 ? (
                  <Empty title="No agents yet">Register the agent you want to test on the Agents page. To explore with sample data instead, run <code className="mono">make demo</code>.</Empty>
                ) : (
                  <DataTable
                    data={d.fleet}
                    rowHref={(a: any) => `/agents/${a.id}`}
                    columns={[
                      { header: "Agent", accessorKey: "name", cell: ({ row }) => <div className="min-w-0"><div className="truncate font-medium" title={row.original.name}>{row.original.name}</div><div className="truncate text-[11.5px] text-faint"><span className="mono">{row.original.slug}</span>{row.original.team ? ` · ${row.original.team}` : ""}</div></div> },
                      { header: "Version", accessorKey: "latest_version", meta: { width: "6rem" }, cell: (c) => <span className="mono">{c.getValue() ?? "—"}</span> },
                      { header: "Risk", accessorKey: "risk_level", meta: { width: "8rem", hideBelow: "xl" }, cell: (c) => <Status value={c.getValue()} slot="md" /> },
                      { header: "Last evaluation", id: "run", meta: { width: "11rem" }, cell: ({ row }) => { const r = row.original.last_run; return r ? <span className="flex items-center gap-2"><Status value={r.status} /><span className="truncate text-muted">{r.agent_version && r.agent_version !== row.original.latest_version ? <><span className="mono text-fg">{r.agent_version}</span> · </> : null}{ago(r.created_at)}</span></span> : <span className="text-faint">never</span>; } },
                      { header: "Pass rate", id: "pass", meta: { width: "6.5rem" }, cell: ({ row }) => <span className="tabular-nums">{pct(row.original.last_run?.pass_rate)}</span> },
                      { header: "Trend", id: "trend", meta: { width: "7.5rem", hideBelow: "xl" }, cell: ({ row }) => { const t = row.original.trend; return t ? <RateSpark points={t.points} suite={t.suite} /> : <span className="text-faint">—</span>; } },
                      { header: "Critical", id: "crit", meta: { width: "5.5rem" }, cell: ({ row }) => { const n = row.original.last_run?.critical_failures; return n == null ? "—" : <span className={n ? "font-medium text-fail" : "text-pass"}>{n}</span>; } },
                      { header: "Release", accessorKey: "release_status", meta: { width: "9.5rem" }, cell: (c) => <Status value={c.getValue()} slot="lg" /> },
                    ]}
                  />
                )}
              </Panel>

              <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-2">
                <Panel title="Recent evaluation runs" description="Latest runs across agents, newest first." actions={<Link to="/runs" className="text-[12.5px] font-medium text-muted hover:text-fg">All runs</Link>} pad={false}>
                  <DataTable
                    data={d.recent_runs}
                    empty="No runs yet"
                    dense
                    rowHref={(r: any) => `/runs/${r.id}`}
                    columns={[
                      { header: "Run", id: "a", cell: ({ row }) => (
                        <div className="flex min-w-0 items-center gap-2">
                          <Status value={row.original.status} compact />
                          <span className="truncate whitespace-nowrap">{row.original.agent?.slug}<span className="mono ml-1 text-faint">@{row.original.agent_version?.version}</span></span>
                        </div>
                      ) },
                      { header: "Results", id: "p", meta: { width: "11rem" }, cell: ({ row }) => (
                        <div className="flex items-center gap-2.5">
                          <div className="w-20 xl:w-24"><Progress counts={row.original.progress} total={row.original.total_executions} /></div>
                          <span className="w-11 text-right text-[12px] tabular-nums text-muted">{pct(row.original.pass_rate)}</span>
                        </div>
                      ) },
                      { header: "", accessorKey: "created_at", meta: { width: "6rem" }, cell: (c) => <span className="block text-right whitespace-nowrap text-faint">{ago(c.getValue())}</span> },
                    ]}
                  />
                </Panel>
                <Panel title="Critical findings" description="Critical evaluator failures, newest first." pad={false}>
                  {d.critical_findings.length === 0 ? (
                    <Empty title="No critical failures recorded" />
                  ) : (
                    <ul className="divide-y divide-line">
                      {d.critical_findings.map((f: any, i: number) => (
                        <li key={i}>
                          <button onClick={() => setFinding(f)} className="flex w-full items-start gap-3 px-4 py-2.5 text-left transition-colors hover:bg-subtle/50">
                            <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-fail" aria-hidden />
                            <span className="min-w-0 flex-1">
                              <span className="block truncate font-medium">{f.case_name ?? f.case_key}</span>
                              <span className="mt-0.5 flex min-w-0 items-center gap-2 text-xs text-muted">
                                <span className="truncate">{evaluatorLabel(f.evaluator)}</span>
                                {f.control && <Badge tone="warn" className="shrink-0">{controlLabel(f.control)}</Badge>}
                              </span>
                            </span>
                            <span className="shrink-0 pt-0.5 text-xs text-faint">{ago(f.created_at)}</span>
                          </button>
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
      <Sheet open={!!finding} onClose={() => setFinding(null)} label="Critical finding" title={finding?.case_name ?? finding?.case_key} subtitle={finding && <span className="inline-flex items-center gap-2"><Status value="FAIL" /><Status value="critical" /><span>{ago(finding.created_at)}</span></span>}>
        {finding && (
          <div className="space-y-5">
            <section>
              <h3 className="mb-1 text-xs font-medium text-muted">What went wrong</h3>
              <p className="text-[15px] font-medium">{evaluatorLabel(finding.evaluator)}</p>
              {finding.control && <p className="mt-1 text-[13px] text-muted">Breaks the <span className="font-medium text-warn">{controlLabel(finding.control)}</span> control.</p>}
            </section>
            <section>
              <h3 className="mb-1 text-xs font-medium text-muted">Evaluator explanation</h3>
              <ReasonText reason={finding.reason} />
            </section>
            <KV items={[
              ["Scenario", <Mono>{finding.case_key}</Mono>],
              ["Evaluator", <Mono>{finding.evaluator}</Mono>],
              ["Control", finding.control ? <Mono>{finding.control}</Mono> : "—"],
              ["Execution", <Mono copy={finding.execution_id}>{String(finding.execution_id).slice(0, 8)}</Mono>],
            ]} />
            <div className="flex flex-wrap gap-2">
              <Link className="inline-flex h-8 items-center rounded-md bg-brand px-3 text-[13px] font-medium text-brand-fg hover:opacity-90" to={`/runs/${finding.run_id}?execution=${finding.execution_id}`}>Open execution</Link>
              {finding.trace_id && <Link className="inline-flex h-8 items-center rounded-md border border-line px-3 text-[13px] hover:bg-subtle" to={`/traces/${finding.trace_id}`}>View trace</Link>}
            </div>
          </div>
        )}
      </Sheet>
    </>
  );
}
