"""ADR-0061 with an agent that really runs: PydanticAI, the `openai` client over HTTP, and a provider that
lets the name of a model point to another one. The platform tests the agent, then sees it in production.

Not part of the usual run. It needs `examples/pydantic-ai-agent/.venv` (`cd examples/pydantic-ai-agent && uv
sync`) and costs nothing:

    ANOTHER_MODEL=1 uv run pytest -s tests/browser/test_another_model.py
"""

import os
import subprocess
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect

from tests.browser.test_gateway_copies_console import fits, shot
from tests.browser.test_memory_agent import drain, port, up

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / "examples/pydantic-ai-agent/.venv/bin/python"
pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(
        not os.environ.get("ANOTHER_MODEL") or not PYTHON.exists(), reason="see the top of the file"
    ),
]
NAME, OLD, NEW = "desk-model", "desk-model-2026-05-01", "desk-model-2026-11-20"
TESTS = {
    "lamp": ("The lamp in room 214 does not work.", "write_ticket"),
    "door": ("The door of room 310 does not close.", "write_ticket"),
    "water": ("Water runs from the ceiling of room 118!", "call_on_duty"),
}


@pytest.fixture
def desk(api, console_url, worker, monkeypatch):
    from agentrel_api.core.config import get_settings
    from agentrel_api.modules.evaluations import service

    monkeypatch.setattr(get_settings(), "online_eval_settle_s", 0)
    at, versions, procs = port(), {}, []
    script = [str(PYTHON), "scripts/perf/desk_agent.py"]
    procs.append(subprocess.Popen([*script, "provider", "--port", str(at)], cwd=ROOT))
    agent = api.post(
        "/agents",
        {"slug": "help-desk", "name": "Help desk", "framework": "pydantic-ai"}
        | {"risk_level": "high", "agent_type": "tool_calling"},
    )
    key = api.post("/api-keys", {"name": "help-desk traces", "telemetry_agent": "help-desk"})["key"]
    env = {k: v for k, v in os.environ.items() if k != "LLM_API_KEY"} | {
        "DESK_PROVIDER": f"http://127.0.0.1:{at}/v1",
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"{console_url}/api/v1/otlp",
        "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization=Bearer {key}",
    }
    for version in ("1.0.0", "1.1.0"):
        url = f"http://127.0.0.1:{(p := port())}"
        procs.append(
            subprocess.Popen([*script, "agent", "--version", version, "--port", str(p)], cwd=ROOT, env=env)
        )
        config = {
            "type": "http",
            "endpoint": f"{url}/chat",
            "request_template": {"message": "{{request.message}}"},
            "response_mapping": {"output": "message"},
            "timeout_seconds": 30,
            "trace": {"source": "ingest", "wait_seconds": 15, "quiet_seconds": 0.5},
        }
        body = {"version": version, "adapter_config": config, "model_identifier": NAME}
        versions[version] = (api.post(f"/agents/{agent['id']}/versions", body)["id"], url)
    service.adapter_transport = None  # over the network, as in production
    try:
        up(f"http://127.0.0.1:{at}")
        for _, url in versions.values():
            up(url)
        yield agent, versions, lambda **now: httpx.post(f"http://127.0.0.1:{at}/now", json=now)
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(10)


def test_the_provider_changes_the_model_and_the_version_stays(admin_page, api, worker, desk):
    agent, versions, provider = desk
    page = admin_page
    for slug, (message, tool) in TESTS.items():
        text = f'id: {slug}\nname: {slug}\nagent: help-desk\nsteps:\n- user: "{message}"\nassertions:\n'
        api.put("/scenarios", {"yaml": f"{text}- {{type: tool_called, tool: {tool}}}\n"})
    suite = api.post("/test-suites", {"slug": "desk", "name": "Desk", "scenario_slugs": list(TESTS)})

    def tests(version: str) -> dict[str, str]:
        body = {"agent_version_id": versions[version][0], "suite_id": suite["id"]}
        run = api.post("/evaluation-runs", body)["id"]
        drain(worker)
        return {
            e["case_key"].split(":")[-1]: e["status"] for e in api.get(f"/evaluation-runs/{run}/executions")
        }

    def says(version: str, n: int = 3) -> None:
        for i in range(n):
            r = httpx.post(f"{versions[version][1]}/chat", json={"message": f"Water in room {101 + i}"})
            assert r.status_code == 200
        drain(worker, 1)

    def found() -> list[dict]:
        return [f for f in api.get("/findings")["items"] if f["kind"] == "model_changed"]

    before = tests("1.0.0")
    print("\ntests with the old model:", before)
    assert set(before.values()) == {"passed"} and found() == []  # nor for the traces of the tests themselves
    says("1.0.0")
    assert found() == []

    provider(points_to={NAME: NEW, "desk-small": "desk-small-1"})  # nobody tells the agent
    says("1.0.0")
    (f,) = found()
    print("the provider moved the name:", f["severity"], "|", f["title"])
    assert f["title"] == f"{NEW} answers under version 1.0.0, not {OLD}" and f["severity"] == "high"
    says("1.0.0")
    assert [x["occurrences"] for x in found()] == [1]
    page.goto(f"/findings/{f['id']}")
    expect(page.get_by_role("heading", name="What answered")).to_be_visible()
    expect(page.get_by_text("nothing at the agent: it still asks for")).to_be_visible()
    shot(page, "model-finding")
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)
    shot(page, "model-finding-phone")
    page.set_viewport_size({"width": 1280, "height": 900})

    provider(down=[NAME])  # the agent's own way out: it asks a second model, which nobody tested
    says("1.0.0")
    provider(down=[])
    (f,) = found()
    print("the first model was down:", f["severity"], "|", f["title"])
    assert f["title"] == "2 other models under version 1.0.0, the latest desk-small-1"
    assert [m["new"] for m in f["evidence"]["models"]] == ["asked", "answered"]
    page.reload()
    expect(page.get_by_text("the agent asks for another model")).to_be_visible()

    def version_page(version: str) -> None:
        page.goto(f"/agents/{agent['id']}")
        page.get_by_role("tab", name="Versions").click()
        page.get_by_role("row").filter(has_text=version).click()
        expect(page.get_by_role("heading", name="Models that answered")).to_be_visible()

    version_page("1.0.0")
    row = page.get_by_role("row").filter(has_text=NEW)
    expect(row).to_contain_text("no")
    expect(page.get_by_role("row").filter(has_text=OLD)).to_contain_text("yes")
    shot(page, "model-version")

    after = tests("1.0.0")
    print("the same tests, the same version, the new model:", after)
    assert after == {**before, "water": "failed"}
    version_page("1.0.0")
    expect(row).to_contain_text("yes")  # it has been tested now, and did not pass
    page.set_viewport_size({"width": 375, "height": 812})
    assert fits(page)

    says("1.1.0")  # a version without tests: nobody said which model it should have
    assert len(found()) == 1
    provider(points_to={NAME: OLD, "desk-small": "desk-small-1"})
    says("1.1.0")
    f = next(f for f in found() if "1.1.0" in f["title"])
    print("a version without tests:", f["severity"], "|", f["title"])
    assert f["title"] == f"{OLD} answers under version 1.1.0, not {NEW}" and f["severity"] == "medium"
