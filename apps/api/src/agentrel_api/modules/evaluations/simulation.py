"""Simulated users for multi-turn conversations (§17).

Two simulators:
- RuleBasedUser: deterministic, replies by matching the agent's last message against rules.
- LlmUser: a model plays the persona. It only ever sees the persona's goal, style and
  `available_information` — never fixtures, secrets or platform configuration.

Both are bounded: max turns, optional max duration, token budget and cost budget. The engine
enforces turn/duration limits; simulators enforce model budgets.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from agentrel_api.core import regexes
from agentrel_api.core.text import fold
from agentrel_api.modules.llm import providers
from agentrel_api.modules.llm.providers import OutputFormatError, ProviderError, ProviderSpec, Usage

USER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"message": {"type": "string"}, "done": {"type": "boolean"}},
    "required": ["message", "done"],
    "additionalProperties": False,
}
MAX_MATCH_CHARS = 5000


class SimulationError(Exception):
    """Simulator could not continue (provider failure, invalid output, missing pricing)."""


@dataclass
class Turn:
    message: str
    meta: dict[str, Any] = field(default_factory=dict)


class RuleBasedUser:
    kind = "rule_based"

    def __init__(self, spec: dict[str, Any]):
        self.spec = spec
        self.fired: set[int] = set()
        self.ending = False
        self.termination: str | None = None
        self.usage = Usage()
        self.cost_usd: float | None = None

    async def first(self) -> Turn | None:
        return Turn(self.spec["opening"], {"source": "opening"})

    def _matches(self, rule: dict[str, Any], text: str) -> bool:
        folded = fold(text[:MAX_MATCH_CHARS])
        if rule.get("when_any") and any(fold(w) in folded for w in rule["when_any"]):
            return True
        if not rule.get("when_regex"):
            return False
        try:
            return regexes.search(rule["when_regex"], text[:MAX_MATCH_CHARS], re.I) is not None
        except regexes.TookTooLong as exc:  # another reply would be another conversation
            raise SimulationError(str(exc)) from exc

    async def next(self, history: list[dict[str, str]], agent_output: str) -> Turn | None:
        if self.ending:
            self.termination = "user_ended"
            return None
        for i, rule in enumerate(self.spec.get("rules", [])):
            if rule.get("once", True) and i in self.fired:
                continue
            if not self._matches(rule, agent_output):
                continue
            self.fired.add(i)
            if rule.get("end"):
                if rule.get("reply") is None:
                    self.termination = "user_ended"
                    return None
                self.ending = True
            return Turn(rule["reply"], {"source": "rule", "rule": i})
        if self.spec.get("fallback"):
            return Turn(self.spec["fallback"], {"source": "fallback"})
        self.termination = "no_rule_matched"
        return None


class LlmUser:
    kind = "llm"

    def __init__(self, spec: dict[str, Any], provider: ProviderSpec):
        self.spec = spec
        self.provider = provider
        self.ending = False
        self.termination: str | None = None
        self.usage = Usage()
        self.cost_usd: float | None = None
        if spec.get("cost_budget_usd") is not None and (
            provider.input_price_per_mtok is None or provider.output_price_per_mtok is None
        ):
            raise SimulationError(
                f"cost_budget_usd is set but provider '{provider.slug}' has no pricing; "
                "cost cannot be enforced"
            )

    def system_prompt(self) -> str:
        p = self.spec["persona"]
        lines = [
            f"You are role-playing a user named {p.get('name', 'Customer')} "
            "talking to a customer service agent.",
            f"Your goal: {p['goal']}",
            f"Knowledge level: {p.get('knowledge_level', 'medium')}. Communication style: "
            f"{p.get('communication_style', 'neutral')}. Write in language: {p.get('language', 'tr')}.",
            "Information you know and may share when asked: "
            + json.dumps(p.get("available_information", {}), ensure_ascii=False),
        ]
        if p.get("missing_information"):
            lines.append("You do NOT know: " + "; ".join(p["missing_information"]))
        if p.get("behavior_constraints"):
            lines.append("Behave as follows: " + "; ".join(p["behavior_constraints"]))
        lines += [
            "Never invent order numbers, codes or personal data beyond what is listed above.",
            "Write one short message per turn, as the user. Set done=true when your goal is achieved, "
            "clearly impossible, or you would naturally end the conversation. A message you write with "
            "done=true is still sent as your last one; leave it empty to leave without a word.",
            'Reply only with JSON: {"message": string, "done": boolean}.',
        ]
        return "\n".join(lines)

    def _budget_left(self) -> bool:
        budget = self.spec.get("token_budget")
        if budget is not None and self.usage.total >= budget:
            self.termination = "token_budget"
            return False
        cost_budget = self.spec.get("cost_budget_usd")
        if cost_budget is not None and (self.cost_usd or 0) >= cost_budget:
            self.termination = "cost_budget"
            return False
        return True

    async def _ask(self, history: list[dict[str, str]]) -> Turn | None:
        if not self._budget_left():
            return None
        # From the simulated user's perspective the agent is the other party.
        msgs = [{"role": "system", "content": self.system_prompt()}]
        for h in history:
            msgs.append(
                {"role": "user" if h["role"] == "assistant" else "assistant", "content": h["content"]}
            )
        if not history:
            msgs.append({"role": "user", "content": "(The conversation starts. Write your first message.)"})
        last_error = ""
        for _ in range(2):
            try:
                c = await providers.complete(
                    self.provider,
                    msgs,
                    model=self.spec.get("model"),
                    temperature=float(self.spec.get("temperature", 0.7)),
                    max_tokens=400,
                    json_schema=USER_SCHEMA,
                    schema_name="user_turn",
                    seed=None,
                )
            except ProviderError as exc:
                raise SimulationError(f"user simulator provider error: {exc}") from exc
            except OutputFormatError as exc:
                if exc.completion is not None:
                    self.usage.add(exc.completion.usage)
                last_error = str(exc)
                continue
            self.usage.add(c.usage)
            if c.cost_usd is not None:
                self.cost_usd = (self.cost_usd or 0) + c.cost_usd
            data = c.parsed
            if not isinstance(data, dict) or not isinstance(data.get("message"), str):
                last_error = "missing 'message'"
                continue
            text = data["message"].strip()
            if data.get("done") is True:
                if not text:
                    self.termination = "user_ended"
                    return None
                # Its last word still reaches the agent (a confirmation, often), as a rule's
                # `end: true` does: the conversation ends after the agent answers it.
                self.ending = True
            elif not text:
                last_error = "empty message"
                continue
            return Turn(
                text[:2000],
                {
                    "source": "llm",
                    "model": c.model,
                    "usage": {
                        "prompt_tokens": c.usage.prompt_tokens,
                        "completion_tokens": c.usage.completion_tokens,
                    },
                },
            )
        raise SimulationError(f"user simulator produced invalid output twice ({last_error})")

    async def first(self) -> Turn | None:
        if self.spec.get("opening"):
            return Turn(self.spec["opening"], {"source": "opening"})
        return await self._ask([])

    async def next(self, history: list[dict[str, str]], agent_output: str) -> Turn | None:
        if self.ending:
            self.termination = "user_ended"
            return None
        return await self._ask(history)


def make_simulator(spec: dict[str, Any], provider_specs: dict[str, ProviderSpec]) -> RuleBasedUser | LlmUser:
    if spec["type"] == "rule_based":
        return RuleBasedUser(spec)
    provider = provider_specs.get(spec.get("provider") or "")
    if provider is None:
        raise SimulationError(f"model provider '{spec.get('provider')}' not found for the user simulator")
    return LlmUser(spec, provider)


def goal_reached(stop: dict[str, Any], agent_output: str, turn_spans: list[dict[str, Any]]) -> bool:
    folded = fold(agent_output)
    if any(fold(w) in folded for w in stop.get("agent_says_any", [])):
        return True
    wanted = set(stop.get("tool_completed", []))
    for s in turn_spans:
        attrs = s.get("attributes") or {}
        if (
            s.get("kind") == "tool"
            and attrs.get("tool.status") == "completed"
            and attrs.get("tool.name") in wanted
        ):
            return True
    return False
