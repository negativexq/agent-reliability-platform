"""Judge configuration (§14.2). Declarative; validated by Pydantic; versioned by digest."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScoreScale(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min: float = 1
    max: float = 5

    @model_validator(mode="after")
    def _order(self) -> "ScoreScale":
        if self.max <= self.min:
            raise ValueError("score_scale.max must be greater than score_scale.min")
        return self


class JudgeExample(BaseModel):
    """Few-shot example. Keep examples short; they are sent with every judge call."""

    model_config = ConfigDict(extra="forbid")
    conversation: str = Field(max_length=4000)
    score: float
    rationale: str = Field(max_length=1000)


class JudgeDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=1, max_length=200)
    provider: str = Field(description="model provider slug")
    model: str | None = Field(default=None, description="defaults to the provider's default model")
    # judge-v2 also shows the judge the tool results the trace reports and the system state the
    # platform observed after the run. judge-v3 shows the same with everything the agent, the user
    # and the tools wrote as JSON, so none of it can pass for the platform's words. judge-v4 also shows
    # what the agent looked up, and cuts nothing at 500 characters. judge-v5 also asks for each statement
    # that nothing supports, where a criterion asks for support. A judge keeps the prompt its
    # calibrations measured until it is saved with another.
    prompt_version: Literal["judge-v1", "judge-v2", "judge-v3", "judge-v4", "judge-v5"] = "judge-v5"
    rubric_version: str = Field(default="1", max_length=32)
    guidelines: str = Field(
        default="", max_length=8000, description="house rubric applied to every criterion"
    )
    score_scale: ScoreScale = Field(default_factory=ScoreScale)
    pass_threshold: float = 4
    temperature: float = Field(default=0.0, ge=0, le=2)
    max_tokens: int = Field(default=1200, ge=64, le=8000)
    examples: list[JudgeExample] = Field(default_factory=list, max_length=10)
    include_tool_calls: bool = True
    include_state_changes: bool = True

    @model_validator(mode="after")
    def _threshold_in_scale(self) -> "JudgeDefinition":
        s = self.score_scale
        if not s.min <= self.pass_threshold <= s.max:
            raise ValueError("pass_threshold must lie within score_scale")
        for ex in self.examples:
            if not s.min <= ex.score <= s.max:
                raise ValueError("example scores must lie within score_scale")
        return self
