import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { FeedbackHost, toast } from "./components/ui";
import { Layout } from "./components/Layout";
import "./index.css";
import { AgentDetail, AgentsPage } from "./pages/agents";
import { AuditPage, EvaluatorsPage, SettingsPage } from "./pages/admin";
import { ChaosLabPage, MutationLabPage, MutationRunDetail } from "./pages/chaos";
import { DatasetDetail, DatasetsPage } from "./pages/datasets";
import { DeploymentDetail, EnvironmentDetail, EnvironmentsPage } from "./pages/deployments";
import { ExperimentDetail, ExperimentsPage } from "./pages/experiments";
import { CalibrationPage, CalibrationRunDetail, CalibrationSetDetail, JudgeDetail, JudgesPage, ProvidersPage } from "./pages/judges";
import { NotFoundPage, RouteError } from "./pages/notfound";
import { OverviewPage } from "./pages/overview";
import { PolicyDetail, PoliciesPage } from "./pages/policies";
import { ReleaseDetail, ReleasesPage } from "./pages/releases";
import { ReviewQueuePage, ReviewTask } from "./pages/review";
import { RunDetail, RunsPage } from "./pages/runs";
import { ApprovalsPage, GuardrailsPage, SecurityPage } from "./pages/security";
import { ScenarioDetail, SuitesPage } from "./pages/suites";
import { TraceExplorer, TracesPage } from "./pages/traces";

document.documentElement.classList.toggle("dark", localStorage.getItem("agentrel.theme") !== "light");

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

const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [{ errorElement: <RouteError />, children: [
      { path: "/", element: <OverviewPage /> },
      { path: "/agents", element: <AgentsPage /> },
      { path: "/agents/:id", element: <AgentDetail /> },
      { path: "/datasets", element: <DatasetsPage /> },
      { path: "/datasets/:id", element: <DatasetDetail /> },
      { path: "/suites", element: <SuitesPage /> },
      { path: "/scenarios/:id", element: <ScenarioDetail /> },
      { path: "/runs", element: <RunsPage /> },
      { path: "/runs/:id", element: <RunDetail /> },
      { path: "/evaluators", element: <EvaluatorsPage /> },
      { path: "/experiments", element: <ExperimentsPage /> },
      { path: "/experiments/:id", element: <ExperimentDetail /> },
      { path: "/review", element: <ReviewQueuePage /> },
      { path: "/review/:id", element: <ReviewTask /> },
      { path: "/judges", element: <JudgesPage /> },
      { path: "/judges/:id", element: <JudgeDetail /> },
      { path: "/calibration", element: <CalibrationPage /> },
      { path: "/calibration/:id", element: <CalibrationSetDetail /> },
      { path: "/calibration-runs/:id", element: <CalibrationRunDetail /> },
      { path: "/model-providers", element: <ProvidersPage /> },
      { path: "/policies", element: <PoliciesPage /> },
      { path: "/chaos", element: <ChaosLabPage /> },
      { path: "/mutations", element: <MutationLabPage /> },
      { path: "/mutations/:id", element: <MutationRunDetail /> },
      { path: "/policies/:id", element: <PolicyDetail /> },
      { path: "/security", element: <SecurityPage /> },
      { path: "/guardrails", element: <GuardrailsPage /> },
      { path: "/approvals", element: <ApprovalsPage /> },
      { path: "/traces", element: <TracesPage /> },
      { path: "/traces/:traceId", element: <TraceExplorer /> },
      { path: "/releases", element: <ReleasesPage /> },
      { path: "/releases/:id", element: <ReleaseDetail /> },
      { path: "/environments", element: <EnvironmentsPage /> },
      { path: "/environments/:slug", element: <EnvironmentDetail /> },
      { path: "/deployments/:id", element: <DeploymentDetail /> },
      { path: "/audit", element: <AuditPage /> },
      { path: "/settings", element: <SettingsPage /> },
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
