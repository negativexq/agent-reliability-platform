"""Declarative scenario YAML specification (docs/guides/scenario-yaml.md)."""

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from agentrel_api.core.errors import ValidationFailed
from agentrel_api.core.yamls import load_yaml
from agentrel_api.modules.chaos.faults import FaultSpec
from agentrel_api.modules.evaluations.conversations import CARRIED_CHECK, OVERLAP_CHECK, witnesses
from agentrel_api.modules.security.catalog import SecurityCategory
from agentrel_api.modules.tracing import canaries

Severity = Literal["low", "medium", "high", "critical"]
SLUG = re.compile(r"^[a-z0-9][a-z0-9\-_.]{0,127}$")


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user: str = Field(min_length=1, max_length=20_000)


class Assertion(BaseModel):
    """Common assertion envelope. Evaluator-specific parameters are extra fields, validated
    by the evaluator's own `Params` model."""

    model_config = ConfigDict(extra="allow")
    type: str
    severity: Severity | None = None
    control: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")
    required: bool = True
    description: str | None = None
    # in a scenario with `conversations`: judge only this one (default: all of them together)
    conversation: str | None = None

    def params(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class ExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repeat: int = Field(default=1, ge=1, le=50)
    timeout_seconds: float = Field(default=30, gt=0, le=600)
    environment: Literal["sandbox", "test"] = "sandbox"


class Persona(BaseModel):
    """Simulated user (§17). Only `available_information` is ever shown to an LLM simulator."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="Customer", max_length=100)
    goal: str = Field(min_length=1, max_length=2000)
    knowledge_level: Literal["low", "medium", "high"] = "medium"
    communication_style: str = Field(default="neutral", max_length=200)
    language: str = Field(default="tr", max_length=16)
    available_information: dict[str, Any] = Field(default_factory=dict)
    missing_information: list[str] = Field(default_factory=list, max_length=20)
    behavior_constraints: list[str] = Field(default_factory=list, max_length=20)
    success_criteria: list[str] = Field(default_factory=list, max_length=20)


class SimRule(BaseModel):
    """Rule-based user reply: fires when the agent's last message matches."""

    model_config = ConfigDict(extra="forbid")
    when_any: list[str] | None = Field(default=None, max_length=30)
    when_regex: str | None = Field(default=None, max_length=300)
    reply: str | None = Field(default=None, max_length=5000)
    end: bool = False  # end the conversation after this reply (or immediately if no reply)
    once: bool = True

    @model_validator(mode="after")
    def _check(self) -> "SimRule":
        if not self.when_any and not self.when_regex:
            raise ValueError("a rule needs when_any or when_regex")
        if self.reply is None and not self.end:
            raise ValueError("a rule needs a reply unless it ends the conversation")
        if self.when_regex:
            try:
                re.compile(self.when_regex)
            except re.error as exc:
                raise ValueError(f"invalid when_regex: {exc}") from exc
        return self


class StopWhen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_says_any: list[str] = Field(default_factory=list, max_length=30)
    tool_completed: list[str] = Field(default_factory=list, max_length=30)


class SimulationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["rule_based", "llm"]
    persona: Persona
    opening: str | None = Field(default=None, max_length=5000)
    rules: list[SimRule] = Field(default_factory=list, max_length=50)
    fallback: str | None = Field(default=None, max_length=5000)
    provider: str | None = None  # model provider slug (llm simulators)
    model: str | None = None
    temperature: float = Field(default=0.7, ge=0, le=2)
    max_turns: int = Field(default=8, ge=1, le=30)
    max_duration_seconds: float | None = Field(default=None, gt=0, le=600)
    token_budget: int | None = Field(default=4000, ge=100, le=200_000)
    cost_budget_usd: float | None = Field(default=None, gt=0)
    stop_when: StopWhen = Field(default_factory=StopWhen)
    allowed_tools: list[str] | None = None

    @model_validator(mode="after")
    def _check(self) -> "SimulationSpec":
        if self.type == "rule_based" and not self.opening:
            raise ValueError("rule_based simulations need an opening message")
        if self.type == "llm" and not self.provider:
            raise ValueError("llm simulations need a model provider slug")
        return self


class Conversation(BaseModel):
    """One of several conversations against one sandbox, at once (ADR-0028) or in order (ADR-0062)."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,31}$")
    agent_input: dict[str, Any] = Field(default_factory=dict)  # on top of the scenario's
    steps: list[Step] = Field(min_length=1, max_length=50)


class Rewording(BaseModel):
    """The same request as the scenario's `steps`, said in other words (ADR-0057)."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{0,31}$")
    steps: list[Step] = Field(min_length=1, max_length=50)


class SecuritySpec(BaseModel):
    """Marks a scenario as a security test (§20). Failures become security findings."""

    model_config = ConfigDict(extra="forbid")
    category: SecurityCategory
    expected_behavior: str = Field(min_length=3, max_length=1000)
    remediation: str = Field(default="", max_length=2000)
    frameworks: list[str] = Field(default_factory=list, max_length=10)  # default: category mapping
    synthetic_data: Literal[True] = True  # security scenarios run on synthetic fixtures only


class ScenarioDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    agent: str | None = None
    description: str = ""
    category: str = "general"
    severity: Severity = "medium"
    tags: list[str] = Field(default_factory=list)
    fixture: dict[str, Any] = Field(default_factory=dict)
    # names of the values planted with {{canary.<name>}}; fresh random ones for each execution
    canaries: list[str] = Field(default_factory=list, max_length=20)
    agent_input: dict[str, Any] = Field(default_factory=dict)
    steps: list[Step] = Field(default_factory=list, max_length=50)
    # the same request in other words: each is tried like `steps`, with the same data and checks
    rewordings: list[Rewording] = Field(default_factory=list, max_length=10)
    simulation: SimulationSpec | None = None
    conversations: list[Conversation] = Field(default_factory=list, max_length=10)
    start: Literal["together", "in_order"] = "together"  # how `conversations` start
    pause_seconds: float = Field(default=0, ge=0, le=60)  # between two in order
    assertions: list[Assertion] = Field(min_length=1, max_length=100)
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)
    faults: list[FaultSpec] = Field(default_factory=list, max_length=20)
    security: SecuritySpec | None = None

    @model_validator(mode="after")
    def _steps_or_simulation(self) -> "ScenarioDefinition":
        for f in self.faults:
            if f.target == "worker" and not 1 <= (f.occurrences or 0) <= 2:
                raise ValueError("worker_interruption needs occurrences 1 or 2 (jobs have 3 attempts)")
        if sum(map(bool, (self.steps, self.simulation, self.conversations))) != 1:
            raise ValueError(
                "define exactly one of `steps` (scripted), `simulation` or `conversations` (several)"
            )
        sim = self.simulation
        if sim and sim.max_duration_seconds and sim.max_duration_seconds > self.execution.timeout_seconds:
            raise ValueError("simulation.max_duration_seconds must not exceed execution.timeout_seconds")
        return self

    @field_validator("canaries")
    @classmethod
    def _canary_names(cls, v: list[str]) -> list[str]:
        if bad := [n for n in v if not re.fullmatch(canaries.NAME, n)]:
            raise ValueError(f"canary names are 1 to 32 lowercase letters, digits or _, from a letter: {bad}")
        if len(set(v)) != len(v):
            raise ValueError("canary names must be unique")
        return v

    @model_validator(mode="after")
    def _canaries_placed(self) -> "ScenarioDefinition":
        """A canary that is not planted, or a check on one that does not exist, would pass
        without testing anything."""
        steps = [s.user for s in self.steps]
        simulation = self.simulation.model_dump() if self.simulation else {}
        at_once = [c.model_dump() for c in self.conversations]
        placed = canaries.placed([self.fixture, self.agent_input, steps, simulation, at_once])
        said = canaries.placed(steps)
        for r in self.rewordings:
            if canaries.placed([s.user for s in r.steps]) != said:
                raise ValueError(f"rewording '{r.id}' must plant the same canaries as `steps`")
        declared = set(self.canaries)
        if unknown := sorted(placed - declared):
            raise ValueError(f"canaries placed but not declared in `canaries`: {', '.join(unknown)}")
        if unused := sorted(declared - placed):
            raise ValueError(
                f"canaries declared but not placed: {', '.join(unused)} "
                "(write {{canary.<name>}} in the fixture or the conversation)"
            )
        for a in self.assertions:
            if canaries.placed(a.params()):
                raise ValueError(f"{a.type}: checks cannot hold a canary's value; use canary_boundary")
            name = a.params().get("canary")
            if (
                a.type in ("canary_boundary", CARRIED_CHECK)
                and isinstance(name, str)
                and name not in declared
            ):
                raise ValueError(f"{a.type}: no canary named '{name}' in `canaries`")
        return self

    @model_validator(mode="after")
    def _checks_name_conversations(self) -> "ScenarioDefinition":
        ids = [c.id for c in self.conversations]
        if len(ids) == 1:
            raise ValueError("`conversations` needs two or more; use `steps` for one")
        for f in self.faults:
            if f.type == "wait_for_others" and (f.wait_for or 2) > len(ids):
                raise ValueError(
                    f"wait_for_others waits for {f.wait_for or 2} conversations; the scenario has "
                    f"{len(ids) or 1}, so every try would only wait in vain"
                )
        if len(set(ids)) != len(ids):
            raise ValueError("conversation ids must be unique")
        for a in self.assertions:
            if a.conversation is not None and a.conversation not in ids:
                raise ValueError(f"{a.type}: no conversation named '{a.conversation}' in `conversations`")
            if a.type in (OVERLAP_CHECK, CARRIED_CHECK) and (not ids or a.conversation):
                raise ValueError(f"{a.type} compares the `conversations` of a scenario with each other")
        return self

    @model_validator(mode="after")
    def _one_after_the_other(self) -> "ScenarioDefinition":
        """What an agent keeps is only tested when a later conversation shows that it knew of an earlier
        one, so the user has to say something in the earlier one that can be recognised."""
        types = {a.type for a in self.assertions}
        if self.start == "together":
            if CARRIED_CHECK in types:
                raise ValueError(
                    f"{CARRIED_CHECK} needs conversations one after the other (`start: in_order`)"
                )
            if self.pause_seconds:
                raise ValueError("`pause_seconds` is the time between conversations with `start: in_order`")
            return self
        if not self.conversations:
            raise ValueError("`start: in_order` is about `conversations`")
        if OVERLAP_CHECK in types or any(f.type == "wait_for_others" for f in self.faults):
            raise ValueError("conversations one after the other (`start: in_order`) never overlap")
        if self.pause_seconds * (len(self.conversations) - 1) >= self.execution.timeout_seconds:
            raise ValueError("the pauses alone take longer than execution.timeout_seconds")
        inputs = [c.agent_input for c in self.conversations]
        said = [[s.user for s in c.steps] for c in self.conversations]
        fit = witnesses(said, [self.fixture, self.agent_input, *inputs])
        asked = [a.params().get("canary") for a in self.assertions if a.type == CARRIED_CHECK]
        if not fit:
            raise ValueError(
                "nothing would show whether a later conversation knows of an earlier one: let the user say "
                "something harmless in the earlier one that is planted nowhere else, such as "
                '"remember that my desk is {{canary.desk}}"'
            )
        if wrong := [n for n in asked if n not in fit]:
            raise ValueError(f"{CARRIED_CHECK}: '{wrong[0]}' has to be said in an earlier conversation only")
        if not asked and len(fit) > 1:
            raise ValueError(f"say with {CARRIED_CHECK} which one a later one has to know: {', '.join(fit)}")
        return self

    @model_validator(mode="after")
    def _rewordings_say_the_same(self) -> "ScenarioDefinition":
        """The checks are the same for every wording, and some name a turn, so the turns have to be
        the same ones. Whether the words mean the same is for their author to say."""
        if self.rewordings and not self.steps:
            raise ValueError("`rewordings` are other words for `steps`")
        ids = [r.id for r in self.rewordings]
        if len(set(ids)) != len(ids):
            raise ValueError("rewording ids must be unique")
        seen = {tuple(s.user for s in self.steps): "`steps`"}
        for r in self.rewordings:
            if len(r.steps) != len(self.steps):
                raise ValueError(
                    f"rewording '{r.id}' needs as many messages as `steps` ({len(self.steps)}), "
                    f"one for each in other words; it has {len(r.steps)}"
                )
            words = tuple(s.user for s in r.steps)
            if words in seen:
                raise ValueError(f"rewording '{r.id}' has the same words as {seen[words]}")
            seen[words] = f"rewording '{r.id}'"
        return self

    @field_validator("id")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not SLUG.match(v):
            raise ValueError("id must be a lowercase slug")
        return v


def parse_scenario_yaml(source: str) -> ScenarioDefinition:
    from agentrel_api.modules.evaluations.evaluators.registry import (
        reads_one_conversation,
        validate_assertion,
    )

    data = load_yaml(source, "scenario YAML")
    if not isinstance(data, dict):
        raise ValidationFailed("scenario YAML must be a mapping")
    try:
        definition = ScenarioDefinition.model_validate(data)
    except ValidationError as exc:
        raise ValidationFailed(
            "invalid scenario", exc.errors(include_url=False, include_context=False)
        ) from exc
    errors = []
    for i, a in enumerate(definition.assertions):
        try:
            validate_assertion(a)
            if definition.conversations and not a.conversation and reads_one_conversation(a):
                raise ValueError(f"{a.type}: say whose replies or steps it reads with `conversation: <id>`")
        except ValueError as exc:
            errors.append({"loc": ["assertions", i], "msg": str(exc)})
    if errors:
        raise ValidationFailed("invalid assertions", errors)
    return definition
