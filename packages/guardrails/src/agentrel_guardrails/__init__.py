"""agentrel-guardrails: deterministic runtime guardrails for agents.

from agentrel_guardrails import GuardrailEngine, ExecutionContext, SessionState, load_policy

engine = GuardrailEngine(load_policy(open("guardrails.yaml").read()), token_key=key)
decision = engine.check_tool("execute_refund", args, ctx, state)
if decision.outcome == "ALLOW": ...
"""

from agentrel_guardrails.approvals import (
    APPROVAL_STATES,
    ApprovalError,
    binding_digest,
    check_consumable,
    check_transition,
    effective_status,
)
from agentrel_guardrails.engine import Decision, ExecutionContext, GuardrailEngine, SessionState
from agentrel_guardrails.policy import OUTCOMES, GuardrailPolicy, load_policy, policy_digest

__all__ = [
    "APPROVAL_STATES",
    "OUTCOMES",
    "ApprovalError",
    "Decision",
    "ExecutionContext",
    "GuardrailEngine",
    "GuardrailPolicy",
    "SessionState",
    "binding_digest",
    "check_consumable",
    "check_transition",
    "effective_status",
    "load_policy",
    "policy_digest",
]
