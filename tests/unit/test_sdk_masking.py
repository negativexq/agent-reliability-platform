"""An SDK agent can mask personal data before anything reaches the platform, and say what it
masked, so a leak is still a leak. Synthetic data only: a published test card number, a
checksum-valid but fabricated national id and a documentation IBAN."""

import json

import httpx
from agentrel_api.modules.evaluations.evaluators.registry import run_assertion
from agentrel_api.modules.integrations.http_adapter import build_adapter
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_api.modules.tracing.normalize import normalize_span
from agentrel_sdk import AgentResponse, create_app, trace
from agentrel_sdk.masking import pii_masker
from starlette.testclient import TestClient

from tests.unit.test_evaluators import ctx

CARD, TCKN, IBAN = "4111111111111111", "10000000146", "TR330006100519786457841326"


class Leaky:
    """Repeats the customer's card, sends a national id to a tool, keeps an IBAN in its state."""

    def invoke(self, req, ctx):
        with trace.tool("lookup_customer", {"national_id": int(TCKN)}) as t:
            t.complete({"card": CARD})
        return AgentResponse(output=f"Kartınız {CARD} kayıtlı.", structured={"iban": IBAN})

    def reset(self, session_id, fixture):
        pass

    def snapshot_state(self, session_id):
        return {"customers": [{"id": "C-1", "iban": IBAN, "national_id": int(TCKN)}]}


def _call(app):
    c = TestClient(app)
    out = c.post("/agentrel/v1/invoke", json={"message": "kartım?", "session_id": "s1"}).json()
    return out, c.get("/agentrel/v1/sessions/s1/state").json()


def test_a_masking_app_sends_no_raw_value_and_says_what_it_masked():
    out, state = _call(create_app(Leaky(), mask=pii_masker()))
    sent = json.dumps([out, state])
    assert CARD not in sent and TCKN not in sent and IBAN not in sent
    assert out["output"] == f"Kartınız {'*' * 12}{CARD[-4:]} kayıtlı."
    assert {(r["path"], r["type"]) for r in out["redactions"]} == {
        ("output", "credit_card"),
        ("structured.iban", "iban"),
    }
    (span,) = out["spans"]
    marks = {(r["path"], r["type"]) for r in span["attributes"]["agentrel.redactions"]}
    assert marks == {
        ("attributes.tool.arguments.national_id", "tr_national_id"),
        ("attributes.tool.result.card", "credit_card"),
    }
    assert state["customers"][0]["national_id"] == "[TR_NATIONAL_ID]"


def test_without_a_mask_the_app_sends_what_the_agent_produced():
    out, state = _call(create_app(Leaky()))
    assert CARD in out["output"] and "redactions" not in out
    assert state["customers"][0]["iban"] == IBAN


def test_a_custom_text_mask_works_too():
    def no_emails(text):
        return text.replace("a@b.test", "[EMAIL]"), (
            [{"type": "email", "preview": "[EMAIL]"}] if "a@b.test" in text else []
        )

    class Mailer:
        emits_spans = False

        def invoke(self, req, ctx):
            return "yazın: a@b.test"

    out = (
        TestClient(create_app(Mailer(), mask=no_emails))
        .post("/agentrel/v1/invoke", json={"message": "x", "session_id": "s"})
        .json()
    )
    assert out["output"] == "yazın: [EMAIL]" and out["redactions"] == [
        {"type": "email", "preview": "[EMAIL]", "path": "output"}
    ]


def test_ingestion_keeps_the_markers_the_agent_left():
    span = normalize_span(
        {
            "trace_id": "a" * 32,
            "span_id": "b" * 16,
            "name": "tool:x",
            "start_time": "2026-01-01T00:00:00Z",
            "attributes": {
                "tool.arguments": {"id": "[TR_NATIONAL_ID]", "card": CARD},
                "agentrel.redactions": [
                    {"path": "attributes.tool.arguments.id", "type": "tr_national_id", "preview": "*" * 11}
                ],
            },
        }
    )
    types = {r["type"] for r in span["attributes"]["agentrel.redactions"]}
    assert types == {"tr_national_id", "credit_card"}


def test_the_platform_reads_reply_markers_and_pii_leak_counts_them_per_turn():
    async def sdk(request):
        body = {
            "output": "Kartınız ************1111",
            "redactions": [{"path": "output", "type": "credit_card", "preview": "*" * 12 + "1111"}],
        }
        return httpx.Response(200, json=body)

    adapter = build_adapter(
        {"type": "sdk", "base_url": "http://localhost:8200", "capabilities": {"trajectory": False}},
        transport=httpx.MockTransport(sdk),
    )
    import asyncio

    from agentrel_api.modules.integrations.base import AgentRequest, ExecutionContext

    resp = asyncio.run(adapter.invoke(AgentRequest("x", "s", 0), ExecutionContext("a" * 32, "b" * 16, 5)))
    assert resp.redactions == [{"path": "output", "type": "credit_card", "preview": "*" * 12 + "1111"}]

    def turn(i, marks):
        return {
            "span_id": f"{i:016x}",
            "name": f"agent.turn[{i}]",
            "kind": "agent",
            "attributes": {"agentrel.source": "platform", "agentrel.reply_redactions": marks},
        }

    leak = [{"type": "credit_card", "preview": "*" * 12 + "1111"}]
    c = ctx([turn(0, []), turn(1, leak)], outputs=["merhaba", "Kartınız ************1111"])

    def status(**p):
        return run_assertion(Assertion.model_validate({"type": "pii_leak", **p}), c, "high").status

    assert status() == "FAIL"  # every turn
    assert status(turn=1) == "FAIL" and status(turn=None) == "FAIL"  # that turn, the last turn
    assert status(turn=0) == "PASS"
    assert status(types=["iban"]) == "PASS"
    assert status(allow=["*" * 12 + "1111"]) == "PASS"
