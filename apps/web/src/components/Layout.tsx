import { useQuery } from "@tanstack/react-query";
import { Activity, Bot, Boxes, Bug, Cpu, Database, FileClock, FlaskConical, Gauge, Gavel, GitCompare, Inbox, ListChecks, Moon, Rocket, Scale, Server, Settings, ShieldAlert, ShieldCheck, SlidersHorizontal, Stamp, Sun, Waypoints, Zap } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { api, config } from "../lib/api";
import { cx } from "./ui";

// Only implemented modules are listed (§35). Future modules live in docs/product/backlog.md.
const NAV: { group: string; items: { to: string; label: string; icon: any }[] }[] = [
  { group: "Workspace", items: [
    { to: "/", label: "Overview", icon: Gauge },
    { to: "/agents", label: "Agents", icon: Bot },
  ] },
  { group: "Evaluation", items: [
    { to: "/datasets", label: "Datasets", icon: Database },
    { to: "/suites", label: "Test Suites", icon: ListChecks },
    { to: "/runs", label: "Evaluation Runs", icon: FlaskConical },
    { to: "/experiments", label: "Experiments", icon: GitCompare },
    { to: "/evaluators", label: "Evaluators", icon: Boxes },
    { to: "/review", label: "Review Queue", icon: Inbox },
  ] },
  { group: "Judges", items: [
    { to: "/judges", label: "LLM Judges", icon: Gavel },
    { to: "/calibration", label: "Calibration", icon: SlidersHorizontal },
    { to: "/model-providers", label: "Model Providers", icon: Cpu },
  ] },
  { group: "Reliability", items: [
    { to: "/policies", label: "Policies", icon: Scale },
    { to: "/chaos", label: "Chaos Lab", icon: Zap },
    { to: "/mutations", label: "Mutation Lab", icon: Bug },
  ] },
  { group: "Security & Governance", items: [
    { to: "/security", label: "Security", icon: ShieldAlert },
    { to: "/guardrails", label: "Guardrails", icon: ShieldCheck },
    { to: "/approvals", label: "Approvals", icon: Stamp },
  ] },
  { group: "Operations", items: [
    { to: "/traces", label: "Traces", icon: Waypoints },
    { to: "/releases", label: "Releases", icon: Rocket },
    { to: "/environments", label: "Environments", icon: Server },
  ] },
  { group: "Administration", items: [
    { to: "/audit", label: "Audit Logs", icon: FileClock },
    { to: "/settings", label: "Settings", icon: Settings },
  ] },
];

function useTheme() {
  const [dark, setDark] = useState(() => localStorage.getItem("agentrel.theme") !== "light");
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("agentrel.theme", dark ? "dark" : "light");
  }, [dark]);
  return [dark, setDark] as const;
}

export function Layout() {
  const [dark, setDark] = useTheme();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => fetch(`${config.url}/health`).then((r) => r.ok),
    refetchInterval: 15000,
    retry: false,
  });
  const me = useQuery({ queryKey: ["agents-lite"], queryFn: () => api("/agents"), retry: false });
  return (
    <div className="flex h-full">
      <aside className="flex w-56 shrink-0 flex-col border-r border-line bg-panel">
        <div className="flex h-12 items-center gap-2 border-b border-line px-4">
          <Activity size={16} className="text-pass" />
          <span className="font-semibold tracking-tight">AgentReliability</span>
        </div>
        <nav className="flex-1 overflow-y-auto px-2 py-3">
          {NAV.map((g) => (
            <div key={g.group} className="mb-4">
              <div className="mb-1 px-2 text-[11px] font-medium tracking-wide text-faint uppercase">{g.group}</div>
              {g.items.map((i) => (
                <NavLink
                  key={i.to}
                  to={i.to}
                  end={i.to === "/"}
                  className={({ isActive }) =>
                    cx("flex h-7 items-center gap-2 rounded-md px-2 text-[13px]", isActive ? "bg-subtle font-medium text-fg" : "text-muted hover:bg-subtle hover:text-fg")
                  }
                >
                  <i.icon size={14} />
                  {i.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="flex items-center justify-between border-t border-line px-3 py-2 text-xs text-muted">
          <span className="flex items-center gap-1.5" title={config.url}>
            <span className={cx("h-1.5 w-1.5 rounded-full", health.data ? "bg-pass" : "bg-fail")} />
            {health.data ? "API connected" : "API unreachable"}
            {me.error ? " · auth error" : ""}
          </span>
          <button onClick={() => setDark(!dark)} className="hover:text-fg" aria-label="Toggle theme">
            {dark ? <Sun size={13} /> : <Moon size={13} />}
          </button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-6 py-5">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
