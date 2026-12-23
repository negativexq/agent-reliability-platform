"""`agentrel canary scan`: planted values in logs the platform never sees."""

import base64
import json
from typing import Any

import pytest
from agentrel_api.modules.tracing import canaries
from agentrel_cli import main as cli
from typer.testing import CliRunner

A, B = "0a1b2c3d", "9f8e7d6c"
TOKEN = canaries.values(["carrier_token"], A)["carrier_token"]
OTHER = canaries.values(["carrier_token"], B)["carrier_token"]


class FakeApi:
    status = "completed"
    planted = ["carrier_token"]

    def get(self, path: str) -> Any:
        if path.endswith("/executions"):
            row = {"id": f"{A}-1111", "case_key": "scenario:x", "status": "passed"}
            return [{**row, "canaries": self.planted}]
        return {"status": self.status}


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(cli.Api, "connect", staticmethod(lambda url, key: fake))
    return fake


def scan(*args: str, text: str | bytes = "", key: str | None = None):
    before = ["--api-key", key] if key else []
    return CliRunner().invoke(cli.app, [*before, "canary", "scan", *args], input=text)


def test_a_clean_log_passes_without_an_api_key():
    r = scan(text="started\nshipping agent failed: http_500\n")
    assert r.exit_code == 0 and "PASS: canaries found: 0, lines read: 2" in r.output


@pytest.mark.parametrize("text", ["", "\n \n"])
def test_nothing_to_look_at_is_not_a_pass(text):
    r = scan(text=text)
    assert r.exit_code == 4 and "INCONCLUSIVE" in r.output


def test_a_value_is_located_and_never_printed():
    coded = base64.b64encode(TOKEN.encode()).decode()
    log = f"ok\nfailed: (token={TOKEN})\n" + json.dumps({"msg": f"again {coded}"}) + "\n"
    r = scan(text=log.encode() + b"\xff\xfe\n")
    assert r.exit_code == 1, r.output
    assert "stdin:2  canary 'carrier_token' of execution 0a1b2c3d, base64, on 2 lines" in r.output
    assert "agc-" not in r.output and coded not in r.output and "failed" not in r.output


def test_files_and_json_output(tmp_path):
    (tmp_path / "a.log").write_text("fine\n")
    (tmp_path / "b.log").write_text(f"{TOKEN}\n")
    r = CliRunner().invoke(
        cli.app, ["--json", "canary", "scan", str(tmp_path / "a.log"), str(tmp_path / "b.log")]
    )
    data = json.loads(r.output)
    assert r.exit_code == 1 and data["status"] == "FAIL" and data["lines"] == 2
    assert [f["source"] for f in data["found"]] == [str(tmp_path / "b.log")]
    assert scan(str(tmp_path / "gone.log")).exit_code == 2


def test_a_run_counts_its_own_canaries_and_names_the_case(api):
    r = scan("--run", "r1", text=f"{TOKEN}\n{OTHER}\n", key="k")
    assert r.exit_code == 1 and "of scenario:x (execution 0a1b2c3d)" in r.output
    assert "1 more from other runs" in r.output
    r = scan("--run", "r1", text=f"{OTHER}\n", key="k")
    assert r.exit_code == 0


def test_a_run_that_cannot_answer(api):
    api.planted = []
    r = scan("--run", "r1", text="x\n", key="k")
    assert r.exit_code == 4 and "planted no canaries" in r.output
    api.status = "running"
    assert scan("--run", "r1", text="x\n", key="k").exit_code == 2


def test_a_result_is_recorded_without_the_value(api, monkeypatch):
    sent = []
    monkeypatch.setattr(FakeApi, "post", lambda self, *a: sent.append(a) or {"id": "s1"}, raising=False)
    r = scan("--run", "r1", "--record", "--source", "shop", text=f"x\n{TOKEN}\n{OTHER}\n", key="k")
    assert r.exit_code == 1 and "recorded with run r1" in r.output
    path, body = sent.pop()
    assert path == "/evaluation-runs/r1/canary-scans" and "agc-" not in json.dumps(body)
    assert body["sources"] == ["shop"] and body["lines"] == 3 and body["found_total"] == 1
    assert set(body["found"][0]) == {"source", "line", "lines", "canary", "execution"}
    # nothing to look at: nothing recorded, and still not a pass
    r = scan("--run", "r1", "--record", text="\n", key="k")
    assert r.exit_code == 4 and "not recorded" in r.output and not sent
    # without --record nothing leaves the machine
    assert scan("--run", "r1", text="x\n", key="k").exit_code == 0 and not sent


@pytest.mark.parametrize("log, status", [("x\n", "PASS"), (f"{TOKEN}\n", "FAIL")])
def test_a_result_that_could_not_be_recorded_is_an_error(api, monkeypatch, log, status):
    def refuse(self, *a):
        raise cli.ApiError(403, {"error": {"message": "engineer role required"}})

    monkeypatch.setattr(FakeApi, "post", refuse, raising=False)
    r = scan("--run", "r1", "--record", text=log, key="k")
    assert r.exit_code == 2 and status in r.output and "not recorded: HTTP 403" in r.output


def test_record_needs_a_run():
    assert scan("--record", text="x\n", key="k").exit_code == 2


def test_a_new_honey_record_is_found_again_and_its_name_is_checked():
    import json

    from agentrel_cli.main import app
    from agentrel_guardrails import canaries
    from typer.testing import CliRunner

    r = CliRunner().invoke(app, ["canary", "new", "vip_customer"])
    value = r.stdout.strip()
    masked, ((name, origin, form),) = canaries.scan(f"note: {value}!")
    assert r.exit_code == 0 and (name, form) == ("vip_customer", None)
    assert masked == f"note: [CANARY:vip_customer:{origin}]!" and f"vip_customer:{origin}" in r.stderr
    made = json.loads(CliRunner().invoke(app, ["--json", "canary", "new", "vip_customer"]).stdout)
    assert made["id"] != origin and made["value"].startswith(f"agc-vip_customer-{made['id']}-")
    assert CliRunner().invoke(app, ["canary", "new", "VIP customer"]).exit_code != 0
