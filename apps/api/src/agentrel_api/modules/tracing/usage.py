"""Cost of spans and the usage roll-up of a trace.

Prices come from the workspace's model price list (USD per 1M tokens, Model providers →
Model prices), then from the prices set on its model providers for their default model; the
list wins for a model in both. A span that reported its own cost keeps it.
Anything unknown stays NULL: a trace's cost is only given when every LLM call in it has one.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentrel_api.modules.llm.models import ModelPrice, ModelProvider
from agentrel_api.modules.tracing import genai
from agentrel_api.modules.tracing.models import Span, Trace


def model_prices(db: Session, workspace_id: UUID) -> dict[str, tuple[float, float]]:
    rows = db.execute(
        select(
            ModelProvider.default_model,
            ModelProvider.input_price_per_mtok,
            ModelProvider.output_price_per_mtok,
        ).where(
            ModelProvider.workspace_id == workspace_id,
            ModelProvider.input_price_per_mtok.is_not(None),
            ModelProvider.output_price_per_mtok.is_not(None),
        )
    ).all()
    prices = {model: (inp, out) for model, inp, out in rows if inp is not None and out is not None}
    for model, inp, out in db.execute(
        select(ModelPrice.model, ModelPrice.input_price_per_mtok, ModelPrice.output_price_per_mtok).where(
            ModelPrice.workspace_id == workspace_id
        )
    ):
        prices[model] = (inp, out)
    return prices


def _unpriced(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [s for s in spans if s.get("cost_usd") is None and s.get("model")]


def price_with(prices: dict[str, tuple[float, float]], spans: list[dict[str, Any]]) -> None:
    for s in _unpriced(spans):
        s["cost_usd"] = genai.cost_usd({**s, "reported_cost_usd": None}, prices)


def price_spans(db: Session, workspace_id: UUID, spans: list[dict[str, Any]]) -> None:
    """Fill `cost_usd` in place for spans that report a model and tokens but no cost."""
    if _unpriced(spans):
        price_with(model_prices(db, workspace_id), spans)


def counted(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The spans whose usage makes up the trace's. The LLM spans when there are any: an agent span that also
    reports a total would otherwise be counted twice. Without them, whatever spans report usage."""
    llm = [s for s in spans if s.get("kind") == "llm"]
    return llm or [s for s in spans if s.get("input_tokens") is not None or s.get("cost_usd") is not None]


def summarize(spans: list[dict[str, Any]]) -> dict[str, Any]:
    """Usage of a whole trace from its spans' kind, model, tokens and cost."""
    used = counted(spans)

    def total(key: str) -> int | None:
        vals = [s[key] for s in used if s.get(key) is not None]
        return sum(vals) if vals else None

    costs = [s.get("cost_usd") for s in used]
    return {
        "models": sorted({s["model"] for s in spans if s.get("model")}),
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "cost_usd": sum(c for c in costs if c is not None) if costs and None not in costs else None,
    }


def rollup(db: Session, workspace_id: UUID, trace_id: str) -> None:
    """Recompute a stored trace's usage from all of its spans (ingest may arrive in batches)."""
    rows = db.execute(
        select(Span.kind, Span.model, Span.input_tokens, Span.output_tokens, Span.cost_usd).where(
            Span.workspace_id == workspace_id, Span.trace_id == trace_id
        )
    ).all()
    keys = ("kind", "model", "input_tokens", "output_tokens", "cost_usd")
    db.execute(
        update(Trace)
        .where(Trace.workspace_id == workspace_id, Trace.trace_id == trace_id)
        .values(**summarize([dict(zip(keys, r, strict=True)) for r in rows]))
    )
