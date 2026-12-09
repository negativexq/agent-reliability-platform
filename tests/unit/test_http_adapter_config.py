"""HTTP adapter configuration: the whole response as structured output, and the concurrency
declaration of agents with a shared sandbox."""

import asyncio

import httpx
import pytest
from agentrel_api.modules.integrations.base import AgentRequest, ExecutionContext
from agentrel_api.modules.integrations.http_adapter import build_adapter, parse_adapter_config
from pydantic import ValidationError

FLAT = {"message": "Order #5 is now cancelled.", "intent": "order_cancel", "error_category": None}


def _invoke(mapping: dict) -> object:
    adapter = build_adapter(
        {"type": "http", "endpoint": "http://localhost:8400/agent/chat", "response_mapping": mapping},
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=FLAT)),
    )
    return asyncio.run(adapter.invoke(AgentRequest("x", "s", 0), ExecutionContext("a" * 32, "b" * 16, 5)))


def test_dollar_maps_the_whole_response_as_structured_output():
    resp = _invoke({"output": "message", "structured": "$"})
    assert resp.output == FLAT["message"]
    assert resp.structured == FLAT


def test_a_path_still_maps_one_key_and_a_missing_key_maps_nothing():
    assert _invoke({"output": "message", "structured": "intent"}).structured == "order_cancel"
    assert _invoke({"output": "message", "structured": "nope"}).structured is None


def test_concurrency_is_validated_and_carried_by_the_sdk_adapter():
    http = parse_adapter_config({"type": "http", "endpoint": "http://x/i", "concurrency": {"limit": 1}})
    assert http.concurrency is not None and http.concurrency.limit == 1 and http.concurrency.group is None
    sdk = parse_adapter_config(
        {"type": "sdk", "base_url": "http://x", "concurrency": {"limit": 2, "group": "db-1"}}
    )
    assert sdk.to_http().concurrency == sdk.concurrency  # type: ignore[union-attr]
    bad_specs = ({"limit": 0}, {"limit": 65}, {"limit": 1, "group": "Has Spaces"}, {"limit": 1, "extra": 1})
    for bad in bad_specs:
        with pytest.raises(ValidationError):
            parse_adapter_config({"type": "http", "endpoint": "http://x/i", "concurrency": bad})
