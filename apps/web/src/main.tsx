import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { Layout } from "./components/Layout";
import "./index.css";
import { AgentDetail, AgentsPage } from "./pages/agents";
import { AuditPage, EvaluatorsPage, SettingsPage } from "./pages/admin";
import { ChaosLabPage, MutationLabPage, MutationRunDetail } from "./pages/chaos";
import { DatasetDetail, DatasetsPage } from "./pages/datasets";
import { DeploymentDetail, EnvironmentDetail, EnvironmentsPage } from "./pages/deployments";
import { ExperimentDetail, ExperimentsPage } from "./pages/experiments";
import { CalibrationPage, CalibrationRunDetail, CalibrationSetDetail, JudgeDetail, JudgesPage, ProvidersPage } from "./pages/judges";
import { OverviewPage } from "./pages/overview";
import { PolicyDetail, PoliciesPage } from "./pages/policies";
import { ReleaseDetail, ReleasesPage } from "./pages/releases";
import { ReviewQueuePage, ReviewTask } from "./pages/review";
import { RunDetail, RunsPage } from "./pages/runs";
import { ApprovalsPage, GuardrailsPage, SecurityPage } from "./pages/security";
import { ScenarioDetail, SuitesPage } from "./pages/suites";
import { TraceExplorer, TracesPage } from "./pages/traces";

document.documentElement.classList.toggle("dark", localStorage.getItem("agentrel.theme") !== "light");

const qc = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false } } });

const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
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
    ],
  },
]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
