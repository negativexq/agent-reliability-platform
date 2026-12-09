"""How a model provider's request is shaped: OpenAI's reasoning models refuse the sampling
parameters and `max_tokens` that most OpenAI-compatible servers expect."""

import asyncio

import pytest
from agentrel_api.modules.llm import providers

from tests.support.fake_llm import FakeLLM


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("AGENTREL_ALLOWED_MODEL_HOSTS", "api.openai.com")
    from agentrel_api.core.config import get_settings

    get_settings.cache_clear()
    f = FakeLLM()
    providers.provider_transport = f
    yield f
    providers.provider_transport = None
    get_settings.cache_clear()


def _body(fake: FakeLLM, style: str) -> dict:
    spec = providers.ProviderSpec(
        slug="openai",
        kind="openai_compatible",
        base_url="https://api.openai.com/v1",
        default_model="gpt-6-luna",
        request_style=style,
    )
    asyncio.run(providers.complete(spec, [{"role": "user", "content": "hi"}], max_tokens=800))
    return fake.requests[-1]["body"]


def test_chat_style_sends_sampling_and_max_tokens(fake):
    body = _body(fake, "chat")
    assert body["temperature"] == 0.0 and body["max_tokens"] == 800 and body["seed"] == 7
    assert "max_completion_tokens" not in body


def test_reasoning_style_leaves_room_for_reasoning_and_sends_no_sampling(fake):
    body = _body(fake, "reasoning")
    assert body["max_completion_tokens"] == 800 + providers.REASONING_HEADROOM_TOKENS
    assert not {"temperature", "max_tokens", "seed"} & body.keys()
