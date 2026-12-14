import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { FeedbackHost, toast } from "./components/ui";
import { Layout } from "./components/Layout";
import "./index.css";
import { applyTheme } from "./lib/theme";
import { NotFoundPage, RouteError } from "./pages/notfound";

applyTheme();

// Mutations opt into feedback with `meta`: `success` (text or (data, vars) => text) raises a toast
// on success; `errorToast: true` raises one on failure for actions that have no inline error.
declare module "@tanstack/react-query" {
  interface Register {
    mutationMeta: { success?: string | ((data: any, vars: any) => string); errorToast?: boolean };
  }
}

const qc = new QueryClient({
  mutationCache: new MutationCache({
    onSuccess: (data, vars, _ctx, m) => {
      const s = m.options.meta?.success;
      if (s) toast.success(typeof s === "function" ? s(data, vars) : s);
    },
    onError: (err, _vars, _ctx, m) => {
      if (m.options.meta?.errorToast) toast.error("Action failed", err instanceof Error ? err.message : String(err));
    },
  }),
  defaultOptions: { queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false } } });

// Each page module loads on first visit, so the first screen does not wait for every page's code.
// The router keeps the current page on screen until the next one has loaded.
const page = <M extends Record<string, unknown>>(load: () => Promise<M>, name: keyof M & string) => async () => ({ Component: (await load())[name] as React.ComponentType });

const router = createBrowserRouter([
  { path: "/login", lazy: page(() => import("./pages/login"), "LoginPage"), errorElement: <RouteError /> },
  { path: "/accept", lazy: page(() => import("./pages/login"), "AcceptPage"), errorElement: <RouteError /> },
  {
    element: <Layout />,
    children: [{ errorElement: <RouteError />, children: [
      { path: "/", lazy: page(() => import("./pages/overview"), "OverviewPage") },
      { path: "/agents", lazy: page(() => import("./pages/agents"), "AgentsPage") },
      { path: "/agents/:id", lazy: page(() => import("./pages/agents"), "AgentDetail") },
      { path: "/datasets", lazy: page(() => import("./pages/datasets"), "DatasetsPage") },
      { path: "/datasets/:id", lazy: page(() => import("./pages/datasets"), "DatasetDetail") },
      { path: "/suites", lazy: page(() => import("./pages/suites"), "SuitesPage") },
      { path: "/scenarios/:id", lazy: page(() => import("./pages/suites"), "ScenarioDetail") },
      { path: "/runs", lazy: page(() => import("./pages/runs"), "RunsPage") },
      { path: "/runs/:id", lazy: page(() => import("./pages/runs"), "RunDetail") },
      { path: "/evaluators", lazy: page(() => import("./pages/admin"), "EvaluatorsPage") },
      { path: "/experiments", lazy: page(() => import("./pages/experiments"), "ExperimentsPage") },
      { path: "/experiments/:id", lazy: page(() => import("./pages/experiments"), "ExperimentDetail") },
      { path: "/review", lazy: page(() => import("./pages/review"), "ReviewQueuePage") },
      { path: "/review/:id", lazy: page(() => import("./pages/review"), "ReviewTask") },
      { path: "/judges", lazy: page(() => import("./pages/judges"), "JudgesPage") },
      { path: "/judges/:id", lazy: page(() => import("./pages/judges"), "JudgeDetail") },
      { path: "/calibration", lazy: page(() => import("./pages/judges"), "CalibrationPage") },
      { path: "/calibration/:id", lazy: page(() => import("./pages/judges"), "CalibrationSetDetail") },
      { path: "/calibration-runs/:id", lazy: page(() => import("./pages/judges"), "CalibrationRunDetail") },
      { path: "/model-providers", lazy: page(() => import("./pages/judges"), "ProvidersPage") },
      { path: "/policies", lazy: page(() => import("./pages/policies"), "PoliciesPage") },
      { path: "/chaos", lazy: page(() => import("./pages/chaos"), "ChaosLabPage") },
      { path: "/mutations", lazy: page(() => import("./pages/chaos"), "MutationLabPage") },
      { path: "/mutations/:id", lazy: page(() => import("./pages/chaos"), "MutationRunDetail") },
      { path: "/policies/:id", lazy: page(() => import("./pages/policies"), "PolicyDetail") },
      { path: "/security", lazy: page(() => import("./pages/security"), "SecurityPage") },
      { path: "/guardrails", lazy: page(() => import("./pages/security"), "GuardrailsPage") },
      { path: "/approvals", lazy: page(() => import("./pages/security"), "ApprovalsPage") },
      { path: "/gateways", lazy: page(() => import("./pages/gateways"), "GatewaysPage") },
      { path: "/gateways/:id", lazy: page(() => import("./pages/gateways"), "GatewayDetail") },
      { path: "/traces", lazy: page(() => import("./pages/traces"), "TracesPage") },
      { path: "/traces/:traceId", lazy: page(() => import("./pages/traces"), "TraceExplorer") },
      { path: "/metrics", lazy: page(() => import("./pages/metrics"), "MetricsPage") },
      { path: "/monitors", lazy: page(() => import("./pages/monitoring"), "MonitorsPage") },
      { path: "/monitors/new", lazy: page(() => import("./pages/monitoring"), "MonitorEditor") },
      { path: "/monitors/:id", lazy: page(() => import("./pages/monitoring"), "MonitorDetail") },
      { path: "/monitors/:id/edit", lazy: page(() => import("./pages/monitoring"), "MonitorEditor") },
      { path: "/findings", lazy: page(() => import("./pages/monitoring"), "FindingsPage") },
      { path: "/findings/:id", lazy: page(() => import("./pages/monitoring"), "FindingDetail") },
      { path: "/incidents", lazy: page(() => import("./pages/incidents"), "IncidentsPage") },
      { path: "/incidents/:id", lazy: page(() => import("./pages/incidents"), "IncidentDetail") },
      { path: "/alerts", lazy: page(() => import("./pages/alerts"), "AlertsPage") },
      { path: "/sessions", lazy: page(() => import("./pages/sessions"), "SessionsPage") },
      { path: "/sessions/:sessionId", lazy: page(() => import("./pages/sessions"), "SessionView") },
      { path: "/releases", lazy: page(() => import("./pages/releases"), "ReleasesPage") },
      { path: "/releases/:id", lazy: page(() => import("./pages/releases"), "ReleaseDetail") },
      { path: "/environments", lazy: page(() => import("./pages/deployments"), "EnvironmentsPage") },
      { path: "/environments/:slug", lazy: page(() => import("./pages/deployments"), "EnvironmentDetail") },
      { path: "/deployments/:id", lazy: page(() => import("./pages/deployments"), "DeploymentDetail") },
      { path: "/audit", lazy: page(() => import("./pages/admin"), "AuditPage") },
      { path: "/settings", lazy: page(() => import("./pages/admin"), "SettingsPage") },
      { path: "*", element: <NotFoundPage /> },
    ] }],
  },
]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <RouterProvider router={router} />
      <FeedbackHost />
    </QueryClientProvider>
  </StrictMode>,
);
