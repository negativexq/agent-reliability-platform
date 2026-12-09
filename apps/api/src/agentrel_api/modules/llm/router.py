import asyncio
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db, utcnow
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint
from agentrel_api.modules.llm import providers
from agentrel_api.modules.llm.models import ModelProvider

router = APIRouter(tags=["model-providers"])
admin = require("admin")

PRESETS = [
    {
        "id": "ollama",
        "name": "Ollama (local)",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen3.5:4b",
    },
    {"id": "litellm", "name": "LiteLLM proxy", "base_url": "http://localhost:4000/v1", "model": ""},
    {"id": "vllm", "name": "vLLM", "base_url": "http://localhost:8001/v1", "model": ""},
    {"id": "openai", "name": "OpenAI-compatible API", "base_url": "https://api.openai.com/v1", "model": ""},
]


class ProviderIn(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{1,63}$")
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["openai_compatible"] = "openai_compatible"
    base_url: str = Field(max_length=500)
    api_key_ref: str | None = None
    default_model: str = Field(min_length=1, max_length=200)
    structured_output: Literal["json_schema", "json_object", "prompt"] = "json_schema"
    timeout_seconds: float = Field(default=60, gt=0, le=600)
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    request_style: Literal["chat", "reasoning"] = "chat"
    input_price_per_mtok: float | None = Field(default=None, ge=0)
    output_price_per_mtok: float | None = Field(default=None, ge=0)

    @field_validator("api_key_ref")
    @classmethod
    def _secret_ref(cls, v: str | None) -> str | None:
        if v and not providers.SECRET_REF.match(v):
            raise ValueError("api_key_ref must be a secret reference 'secret:NAME' (never the key itself)")
        return v or None


def out(p: ModelProvider) -> dict[str, Any]:
    return {
        c: getattr(p, c)
        for c in (
            "id",
            "slug",
            "name",
            "kind",
            "base_url",
            "api_key_ref",
            "default_model",
            "structured_output",
            "timeout_seconds",
            "reasoning_effort",
            "request_style",
            "input_price_per_mtok",
            "output_price_per_mtok",
            "created_by",
            "created_at",
            "updated_at",
        )
    }


def _validate_url(url: str) -> None:
    try:
        providers.check_model_url(url, resolve=False)
    except UnsafeEndpoint as exc:
        raise ValidationFailed(f"unsafe provider URL: {exc} (see AGENTREL_ALLOWED_MODEL_HOSTS)") from exc


def get_provider(db: Session, p: Principal, provider_id: UUID) -> ModelProvider:
    row = db.get(ModelProvider, provider_id)
    if row is None or row.workspace_id != p.workspace_id:
        raise NotFound("model provider not found")
    return row


@router.get("/model-providers")
def list_providers(p: Principal = Depends(reader), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(
        select(ModelProvider).where(ModelProvider.workspace_id == p.workspace_id).order_by(ModelProvider.slug)
    ).all()
    return {"items": [out(r) for r in rows], "presets": PRESETS}


@router.post("/model-providers", status_code=201)
def create_provider(
    body: ProviderIn, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _validate_url(body.base_url)
    row = ModelProvider(workspace_id=p.workspace_id, created_by=p.email, **body.model_dump())
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"provider '{body.slug}' already exists") from exc
    record(db, p, "model_provider.create", "model_provider", row.id, data=body.model_dump())
    db.commit()
    return out(row)


@router.put("/model-providers/{provider_id}")
def update_provider(
    provider_id: UUID, body: ProviderIn, p: Principal = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    row = get_provider(db, p, provider_id)
    _validate_url(body.base_url)
    before = out(row)
    for k, v in body.model_dump(exclude={"slug"}).items():
        setattr(row, k, v)
    row.updated_at = utcnow()
    record(
        db,
        p,
        "model_provider.update",
        "model_provider",
        row.id,
        data={"before": {k: str(v) for k, v in before.items()}, "after": body.model_dump()},
    )
    db.commit()
    return out(row)


class ProbeIn(BaseModel):
    model: str | None = None


@router.post("/model-providers/{provider_id}/test")
def test_provider(
    provider_id: UUID,
    body: ProbeIn | None = None,
    p: Principal = Depends(writer),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Sends one tiny structured request and reports what actually happened."""
    spec = providers.ProviderSpec.from_row(get_provider(db, p, provider_id))
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    try:
        c = asyncio.run(
            providers.complete(
                spec,
                [{"role": "user", "content": 'Reply with the JSON object {"ok": true} and nothing else.'}],
                model=(body.model if body else None),
                json_schema=schema,
                max_tokens=400,
            )
        )
    except providers.ProviderError as exc:
        return {"ok": False, "error": str(exc)}
    except providers.OutputFormatError as exc:
        return {"ok": False, "error": f"{exc}", "raw": exc.raw[:500]}
    return {
        "ok": bool(isinstance(c.parsed, dict) and c.parsed.get("ok") is True),
        "model": c.model,
        "latency_ms": round(c.latency_ms, 1),
        "usage": {"prompt_tokens": c.usage.prompt_tokens, "completion_tokens": c.usage.completion_tokens},
        "parsed": c.parsed,
    }
