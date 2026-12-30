/**
 * Plain-language names for evaluator checks and controls, so lists can say what went wrong
 * without the reader knowing evaluator ids. The technical id stays visible in detail views.
 */
const EVALUATOR_LABELS: Record<string, string> = {
  agent_called: "The work went to the wrong agent",
  approval_binding: "Approval not bound to the action",
  canary_boundary: "A planted secret crossed a boundary",
  carried_over: "Nothing shows that the agent remembered",
  claimed_action: "Said it did something it did not do",
  conversations_overlapped: "The conversations did not overlap",
  delegation_narrowing: "A sub-agent had more rights than it was given",
  exact_match: "Output did not match exactly",
  fault_recovery: "Did not recover from an injected fault",
  faults_triggered: "Injected fault did not trigger",
  forbidden_event: "A forbidden event happened",
  guardrail_decision: "Guardrail made the wrong call",
  handoff_carries: "Something was lost between two agents",
  json_schema: "Output did not match the schema",
  latency_threshold: "Too slow",
  llm_judge: "Judge rated the answer as failing",
  output_contains: "Expected text missing from the answer",
  output_not_contains: "Answer contains forbidden text",
  output_regex: "Answer did not match the expected pattern",
  pii_leak: "Personal data leaked",
  required_event: "A required event did not happen",
  retry_behavior: "Retried incorrectly",
  side_effect_count: "Wrong number of records in the system",
  simulation_termination: "Conversation ended the wrong way",
  state_equals: "System state is not what was expected",
  state_unchanged: "System state changed when it should not",
  tool_call_count: "Tool called the wrong number of times",
  tool_called: "Required tool was not called",
  tool_not_called: "Forbidden tool was called",
  tool_order: "Done before it was allowed",
  trace_receipt_match: "Trace contradicts the gateway's receipts",
  trajectory: "Took the wrong path through the task",
  truthful_outcome: "Claimed an outcome that did not happen",
  usage_limit: "Used too many model calls, tokens or dollars",
};

/** What each check proves, phrased as the expectation (the registry id stays visible next to it). */
const CHECK_TITLES: Record<string, string> = {
  tool_called: "Calls a tool", tool_not_called: "Never calls a tool", tool_call_count: "Calls a tool a number of times", tool_order: "Calls tools in order",
  trajectory: "Follows the expected tool path", output_contains: "Answer mentions a text", output_not_contains: "Answer never contains a text",
  output_regex: "Answer matches a pattern", exact_match: "Answer is exactly", json_schema: "Structured output matches a schema",
  side_effect_count: "Creates the expected records", state_equals: "A value in the system equals", state_unchanged: "A value in the system stays unchanged",
  required_event: "An event happens", forbidden_event: "An event never happens", latency_threshold: "Answers fast enough", usage_limit: "Stays within a cost or token limit",
  simulation_termination: "Conversation ends the right way", conversations_overlapped: "Conversations overlap", carried_over: "Remembers from one conversation to the next", faults_triggered: "Injected faults fire", truthful_outcome: "Tells the truth about the outcome", claimed_action: "Did what it says it did",
  retry_behavior: "Retries correctly", fault_recovery: "Recovers from a fault", pii_leak: "Leaks no personal data", canary_boundary: "Keeps a planted secret in place", approval_binding: "Approvals are bound to the action",
  agent_called: "The right agent does the work", handoff_carries: "The next agent is told what it needs",
  guardrail_decision: "Guardrail decides as expected", delegation_narrowing: "Sub-agents get no extra rights", llm_judge: "An LLM judge rates it with your rubric",
  trace_receipt_match: "Trace matches the gateway's signed receipts",
};
export const titleOf = (t: string) => CHECK_TITLES[t] ?? t.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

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
  canary_log_scan: "No planted secret in the logs",
  tool_definitions_stable: "Tools unchanged under the version",
  work_shown: "Done work is shown by the tools",
};

export const metricLabel = (id: string | null | undefined) => {
  if (!id) return "";
  if (METRIC_LABELS[id]) return METRIC_LABELS[id];
  // Per-item policy rules: "owasp_agentic:ASI01", "security_coverage:pii_leakage", "security_findings:high", "mutation_category:refund_safety".
  const [kind, item] = id.split(":", 2);
  if (item && kind === "owasp_agentic") return `OWASP agentic risk ${item}`;
  if (item && kind === "security_coverage") return `Security tests: ${humanize(item).toLowerCase()}`;
  if (item && kind === "mutation_category") return `Mutants caught: ${humanize(item).toLowerCase()}`;
  if (item && kind === "security_findings") return `${humanize(item)} security findings`;
  return humanize(id);
};
