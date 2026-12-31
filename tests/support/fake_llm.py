"""In-process OpenAI-compatible server (test double). Exercises the real provider client,
structured-output handling and budgets without any network or paid model."""

import json
from collections.abc import Callable
from typing import Any

import httpx

Responder = Callable[[dict[str, Any]], str | tuple[int, str]]


class FakeLLM(httpx.AsyncBaseTransport):
    def __init__(self, responder: Responder | None = None, tokens: tuple[int, int] = (100, 20)):
        self.responder = responder or (lambda body: json.dumps({"ok": True}))
        self.tokens = tokens
        self.requests: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        result = self.responder(body)
        status, content = result if isinstance(result, tuple) else (200, result)
        if status >= 400:
            return httpx.Response(status, text=content)
        return httpx.Response(
            200,
            json={
                "id": f"fake-{len(self.requests)}",
                "model": body.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": self.tokens[0], "completion_tokens": self.tokens[1]},
            },
        )


def prompt_text(body: dict[str, Any]) -> str:
    return "\n".join(m["content"] for m in body["messages"])


def judge_reply(
    score: float,
    rationale: str = "ok",
    quotes: list[dict[str, Any]] | None = None,
    unsupported: list[dict[str, Any]] | None = None,
) -> str:
    named = unsupported or []  # asked for since judge-v5, and nothing to an older prompt
    return json.dumps(
        {"score": score, "rationale": rationale, "evidence": quotes or [], "unsupported": named}
    )
