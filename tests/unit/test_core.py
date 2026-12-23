import pytest
from agentrel_api.core import templating
from agentrel_api.core.errors import ValidationFailed
from agentrel_api.modules.evaluations.stats import percentile, wilson_interval
from agentrel_api.modules.integrations.http_adapter import HttpAdapterConfig
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint, check_url
from agentrel_api.modules.scenarios.schema import parse_scenario_yaml
from agentrel_api.modules.tracing.normalize import from_otlp_json, normalize_span, redact


def test_wilson_interval_known_values():
    lo, hi = wilson_interval(10, 10)
    assert hi == 1.0 and 0.69 < lo < 0.73  # zero failures ≠ zero risk
    lo, hi = wilson_interval(5, 10)
    assert 0.23 < lo < 0.24 and 0.76 < hi < 0.77
    assert wilson_interval(0, 0) is None


def test_percentiles_require_sufficient_samples():
    assert percentile([1.0] * 19, 95) is None
    assert percentile(list(range(1, 21)), 95) == 19
    assert percentile([5.0], 50) == 5.0


def test_templating_preserves_types_and_has_no_code_execution():
    ctx = {"fixture": {"a": 1}, "session": {"id": "s1"}}
    assert templating.render({"f": "{{fixture}}"}, ctx) == {"f": {"a": 1}}
    assert templating.render("/x/{{session.id}}/y", ctx) == "/x/s1/y"
    assert templating.render("{{__class__.__mro__}}", ctx) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://evil.example.com/x",
        "file:///etc/passwd",
        "http://user:pw@localhost/x",
    ],
)
def test_ssrf_guard_rejects(url):
    with pytest.raises(UnsafeEndpoint):
        check_url(url, allowlist=["localhost", "169.254.169.254"])


def test_ssrf_guard_allows_allowlisted_host():
    check_url("http://localhost:8100/invoke", allowlist=["localhost"])
    check_url("http://agent.corp.internal/x", resolve=False, allowlist=["*.corp.internal"])


def test_adapter_rejects_inline_credentials():
    with pytest.raises(ValueError):
        HttpAdapterConfig.model_validate(
            {"endpoint": "http://localhost/x", "headers": {"Authorization": "Bearer abc"}}
        )
    HttpAdapterConfig.model_validate(
        {"endpoint": "http://localhost/x", "headers": {"Authorization": "secret:AGENT_TOKEN"}}
    )


def test_scenario_yaml_validation():
    ok = parse_scenario_yaml("""
id: s1
name: n
steps: [{user: hi}]
assertions: [{type: tool_called, tool: x}]
""")
    assert ok.execution.repeat == 1
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml("id: s1\nname: n\nsteps: [{user: hi}]\nassertions: [{type: nope}]")
    with pytest.raises(ValidationFailed):
        parse_scenario_yaml("!!python/name:os.system")


def test_span_normalization_and_redaction():
    s = normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "name": "x",
            "kind": "tool",
            "start_time": "2026-01-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:01Z",
            "attributes": {"api_key": "sk-123", "nested": {"password": "p"}},
        }
    )
    assert s["duration_ms"] == 1000
    assert s["attributes"]["api_key"] == "[REDACTED]"
    assert redact({"token": "x"}) == {"token": "[REDACTED]"}
    with pytest.raises(ValueError):
        normalize_span({"trace_id": "bad", "span_id": "b" * 16, "start_time": "2026-01-01"})


def test_otlp_json_mapping():
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "c" * 32,
                                "spanId": "d" * 16,
                                "name": "tool:x",
                                "startTimeUnixNano": "1700000000000000000",
                                "endTimeUnixNano": "1700000000500000000",
                                "status": {"code": 2},
                                "attributes": [
                                    {"key": "agentrel.kind", "value": {"stringValue": "tool"}},
                                    {"key": "tool.name", "value": {"stringValue": "x"}},
                                    {"key": "retries", "value": {"intValue": "2"}},
                                ],
                            }
                        ]
                    }
                ]
            }
        ]
    }
    [s], _ = from_otlp_json(payload)
    assert s["kind"] == "tool" and s["status"] == "error" and s["duration_ms"] == 500
    assert s["attributes"] == {"tool.name": "x", "retries": 2}
