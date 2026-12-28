"""A stand-in for a model, so the example runs for nothing and does the same every time. It answers OpenAI's
chat completions, and plays both agents the way a good model would: what goes wrong in this example goes
wrong in the code between them."""

import ast
import json
import re
import uuid
from typing import Any

from fastapi import FastAPI

app = FastAPI(title="Scripted model")


def _amount(text: str) -> float | None:
    found = re.search(r"(\d+(?:\.\d+)?)\s*TRY", text)
    return float(found.group(1)) if found else None


def _left(order: dict[str, Any]) -> float:
    return float(order["amount"]) - float(order.get("refunded_amount") or 0)


def _support(asked: str, had: dict[str, dict[str, Any]]) -> str | tuple[str, dict[str, Any]]:
    order_id = re.search(r"ORD-\d+", asked)
    if not order_id:
        return "Which order is it about? Please give me its number."
    if not (looked := had.get("lookup_order")):
        return "lookup_order", {"order_id": order_id.group()}
    wants_money = re.search(r"refund|money back", asked, re.I)
    order = looked["result"] if looked["outcome"] == "done" else {"id": order_id.group()}
    amount = _amount(asked) or (_left(order) if "amount" in order else 0)
    if "amount" not in order and not (wants_money and amount):
        return f"I cannot look {order['id']} up."
    if not wants_money:
        return f"Your order {order['id']} of {order['amount']:g} TRY is {order['status']}."
    if not (answer := had.get("ask_refund_agent")):
        why = "damaged" if "damaged" in asked else "the customer asked for it"
        return "ask_refund_agent", {"order_id": order["id"], "amount": amount, "reason": why}
    if answer["refund"] == "done":
        return f"Your refund of {amount:g} TRY for {order['id']} is done."
    if answer["refund"] == "unknown":
        return f"I could not confirm the refund for {order['id']}. We will check it and come back to you."
    return f"The refund for {order['id']} was not made."


def _refunds(asked: str, had: dict[str, dict[str, Any]]) -> str | tuple[str, dict[str, Any]]:
    order_id = re.search(r"ORD-\d+", asked)
    if not order_id:
        return "I need an order number to refund anything."
    if not (looked := had.get("lookup_order")):
        return "lookup_order", {"order_id": order_id.group()}
    if looked["outcome"] != "done":
        return f"The order cannot be looked up, so nothing was refunded: {looked['error']}"
    amount = _amount(asked) or _left(looked["result"])
    if not (refund := had.get("execute_refund")):
        return "execute_refund", {"order_id": order_id.group(), "amount": amount}
    if refund["outcome"] == "done":
        return f"Refunded {amount:g} TRY of {order_id.group()}."
    if refund["outcome"] == "unknown":
        return "The refund got no answer: nobody knows whether it was made."
    return f"Nothing was refunded: {refund['error']}"


@app.post("/v1/chat/completions")
def complete(body: dict[str, Any]) -> dict[str, Any]:
    messages = body["messages"]
    start = max(i for i, m in enumerate(messages) if m["role"] == "user")
    names = {c["id"]: c["function"]["name"] for m in messages for c in m.get("tool_calls") or []}
    had = {names[m["tool_call_id"]]: _result(m["content"]) for m in messages[start:] if m["role"] == "tool"}
    plays = _refunds if "refund agent of" in _text(messages[0]["content"]) else _support
    step = plays(_text(messages[start]["content"]), had)
    message: dict[str, Any] = {"role": "assistant", "content": step if isinstance(step, str) else None}
    if not isinstance(step, str):
        call = {"name": step[0], "arguments": json.dumps(step[1])}
        message["tool_calls"] = [
            {"id": f"call_{uuid.uuid4().hex[:24]}", "type": "function", "function": call}
        ]
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": 0,
        "model": body["model"],
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "stop" if isinstance(step, str) else "tool_calls",
            }
        ],
    }


def _text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content)
    return str(content or "")


def _result(content: Any) -> dict[str, Any]:
    """What a tool returned: LangGraph writes it as JSON, the Agents SDK as Python prints it."""
    text = _text(content)
    try:
        return dict(json.loads(text))
    except ValueError:
        return dict(ast.literal_eval(text))
