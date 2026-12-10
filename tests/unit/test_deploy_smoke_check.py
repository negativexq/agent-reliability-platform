"""A deployment target may name one real request (`smoke`) that decides health after the health
endpoint answers: an agent with no model provider answers /ready all the same (found deploying
ACSP without its model key)."""

from datetime import timedelta

import httpx
import pytest
from agentrel_api.modules.deployments.adapters import docker_local
from agentrel_api.modules.deployments.targets import SmokeCheck
from pydantic import ValidationError

SMOKE = {
    "path": "/agent/chat",
    "headers": {"Authorization": "secret:ACSP_TOKEN"},
    "body": {"conversation_id": "smoke-{deployment_id}", "message": "Status of order 5?"},
    "expect": {"model__isnull": False, "fallback_message__isnull": True},
}


def _reply(monkeypatch, status: int, body: dict, seen: dict):
    monkeypatch.setattr(docker_local.time, "sleep", lambda s: seen.setdefault("slept", []).append(s))

    def request(method, url, headers=None, json=None, timeout=None):
        seen["calls"] = seen.get("calls", 0) + 1
        seen.update(method=method, url=url, headers=headers, json=json)
        r = httpx.Response(status, json=body, request=httpx.Request(method, url))
        r.elapsed = timedelta(milliseconds=12)
        return r

    monkeypatch.setattr(docker_local.httpx, "request", request)


def test_a_reply_from_the_model_passes(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_ACSP_TOKEN", "Bearer t0ken")
    seen: dict = {}
    _reply(monkeypatch, 200, {"model": "gpt-6-luna", "fallback_message": None}, seen)
    out = docker_local.smoke_check("http://127.0.0.1:18410", SmokeCheck(**SMOKE), "dep-1")
    assert out["ok"] is True and out["http_status"] == 200
    assert seen["url"] == "http://127.0.0.1:18410/agent/chat" and seen["method"] == "POST"
    assert seen["headers"] == {"Authorization": "Bearer t0ken"}  # resolved for the request…
    assert "t0ken" not in str(out)  # …and never kept in the result
    assert seen["json"]["conversation_id"] == "smoke-dep-1"


def test_a_fallback_reply_fails_and_says_why(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_ACSP_TOKEN", "Bearer t0ken")
    seen: dict = {}
    _reply(monkeypatch, 200, {"model": None, "fallback_message": "Try again later"}, seen)
    out = docker_local.smoke_check("http://x", SmokeCheck(**SMOKE), "dep-1")
    assert out["ok"] is False
    # tried twice (the default) before deciding: a fallback may be a provider hiccup
    assert seen["calls"] == 2 and out["attempts"] == 2 and seen["slept"] == [3.0]
    assert len(out["earlier_failures"]) == 1
    assert "model__isnull=False" in out["reason"] and "fallback_message__isnull=True" in out["reason"]
    assert out["seen"] == {"fallback_message": "Try again later", "model": "None"}


def test_a_wrong_status_or_a_missing_secret_fails(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_ACSP_TOKEN", "Bearer t0ken")
    _reply(monkeypatch, 503, {}, {})
    assert (
        docker_local.smoke_check("http://x", SmokeCheck(**SMOKE), "d")["reason"] == "status 503, expected 200"
    )
    monkeypatch.delenv("AGENTREL_SECRET_ACSP_TOKEN")
    out = docker_local.smoke_check("http://x", SmokeCheck(**SMOKE), "d")
    assert out["ok"] is False and "AGENTREL_SECRET_ACSP_TOKEN" in out["reason"]
    assert out["attempts"] == 1  # a missing secret is configuration: retrying cannot help


def test_a_passing_retry_after_a_hiccup_is_healthy(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_ACSP_TOKEN", "Bearer t0ken")
    replies = iter([(503, {}), (200, {"model": "gpt-6-luna", "fallback_message": None})])
    monkeypatch.setattr(docker_local.time, "sleep", lambda s: None)

    def request(method, url, headers=None, json=None, timeout=None):
        status, body = next(replies)
        r = httpx.Response(status, json=body, request=httpx.Request(method, url))
        r.elapsed = timedelta(milliseconds=5)
        return r

    monkeypatch.setattr(docker_local.httpx, "request", request)
    out = docker_local.smoke_check("http://x", SmokeCheck(**SMOKE), "d")
    assert out["ok"] is True and out["attempts"] == 2
    assert out["earlier_failures"] == ["status 503, expected 200"]


def test_the_target_refuses_an_unknown_operator_or_a_bad_secret_reference():
    with pytest.raises(ValidationError, match="unknown filter operator"):
        SmokeCheck(path="/x", expect={"model__like": "gpt"})
    with pytest.raises(ValidationError, match="invalid secret reference"):
        SmokeCheck(path="/x", headers={"Authorization": "secret:lower"})
