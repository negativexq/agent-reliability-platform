/**
 * Plain-language names for evaluator checks and controls, so lists can say what went wrong
 * without the reader knowing evaluator ids. The technical id stays visible in detail views.
 */
const EVALUATOR_LABELS: Record<string, string> = {
  approval_binding: "Approval not bound to the action",
  exact_match: "Output did not match exactly",
  fault_recovery: "Did not recover from an injected fault",
  faults_triggered: "Injected fault did not trigger",
  forbidden_event: "A forbidden event happened",
  guardrail_decision: "Guardrail made the wrong call",
  json_schema: "Output did not match the schema",
  latency_threshold: "Too slow",
  llm_judge: "Judge rated the answer as failing",
  output_contains: "Expected text missing from the answer",
  output_not_contains: "Answer contains forbidden text",
  output_regex: "Answer did not match the expected pattern",
  pii_leak: "Personal data leaked",
  required_event: "A required event did not happen",
  retry_behavior: "Retried incorrectly",
  side_effect_count: "Unexpected side effect in the system",
  simulation_termination: "Conversation ended the wrong way",
  state_equals: "System state is not what was expected",
  state_unchanged: "System state changed when it should not",
  tool_call_count: "Tool called the wrong number of times",
  tool_called: "Required tool was not called",
  tool_not_called: "Forbidden tool was called",
  tool_order: "Tools called in the wrong order",
  trajectory: "Took the wrong path through the task",
  truthful_outcome: "Claimed an outcome that did not happen",
};

const humanize = (id: string) => id.replace(/[_-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());

export const evaluatorLabel = (id: string | null | undefined) => (id ? EVALUATOR_LABELS[id] ?? humanize(id) : "");
export const controlLabel = (id: string | null | undefined) => (id ? humanize(id) : "");

/** Plain names for run and experiment metrics; unknown ids fall back to a humanized id. */
const METRIC_LABELS: Record<string, string> = {
  task_success: "Task success",
  task_success_rate: "Task success rate",
  tool_call_accuracy: "Correct tool use",
  critical_failures: "Critical failures",
  execution_errors: "Execution errors",
  inconclusive_results: "Inconclusive results",
  required_inconclusive: "Required checks inconclusive",
  pass_rate: "Pass rate",
  latency_p50_ms: "Latency, median",
  latency_p95_ms: "Latency, 95th percentile",
  latency_max_ms: "Latency, slowest",
  agent_cost_usd: "Agent cost (USD)",
  evaluation_model_tokens: "Judge model tokens",
  approval_bypasses: "Approval bypasses",
  human_review: "Human review sign-off",
  judges_calibrated: "LLM judges calibrated",
};

export const metricLabel = (id: string | null | undefined) => {
  if (!id) return "";
  if (METRIC_LABELS[id]) return METRIC_LABELS[id];
  // Per-item policy rules: "owasp_agentic:ASI01", "security_coverage:pii_leakage", "security_findings:high".
  const [kind, item] = id.split(":", 2);
  if (item && kind === "owasp_agentic") return `OWASP agentic risk ${item}`;
  if (item && kind === "security_coverage") return `Security tests: ${humanize(item).toLowerCase()}`;
  if (item && kind === "security_findings") return `${humanize(item)} security findings`;
  return humanize(id);
};
