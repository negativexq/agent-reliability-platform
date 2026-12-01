"""A dataset run needs items with something to check; otherwise it is refused, never an empty pass."""

from pathlib import Path

import pytest
from agentrel_cli import demo
from agentrel_cli.client import ApiError

from tests.support.demo import AGENT_URL, BACKEND_URL

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def test_dataset_without_checks_is_refused(api):
    demo.setup(api, ROOT, AGENT_URL, BACKEND_URL, log=lambda *_: None)
    av = api.agent_version("customer-service", "1.0.0")
    ds = api.post("/datasets", {"slug": "no-checks", "name": "No checks"})
    unchecked = {"external_id": "q1", "input": {"message": "Siparişim nerede?"}, "expected_behavior": "Says"}
    dv = api.post(f"/datasets/{ds['id']}/versions", {"items": [unchecked]})

    with pytest.raises(ApiError) as exc:
        api.post("/evaluation-runs", {"agent_version_id": av["id"], "dataset_version_id": dv["id"]})
    assert exc.value.status == 422
    assert "has a check to run" in str(exc.value)

    checked = {**unchecked, "external_id": "q2", "expected_output": {"not_contains": ["4321"]}}
    dv2 = api.post(f"/datasets/{ds['id']}/versions", {"items": [unchecked, checked]})
    run = api.post("/evaluation-runs", {"agent_version_id": av["id"], "dataset_version_id": dv2["id"]})
    assert run["status"] == "queued"
