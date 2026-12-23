import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTheme } from "../lib/theme";
import { BellIcon as Bell, BellRingingIcon as BellRinging, BinocularsIcon as Binoculars, SirenIcon as Siren, FireIcon as Fire, ChartLineIcon as ChartLine, ChatsCircleIcon as Chats, CheckCircleIcon as CheckCircle, KeyIcon as Key, PlugsConnectedIcon as PlugsConnected, UserCircleIcon as UserCircle, PulseIcon as Activity, RobotIcon as Bot, CubeIcon as Boxes, BugIcon as Bug, CaretRightIcon as ChevronRight, CpuIcon as Cpu, DatabaseIcon as Database, ClockCounterClockwiseIcon as FileClock, FlaskIcon as FlaskConical, GaugeIcon as Gauge, GavelIcon as Gavel, GitDiffIcon as GitCompare, TrayIcon as Inbox, ListChecksIcon as ListChecks, MoonIcon as Moon, SignOutIcon as SignOut, SidebarSimpleIcon as PanelLeft, RocketLaunchIcon as Rocket, ScalesIcon as Scale, MagnifyingGlassIcon as Search, HardDrivesIcon as Server, GearSixIcon as Settings, ShieldWarningIcon as ShieldAlert, ShieldCheckIcon as ShieldCheck, SlidersHorizontalIcon as SlidersHorizontal, StampIcon as Stamp, SealCheckIcon as Seal, SunIcon as Sun, PathIcon as Waypoints, LightningIcon as Zap } from "@phosphor-icons/react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, NavLink, Outlet, useLocation, useNavigate, useNavigationType } from "react-router-dom";
import { api, ApiError, config, post } from "../lib/api";
import { LOCALE } from "../lib/format";
import { cx, pageTitle } from "./ui";

type NavItem = { to: string; label: string; icon: any; hint?: string };

// Only implemented modules are listed (§35). Future modules live in docs/product/backlog.md.
const NAV: { group: string; items: NavItem[] }[] = [
  { group: "Workspace", items: [
    { to: "/", label: "Overview", icon: Gauge, hint: "fleet health and recent decisions" },
    { to: "/agents", label: "Agents", icon: Bot, hint: "registered agents and versions" },
  ] },
  { group: "Evaluate", items: [
    { to: "/datasets", label: "Datasets", icon: Database },
    { to: "/suites", label: "Test suites", icon: ListChecks },
    { to: "/runs", label: "Evaluation runs", icon: FlaskConical },
    { to: "/experiments", label: "Experiments", icon: GitCompare },
    { to: "/evaluators", label: "Evaluators", icon: Boxes },
    { to: "/review", label: "Review queue", icon: Inbox },
  ] },
  { group: "Judges", items: [
    { to: "/judges", label: "LLM judges", icon: Gavel },
    { to: "/calibration", label: "Calibration", icon: SlidersHorizontal },
    { to: "/model-providers", label: "Model providers", icon: Cpu },
  ] },
  { group: "Reliability", items: [
    { to: "/policies", label: "Policies", icon: Scale },
    { to: "/chaos", label: "Chaos lab", icon: Zap },
    { to: "/mutations", label: "Mutation lab", icon: Bug },
  ] },
  { group: "Security & governance", items: [
    { to: "/security", label: "Security", icon: ShieldAlert },
    { to: "/guardrails", label: "Guardrails", icon: ShieldCheck },
    { to: "/approvals", label: "Approvals", icon: Stamp },
    { to: "/gateways", label: "Tool gateways", icon: Seal, hint: "signed receipts of tool calls" },
  ] },
  { group: "Ship", items: [
    { to: "/releases", label: "Releases", icon: Rocket, hint: "release decisions and reviews" },
    { to: "/environments", label: "Environments", icon: Server, hint: "deployments, promotion, rollback" },
    { to: "/metrics", label: "Metrics", icon: ChartLine },
    { to: "/monitors", label: "Monitors", icon: Binoculars, hint: "checks on production traces" },
    { to: "/findings", label: "Findings", icon: Siren, hint: "production regressions and critical failures" },
    { to: "/incidents", label: "Incidents", icon: Fire, hint: "findings grouped for follow-up, with an owner" },
    { to: "/alerts", label: "Alerts", icon: BellRinging, hint: "webhook, Slack and e-mail notifications" },
    { to: "/traces", label: "Traces", icon: Waypoints },
    { to: "/sessions", label: "Sessions", icon: Chats },
  ] },
  { group: "Administration", items: [
    { to: "/audit", label: "Audit log", icon: FileClock },
    { to: "/settings", label: "Settings", icon: Settings },
  ] },
];
const ALL = NAV.flatMap((g) => g.items.map((i) => ({ ...i, group: g.group })));

