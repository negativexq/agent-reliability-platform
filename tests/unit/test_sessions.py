"""Session identity and turn text from span attributes."""

import json

from agentrel_api.modules.tracing.sessions import identity, text_of


def test_identity_first_span_that_names_one_decides():
    spans = [
        {"start_time": "2026-01-01T00:00:02", "attributes": {"session.id": "late"}},
        {
            "start_time": "2026-01-01T00:00:01",
            "attributes": {"gen_ai.conversation.id": "conv-1", "enduser.id": "u"},
        },
        {"start_time": "2026-01-01T00:00:00", "attributes": {"session.id": "  "}},
    ]
    assert identity(spans) == {"session_id": "conv-1", "user_id": "u"}
    assert identity([{"attributes": {}}]) == {"session_id": None, "user_id": None}


def test_text_of_plain_and_json_values():
    assert text_of("hello", "user") == "hello"
    assert text_of(None, "user") is None
    assert text_of('{"query": "where is my order"}', "user") == "where is my order"
    assert text_of("x" * 5000, "user") == "x" * 4000


def test_text_of_genai_messages_parts_and_content_forms():
    msgs = [
        {"role": "system", "parts": [{"type": "text", "content": "be nice"}]},
        {"role": "user", "parts": [{"type": "text", "content": "first"}]},
        {"role": "assistant", "content": "earlier reply"},
        {"role": "user", "parts": [{"type": "text", "content": "refund ORD-1"}, {"type": "blob"}]},
    ]
    assert text_of(json.dumps(msgs), "user") == "refund ORD-1"
    out = [{"role": "assistant", "parts": [{"type": "text", "content": "done"}]}]
    assert text_of(json.dumps(out), "assistant") == "done"
    assert text_of([{"role": "assistant", "content": "plain"}], "assistant") == "plain"
