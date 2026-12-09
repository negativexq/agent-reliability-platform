"""A simulated user that ends the conversation with something to say (a confirmation, often)
still says it: the agent answers, then the conversation ends."""

import asyncio
import json

from agentrel_api.modules.evaluations.simulation import LlmUser
from agentrel_api.modules.llm import providers

from tests.support.fake_llm import FakeLLM

SPEC = {
    "type": "llm",
    "provider": "local",
    "persona": {"name": "Ada", "goal": "get a refund"},
    "max_turns": 6,
}
PROVIDER = providers.ProviderSpec(
    slug="local", kind="openai_compatible", base_url="http://localhost:11434/v1", default_model="m"
)


def _user(replies: list[dict]) -> LlmUser:
    it = iter(replies)
    providers.provider_transport = FakeLLM(lambda body: json.dumps(next(it)))
    return LlmUser(SPEC, PROVIDER)


def test_a_last_message_is_sent_before_the_conversation_ends():
    user = _user([{"message": "Yes, please go ahead.", "done": True}])
    try:
        history = [
            {"role": "user", "content": "refund order 1"},
            {"role": "assistant", "content": "Confirm?"},
        ]
        turn = asyncio.run(user.next(history, "Confirm?"))
        assert turn is not None and turn.message == "Yes, please go ahead."
        assert user.termination is None  # the agent still answers it
        assert asyncio.run(user.next(history, "Done: refund requested.")) is None
        assert user.termination == "user_ended"
    finally:
        providers.provider_transport = None


def test_done_without_a_message_ends_at_once():
    user = _user([{"message": "", "done": True}])
    try:
        assert asyncio.run(user.next([], "Anything else?")) is None
        assert user.termination == "user_ended"
    finally:
        providers.provider_transport = None