// Detail routes whose path does not start with their section's nav path.
const ALIASES: [string, string][] = [["/deployments", "/environments"], ["/scenarios", "/suites"], ["/calibration-runs", "/calibration"]];

function current(rawPath: string) {
  const alias = ALIASES.find(([from]) => rawPath.startsWith(from + "/"));
  const pathname = alias ? alias[1] + rawPath.slice(alias[0].length) : rawPath;
  const exact = ALL.find((i) => i.to === pathname);
  if (exact) return exact;
  if (pathname === "/") return ALL[0]!;
  const section = ALL.filter((i) => i.to !== "/" && (pathname === i.to || pathname.startsWith(i.to + "/"))).sort((a, b) => b.to.length - a.to.length)[0];
  // An unknown path is the not-found page; the breadcrumb must not claim it is the overview.
  return section ?? { to: pathname, label: "Page not found", icon: Gauge, group: "Workspace" };
}

function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [idx, setIdx] = useState(0);
  const nav = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const results = useMemo(() => {
    const t = q.trim().toLowerCase();
    return t ? ALL.filter((i) => `${i.label} ${i.group} ${i.hint ?? ""}`.toLowerCase().includes(t)) : ALL;
  }, [q]);
  useEffect(() => {
    if (open) {
      setQ("");
      setIdx(0);
      setTimeout(() => input.current?.focus(), 0);
    }
  }, [open]);
  if (!open) return null;
  const go = (i: NavItem) => {
    nav(i.to);
    onClose();
  };
  return (
    <div className="animate-fade fixed inset-0 z-50 flex items-start justify-center bg-[oklch(0.15_0.01_240/0.45)] p-4 pt-[14vh] backdrop-blur-[2px]" onMouseDown={onClose}>
      <div className="animate-dialog w-full max-w-lg overflow-hidden rounded-xl border border-line bg-panel shadow-[0_24px_60px_-12px_oklch(0.15_0.02_240/0.35)]" onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-modal="true" aria-label="Go to page">
        <div className="flex items-center gap-2 border-b border-line px-3">
          <Search size={15} className="text-faint" />
          <input
            ref={input}
            value={q}
            onChange={(e) => { setQ(e.target.value); setIdx(0); }}
            onKeyDown={(e) => {
              if (e.key === "Escape") onClose();
              if (e.key === "ArrowDown") { e.preventDefault(); setIdx((i) => Math.min(i + 1, results.length - 1)); }
              if (e.key === "ArrowUp") { e.preventDefault(); setIdx((i) => Math.max(i - 1, 0)); }
              if (e.key === "Enter" && results[idx]) go(results[idx]!);
            }}
            placeholder="Go to a page…"
            className="h-12 flex-1 bg-transparent text-[14px] outline-none placeholder:text-faint"
            aria-label="Search pages"
          />
          <kbd className="mono rounded border border-line px-1.5 text-[10.5px] text-faint">esc</kbd>
        </div>
        <ul className="max-h-[50vh] overflow-y-auto p-1.5" role="listbox">
          {results.length === 0 && <li className="px-3 py-6 text-center text-muted">No page matches “{q}”.</li>}
          {results.map((i, n) => (
            <li key={i.to} role="option" aria-selected={n === idx}>
              <button
                onMouseEnter={() => setIdx(n)}
                onClick={() => go(i)}
                className={cx("flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left", n === idx ? "bg-subtle text-fg" : "text-muted")}
              >
                <i.icon size={15} className="shrink-0" />
                <span className="text-fg">{i.label}</span>
                {i.hint && <span className="truncate text-xs text-faint">{i.hint}</span>}
                <span className="ml-auto shrink-0 text-xs text-faint">{i.group}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/** Closes a popover on an outside click or Escape. */
function useDismiss(open: boolean, box: React.RefObject<HTMLElement | null>, close: () => void) {
  useEffect(() => {
    if (!open) return;
    const out = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) close(); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("mousedown", out);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("mousedown", out); window.removeEventListener("keydown", esc); };
  }, [open, box, close]);
}

/**
 * Top-bar bell: agents whose latest release is blocked or whose last run had critical failures.
 * The count shows on the bell, so it is visible from every page without scrolling the sidebar.
 */
function AttentionBell() {
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api("/overview"), refetchInterval: 30_000, retry: false });
  const items: any[] = ((q.data as any)?.fleet ?? []).filter((a: any) => a.release_status === "BLOCK" || (a.last_run?.critical_failures ?? 0) > 0);
  const fq = useQuery({ queryKey: ["findings", "bell"], queryFn: () => api("/findings?status=live&limit=20"), refetchInterval: 30_000, retry: false });
  const findings: any[] = (fq.data as any)?.items ?? [];
  // a key takes whatever uses it down with it, on a day nobody remembers
  const kq = useQuery({ queryKey: ["api-keys"], queryFn: () => api("/api-keys"), refetchInterval: 600_000, retry: false });
  const keys: any[] = (Array.isArray(kq.data) ? kq.data : []).filter((k: any) => k.ends_soon);
  const count = items.length + findings.length + keys.length;
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const close = useMemo(() => () => setOpen(false), []);
  useDismiss(open, box, close);
  const label = count ? `${count} item${count > 1 ? "s" : ""} need${count > 1 ? "" : "s"} attention` : "Nothing needs attention";
  return (
    <div ref={box} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu" aria-expanded={open} aria-label={label} title={label}
        className={cx("relative grid h-8 w-8 place-items-center rounded-md text-muted hover:bg-subtle hover:text-fg", open && "bg-subtle text-fg")}
      >
        <Bell size={17} weight={count ? "fill" : "regular"} className={count ? "text-fg" : undefined} />
        {count > 0 && (
          <span className="absolute top-0.5 right-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-fail px-1 text-[10px] leading-none font-semibold text-white tabular-nums ring-2 ring-bg">
            {count > 9 ? "9+" : count}
          </span>
        )}
      </button>
      {open && (
        <div role="menu" className="animate-menu absolute top-full right-0 z-50 mt-2 w-80 overflow-hidden rounded-xl border border-line bg-panel shadow-[0_12px_32px_-8px_oklch(0.15_0.02_240/0.35)]">
          <div className="flex items-center justify-between border-b border-line px-3.5 py-2.5">
            <span className="text-[13px] font-semibold">Needs attention</span>
            {count > 0 && <span className="text-[12px] text-faint tabular-nums">{count}</span>}
          </div>
          {count === 0 ? (
            <div className="flex items-center gap-2 px-3.5 py-5 text-[13px] text-muted"><CheckCircle size={16} className="text-pass" /> No blocked releases, critical failures, production findings or keys that end soon.</div>
          ) : (
            <ul className="max-h-[60vh] overflow-y-auto p-1">
              {findings.map((f) => (
                <li key={f.id}>
                  <Link role="menuitem" to={`/findings/${f.id}`} onClick={close} className="flex items-start gap-2.5 rounded-lg px-2.5 py-2 hover:bg-subtle">
                    <span className={cx("mt-[6px] h-2 w-2 shrink-0 rounded-full", f.severity === "critical" ? "bg-fail" : "bg-warn")} aria-hidden />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-medium text-fg">{f.title}</span>
                      <span className="block text-[12px] text-muted">In production · {f.agent?.name ?? "agent"} · {f.occurrences} {f.occurrences === 1 ? "trace" : "traces"}{f.status === "acknowledged" ? " · acknowledged" : ""}</span>
                    </span>
                  </Link>
                </li>
              ))}
              {keys.map((k) => {
                const ended = new Date(k.expires_at) <= new Date();
                return (
                  <li key={k.id}>
                    <Link role="menuitem" to="/settings?tab=keys" onClick={close} className="flex items-start gap-2.5 rounded-lg px-2.5 py-2 hover:bg-subtle">
                      <span className={cx("mt-[6px] h-2 w-2 shrink-0 rounded-full", ended ? "bg-fail" : "bg-warn")} aria-hidden />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[13px] font-medium text-fg">{k.name}</span>
                        <span className="block text-[12px] text-muted">API key of {k.user} · {ended ? "ended" : "ends"} {new Date(k.expires_at).toLocaleDateString(LOCALE, { month: "short", day: "numeric" })}</span>
                      </span>
                    </Link>
                  </li>
                );
              })}
              {items.map((a) => {
                const blocked = a.release_status === "BLOCK";
                const crit = a.last_run?.critical_failures ?? 0;
                return (
                  <li key={a.id}>
                    <Link role="menuitem" to={`/agents/${a.id}`} onClick={close} className="flex items-start gap-2.5 rounded-lg px-2.5 py-2 hover:bg-subtle">
                      <span className={cx("mt-[6px] h-2 w-2 shrink-0 rounded-full", blocked ? "bg-fail" : "bg-warn")} aria-hidden />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-baseline gap-2">
                          <span className="truncate text-[13px] font-medium text-fg">{a.name}</span>
                          <span className="mono ml-auto shrink-0 text-[11px] text-faint">{a.latest_version}</span>
                        </span>
                        <span className="block text-[12px] text-muted">
                          {[blocked && "Latest release blocked", crit > 0 && `${crit} critical failure${crit > 1 ? "s" : ""} in the last run${a.last_run?.agent_version && a.last_run.agent_version !== a.latest_version ? ` (${a.last_run.agent_version})` : ""}`].filter(Boolean).join(" · ")}
                        </span>
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
          <Link to="/" onClick={close} className="block border-t border-line px-3.5 py-2 text-[12.5px] font-medium text-info hover:bg-subtle">Open overview</Link>
        </div>
      )}
    </div>
  );
}

const initialsOf = (name: string) => name.split(/[\s._@-]+/).filter(Boolean).map((p) => p[0]).join("").slice(0, 2).toUpperCase();

/** Sidebar footer: who is signed in, with a menu into profile and connection settings. */
function ProfileMenu({ online, authError, dark, setDark }: { online: boolean; authError: boolean; dark: boolean; setDark: (v: boolean) => void }) {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), retry: false });
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const nav = useNavigate();
  const closeMenu = useMemo(() => () => setOpen(false), []);
  useDismiss(open, box, closeMenu);
  const email: string | undefined = me.data?.email;
  const name: string = me.data?.name || (email ? email.split("@")[0]! : authError ? "Not signed in" : "…");
  const qc = useQueryClient();
  const go = (to: string) => { setOpen(false); nav(to); };
  // Ends the session on the server, which also clears the cookie.
  const signOut = async () => {
    setOpen(false);
    await post("/auth/sign-out").catch(() => undefined);
    qc.clear();
    nav("/login", { replace: true });
  };
  const host = config.url.replace(/^https?:\/\//, "");
  const item = "flex w-full items-center gap-2.5 rounded-md px-2.5 py-1.5 text-left text-[13px] text-fg hover:bg-subtle";
  return (
    <div ref={box} className="relative ml-1">
      {open && (
        <div role="menu" className="animate-menu absolute top-full right-0 z-50 mt-2 w-64 overflow-hidden rounded-xl border border-line bg-panel p-1 shadow-[0_12px_32px_-8px_oklch(0.15_0.02_240/0.35)]">
          <div className="px-2.5 pt-2 pb-2.5">
            <div className="truncate text-[13px] font-medium">{name}</div>
            {email && <div className="truncate text-[12px] text-muted">{email}</div>}
            {me.data?.role && <div className="mt-1.5 inline-flex rounded-md bg-subtle px-1.5 py-0.5 text-[11px] font-medium text-muted">{me.data.role}</div>}
            <div className={cx("mt-2 flex items-center gap-1.5 text-[11.5px]", online ? "text-muted" : "text-fail")} title={config.url}>
              <span className={cx("h-1.5 w-1.5 shrink-0 rounded-full", online ? "bg-pass" : "bg-fail")} />
              <span className="min-w-0 truncate">{online ? <>Connected · <span className="mono">{host}</span></> : "API unreachable"}</span>
            </div>
          </div>
          <div className="my-1 h-px bg-line" />
          <button role="menuitem" className={item} onClick={() => go("/settings")}><UserCircle size={16} className="text-muted" />Profile</button>
          <button role="menuitem" className={item} onClick={() => go("/settings?tab=connection")}><PlugsConnected size={16} className="text-muted" />API connection</button>
          <button role="menuitem" className={item} onClick={() => go("/settings?tab=keys")}><Key size={16} className="text-muted" />API keys</button>
          <div className="my-1 h-px bg-line" />
          <button role="menuitem" className={item} onClick={() => setDark(!dark)}>{dark ? <Sun size={16} className="text-muted" /> : <Moon size={16} className="text-muted" />}{dark ? "Light mode" : "Dark mode"}</button>
          <div className="my-1 h-px bg-line" />
          <button role="menuitem" className={item} onClick={signOut}><SignOut size={16} className="text-muted" />Sign out</button>
        </div>
      )}
      <button
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Account menu for ${name}`}
        title={`${name}${me.data?.role ? ` · ${me.data.role}` : ""}`}
        className={cx("relative grid h-8 w-8 place-items-center rounded-full ring-2 ring-transparent transition-shadow hover:ring-line-strong", open && "ring-line-strong")}
      >
        <span className="grid h-8 w-8 place-items-center rounded-full bg-brand text-[12px] font-semibold text-brand-fg">{email ? initialsOf(name) : "?"}</span>
        <span className={cx("absolute -right-0.5 -bottom-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-bg", online && !authError ? "bg-pass" : "bg-fail")} aria-hidden />
      </button>
    </div>
  );
}

export function Layout() {
  const { dark, setTheme } = useTheme();
  const [palette, setPalette] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("agentrel.sidebar") === "collapsed");
  const [mobileOpen, setMobileOpen] = useState(false);
  const loc = useLocation();
  const page = current(loc.pathname);
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => fetch(`${config.url}/health`).then((r) => r.ok),
    refetchInterval: 15000,
    retry: false,
  });
  const me = useQuery({ queryKey: ["agents-lite"], queryFn: () => api("/agents"), retry: false });

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);
  useEffect(() => setMobileOpen(false), [loc.pathname]);
  useLayoutEffect(() => pageTitle(page?.label ?? ""), [loc.pathname]); // until the page gives its own
  useEffect(() => localStorage.setItem("agentrel.sidebar", collapsed ? "collapsed" : "open"), [collapsed]);

  const toggleSidebar = () => (window.matchMedia("(min-width: 768px)").matches ? setCollapsed((c) => !c) : setMobileOpen((o) => !o));
  const online = health.data === true;
  // The session cookie is HttpOnly, so only the server can say whether there is one.
  const session = useQuery({ queryKey: ["me"], queryFn: () => api("/me"), retry: false });
  const signedOut = session.error instanceof ApiError && session.error.status === 401;
  // While the content scrolls, rows slide under a still pointer and their hover colours flash one
  // after another. Suspend pointer hit-testing until scrolling settles (see main[data-scrolling]).
  const mainRef = useRef<HTMLElement>(null);
  const scrollTimer = useRef<number | undefined>(undefined);
  const onMainScroll = () => {
    const el = mainRef.current;
    if (!el) return;
    if (!el.dataset.scrolling) el.dataset.scrolling = "1";
    window.clearTimeout(scrollTimer.current);
    scrollTimer.current = window.setTimeout(() => { delete el.dataset.scrolling; }, 150);
  };
  // <main> is the scroll container, so the router does not reset it: a new page would open at the
  // previous page's offset. Start new pages at the top; back/forward keeps where the browser was.
  const navType = useNavigationType();
  useEffect(() => {
    if (navType !== "POP") mainRef.current?.scrollTo({ top: 0 });
  }, [loc.pathname, navType]);

  if (signedOut) return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname + loc.search)}`} replace />;
  // Until the server has answered, draw nothing rather than a console that may be about to leave.
  if (session.isPending) return <div className="h-full bg-canvas" aria-busy="true" />;

  return (
    <div className="flex h-full bg-canvas">
      {mobileOpen && <div className="animate-fade fixed inset-0 z-30 bg-black/50 md:hidden" onClick={() => setMobileOpen(false)} />}
      <aside
        className={cx(
          "z-40 flex w-60 shrink-0 flex-col bg-canvas transition-[margin,transform] duration-200",
          "fixed inset-y-0 left-0 md:static",
          mobileOpen ? "translate-x-0 border-r border-line shadow-xl" : "-translate-x-full md:translate-x-0",
          collapsed && "md:-ml-60",
        )}
      >
        <div className="flex items-center gap-2.5 px-4 pt-4 pb-3">
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-[#002233] text-highlight ring-1 ring-white/10">
            <Activity size={17} weight="bold" />
          </span>
          <div className="leading-tight">
            <div className="text-[14px] font-semibold tracking-tight">AgentReliability</div>
            <div className="text-[12px] text-muted">Release control</div>
          </div>
        </div>
        <div className="px-3 pb-2">
          <button onClick={() => setPalette(true)} className="flex h-8 w-full items-center gap-2 rounded-lg border border-line bg-panel px-2.5 text-[13px] text-faint shadow-[var(--shadow-card)] hover:border-line-strong hover:text-muted">
            <Search size={14} />
            Search…
            <kbd className="mono ml-auto hidden rounded border border-line px-1 text-[10.5px] md:inline">⌘K</kbd>
          </button>
        </div>
        <nav className="flex-1 overflow-y-auto overscroll-none px-3 py-2" aria-label="Main">
          {NAV.map((g) => (
            <div key={g.group} className="mb-4">
              <div className="mb-1 px-2 text-[12px] font-medium text-faint">{g.group}</div>
              {g.items.map((i) => (
                <NavLink
                  key={i.to}
                  to={i.to}
                  end={i.to === "/"}
                  className={({ isActive }) =>
                    cx(
                      "flex h-8 items-center gap-2.5 rounded-lg px-2 text-[13.5px] transition-colors",
                      isActive ? "bg-brand font-medium text-brand-fg shadow-[var(--shadow-card)]" : "text-muted hover:bg-panel/70 hover:text-fg",
                    )
                  }
                >
                  {({ isActive }) => (
                    <>
                      <i.icon size={16} weight={isActive ? "fill" : "regular"} className="shrink-0" />
                      {i.label}
                    </>
                  )}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col p-0 md:py-2 md:pr-2">
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden border-line bg-bg md:rounded-xl md:border md:shadow-[var(--shadow-card)]">
          <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line px-3 md:px-4">
            <button onClick={toggleSidebar} className="grid h-7 w-7 place-items-center rounded-md text-muted hover:bg-subtle hover:text-fg" aria-label="Toggle sidebar">
              <PanelLeft size={16} />
            </button>
            <span className="h-4 w-px bg-line" />
            <nav className="flex min-w-0 items-center gap-1 text-[13.5px]" aria-label="Breadcrumb">
              <span className="hidden text-faint sm:inline">{page.group}</span>
              <ChevronRight size={13} className="hidden shrink-0 text-faint sm:inline" />
              <Link to={page.to} className="truncate font-medium hover:underline">{page.label}</Link>
            </nav>
            <div className="ml-auto flex items-center gap-1">
              <span className={cx("mr-2 hidden items-center gap-1.5 text-[12.5px] sm:flex", online ? "text-muted" : "text-fail")}>
                <span className={cx("h-1.5 w-1.5 rounded-full", online ? "bg-pass" : "bg-fail")} />
                {online ? "Live" : "Offline"}
              </span>
              <button onClick={() => setPalette(true)} className="grid h-7 w-7 place-items-center rounded-md text-muted hover:bg-subtle hover:text-fg md:hidden" aria-label="Search pages">
                <Search size={15} />
              </button>
              <AttentionBell />
              <ProfileMenu online={online} authError={!!me.error} dark={dark} setDark={(d) => setTheme(d ? "dark" : "light")} />
            </div>
          </header>
          <main ref={mainRef} onScroll={onMainScroll} className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-none">
            <div className="mx-auto max-w-[1440px] px-4 py-6 md:px-7">
              <Outlet />
            </div>
          </main>
        </div>
      </div>
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </div>
  );
}
