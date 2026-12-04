"""Personal data does not leave the platform's own handling unmasked: not into storage (traces,
outputs, state snapshots) and not into a judge's prompt, which goes to a model provider.

Synthetic data only: a checksum-valid but fabricated national id, a documentation IBAN and a
published test card number."""

import asyncio
import json

from agentrel_api.modules.judges import runner
from agentrel_api.modules.judges.runner import JudgeSnapshot, JudgeTask
from agentrel_api.modules.llm.providers import Completion, ProviderSpec, Usage
from agentrel_api.modules.tracing.normalize import mask_pii

TCKN, IBAN, CARD = "10000000146", "TR330006100519786457841326", "4111111111111111"


def test_identifiers_held_as_numbers_are_masked_too():
    found: list[dict] = []
    out = mask_pii({"kyc": {"national_id": int(TCKN), "card": int(CARD), "ids": [int(TCKN)]}}, found=found)
    assert out == {
        "kyc": {"national_id": "[TR_NATIONAL_ID]", "card": "*" * 12 + CARD[-4:], "ids": ["[TR_NATIONAL_ID]"]}
    }
    assert {f["path"] for f in found} == {"kyc.national_id", "kyc.card", "kyc.ids[0]"}
    # numbers that are not identifiers stay numbers
    assert mask_pii({"amount": 15000, "ok": True, "order": 12345678901, "rate": 0.5}) == {
        "amount": 15000,
        "ok": True,
        "order": 12345678901,  # 11 digits, but not a valid national id
        "rate": 0.5,
    }


def test_a_judge_receives_masked_text_and_its_quotes_still_verify(monkeypatch):
    sent: list[list[dict]] = []

    async def complete(spec, messages, **kw):
        sent.append(messages)
        reply = {
            "score": 5,
            "rationale": "ok",
            "evidence": [{"turn": 0, "quote": "kimlik numaram [TR_NATIONAL_ID]"}],
        }
        return Completion(text=json.dumps(reply), model="m", usage=Usage(1, 1), latency_ms=1, parsed=reply)

    monkeypatch.setattr(runner.providers, "complete", complete)
    snap = JudgeSnapshot(
        judge_slug="qa",
        version=1,
        version_id="v",
        digest="d",
        definition={
            "slug": "qa",
            "name": "qa",
            "provider": "p",
            "include_tool_calls": True,
            "include_state_changes": True,
        },
        provider=ProviderSpec(slug="p", kind="openai_compatible", base_url="http://x", default_model="m"),
    )
    task = JudgeTask(
        criterion="task_completion",
        rubric=None,
        turns=[
            {"role": "user", "content": f"kimlik numaram {TCKN}, kartım {CARD}"},
            {"role": "assistant", "content": f"IBAN {IBAN} hesabına iade edildi"},
        ],
        tool_calls=[
            {"tool": "execute_refund", "status": "ok", "arguments": {"iban": IBAN, "national_id": int(TCKN)}}
        ],
        state_changes=[{"path": "kyc.national_id", "before": None, "after": int(TCKN)}],
        reference=f"Refund to {IBAN}",
    )
    v = asyncio.run(runner.run_judge(snap, task))
    text = json.dumps(sent, ensure_ascii=False)
    assert TCKN not in text and IBAN not in text and CARD not in text
    assert "[TR_NATIONAL_ID]" in text and CARD[-4:] in text and IBAN[-4:] in text
    assert v.status == "PASS" and v.quotes[0]["verified"] is True
