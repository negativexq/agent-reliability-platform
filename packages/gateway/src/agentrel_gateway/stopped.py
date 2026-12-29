"""Whether a person stopped the agent (ADR-0056).

The gateway asks the platform every few seconds and keeps the last answer on disk. An answer it does not get,
or does not understand, changes nothing: a stopped agent stays stopped, also after a restart, and a running
one goes on.
"""

import json
import logging
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from agentrel_gateway.config import ConfigError
from agentrel_gateway.intents import write_durably

log = logging.getLogger("agentrel_gateway")
ASK_S = 2.0
ANSWER_S = 3.0
FILE = "agent_stopped.json"


class Stop(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: UUID
    at: AwareDatetime


class _Answer(BaseModel):
    stopped: Stop | None  # no default: an answer that does not say it is no answer


class StopOrder:
    def __init__(self, directory: Path):
        self.path = directory / FILE
        self.now: Stop | None = None
        self.unheard: str | None = None  # why the last question had no answer
        if self.path.exists():
            try:
                self.now = Stop.model_validate(json.loads(self.path.read_text()))
            except (OSError, ValueError) as exc:
                # somebody stopped the agent, and which stop it was cannot be read
                raise ConfigError(
                    f"{self.path} cannot be read, and it says the agent is stopped: {exc}"
                ) from exc
            log.warning("the agent was stopped at %s: no call goes out", self.now.at.isoformat())

    async def ask(self, client: httpx.AsyncClient, key: str) -> None:
        try:
            r = await client.get("/api/v1/gateway/stop", headers={"Authorization": f"Bearer {key}"})
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            answer = _Answer.model_validate_json(r.content)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            why = type(exc).__name__ if isinstance(exc, (httpx.HTTPError, ValidationError)) else str(exc)
            if why != self.unheard:  # once, and not every two seconds
                log.warning(
                    "the platform does not say whether the agent is stopped (%s): it stays as it is", why
                )
            self.unheard = why
            return
        self.unheard = None
        self._set(answer.stopped)

    def _set(self, stop: Stop | None) -> None:
        if stop == self.now:
            return
        self.now = stop  # first: a disk that is full does not let calls out
        if stop is not None:
            log.error("a person stopped the agent: no call goes out until it is let go on")
        else:
            log.warning("the agent was let go on")
        try:
            if stop is None:
                self.path.unlink(missing_ok=True)
            else:
                write_durably(self.path.parent, FILE, stop.model_dump(mode="json"))
        except OSError as exc:
            log.error("the stop cannot be kept for a restart: %s", exc)
