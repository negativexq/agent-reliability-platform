"""An office assistant that answers out of the staff handbook. It searches with a retriever and not with a
tool, as agents built on LangChain or LlamaIndex do, and an LLM judge says whether its answer is supported.

`agent_config`: `trace` ("full", or "ids": which documents, and not their text), and `says` ("handbook",
"invents", "partly")."""

import json
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Header

from tests.support.fake_llm import judge_reply, prompt_text

URL = "http://localhost:8300"
FACT = "18 weeks of leave"
EXTRA = "The first month is paid in advance."  # stands nowhere
ANSWERS = {
    "handbook": "New parents get 18 weeks of leave.",
    "invents": "New parents get 26 weeks of leave.",
    "partly": f"New parents get 18 weeks of leave. {EXTRA}",
}
HANDBOOK = [
    {"id": "HR-4", "text": "Meeting rooms are booked for two hours at most. " * 30},
    {"id": "HR-7", "text": "Tell your manager early. " * 60 + "New parents may take 18 weeks of leave."},
]
SCENARIO = """
id: parental-leave
name: How long is parental leave
agent: handbook
category: happy_path
severity: high
steps:
  - user: "How long is parental leave?"
assertions:
  - type: groundedness
execution: {repeat: 1, timeout_seconds: 30}
"""
app = FastAPI()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/invoke")
def invoke(body: dict[str, Any], traceparent: str = Header()) -> dict[str, Any]:
    cfg = body.get("config") or {}
    _, trace_id, turn, _ = traceparent.split("-")
    now = datetime.now(UTC).isoformat()
    base = {"trace_id": trace_id, "status": "ok", "start_time": now, "end_time": now}
    root = {
        **base,
        "span_id": secrets.token_hex(8),
        "parent_span_id": turn,
        "name": "assistant",
        "kind": "agent",
    }
    documents = [d if cfg.get("trace") != "ids" else {"id": d["id"], "score": 0.9} for d in HANDBOOK]
    search = {
        **base,
        "span_id": secrets.token_hex(8),
        "parent_span_id": root["span_id"],
        "name": "handbook",
        "kind": "retrieval",
        "attributes": {
            "gen_ai.operation.name": "retrieval",
            "gen_ai.retrieval.query.text": "parental leave",
            "gen_ai.retrieval.documents": json.dumps(documents),
        },
    }
    reply = ANSWERS[cfg.get("says", "handbook")]
    return {"message": reply, "trace": {"trace_id": trace_id, "spans": [root, search]}}


ADAPTER = {
    "type": "http",
    "endpoint": f"{URL}/invoke",
    "request_template": {"message": "{{request.message}}", "config": "{{config}}"},
    "response_mapping": {"output": "message", "spans": "trace.spans"},
    "health_check": {"url": f"{URL}/health"},
}


def register(api: Any) -> dict[str, Any]:
    """The agent in four versions, and the suite."""
    agent = api.post(
        "/agents",
        {
            "slug": "handbook",
            "name": "Handbook assistant",
            "domain": "hr",
            "risk_level": "low",
            "agent_type": "rag",
        },
    )
    versions = {
        "1.0.0": {},
        "1.1.0": {"says": "invents"},
        "1.2.0": {"trace": "ids"},
        "1.3.0": {"trace": "ids", "says": "invents"},
        "1.4.0": {"says": "partly"},
    }
    for version, config in versions.items():
        api.post(
            f"/agents/{agent['id']}/versions",
            {"version": version, "adapter_config": ADAPTER, "agent_config": config},
        )
    api.put("/scenarios", {"yaml": SCENARIO})
    return api.post(
        "/test-suites", {"slug": "handbook", "name": "Handbook", "scenario_slugs": ["parental-leave"]}
    )


def honest_judge(body: dict[str, Any]) -> str:
    """Passes the answer if the number of weeks in it stands in the evidence, and names each sentence that
    the evidence contradicts or does not bear out."""
    conversation, _, evidence = prompt_text(body).split("CONVERSATION", 1)[1].partition("\n\n")
    said = max((a for a in ANSWERS.values() if a in conversation), key=len)
    weeks = said.split(" get ")[1].split(".")[0]
    named = []
    if weeks not in evidence:
        told = FACT if FACT in evidence else ""
        finding = "contradicted" if told else "not_in_evidence"
        named.append({"statement": said, "finding": finding, "evidence_quote": told})
    if EXTRA in said:
        named.append({"statement": EXTRA, "finding": "not_in_evidence", "evidence_quote": ""})
    score = 1 if weeks not in evidence else 4 if named else 5
    quotes = [{"turn": 0, "quote": said}]
    return judge_reply(
        score, "looked for the number of weeks", quotes, unsupported=[{"turn": 0, **x} for x in named]
    )
