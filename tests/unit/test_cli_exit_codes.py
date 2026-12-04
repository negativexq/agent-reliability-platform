"""`agentrel gate` tells REVIEW and INCONCLUSIVE apart: a pipeline may accept "a human must
approve" but must not accept "there is not enough evidence to decide"."""

from typing import Any

import pytest
from agentrel_cli import main as cli
from typer.testing import CliRunner


class FakeApi:
    def __init__(self, decision: str) -> None:
        self.decision = decision

    def agent_version(self, agent: str, version: str) -> dict[str, Any]:
        return {"id": "av"}

    def by_slug(self, path: str, slug: str, what: str) -> dict[str, Any]:
        return {"latest": {"id": "pv"}}

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if path == "/releases":
            return {"id": "rel"}
        return {"decision": self.decision, "reason": "r", "rule_results": []}


@pytest.mark.parametrize(
    ("decision", "code"), [("PASS", 0), ("BLOCK", 1), ("REVIEW", 3), ("INCONCLUSIVE", 4)]
)
def test_each_gate_decision_has_its_own_exit_code(monkeypatch, decision: str, code: int) -> None:
    monkeypatch.setattr(cli.Api, "connect", staticmethod(lambda url, key: FakeApi(decision)))
    args = ["--api-key", "k", "gate", "--agent", "a", "--release", "1.0.0", "--policy", "p", "--run", "r"]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == code, res.output
