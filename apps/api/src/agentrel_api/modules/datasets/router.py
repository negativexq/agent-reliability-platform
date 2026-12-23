from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal, reader, require, writer
from agentrel_api.core.db import get_db
from agentrel_api.core.schemas import Page
from agentrel_api.modules.datasets import service
from agentrel_api.modules.datasets.models import Dataset
from agentrel_api.modules.datasets.schemas import (
    DatasetCreate,
    DatasetItemIn,
    DatasetItemOut,
    DatasetOut,
    DatasetVersionCreate,
    DatasetVersionOut,
)
from agentrel_api.modules.scenarios import approvals

router = APIRouter(tags=["datasets"])


def _out(db: Session, ds: Dataset) -> dict:
    vs = [DatasetVersionOut.model_validate(v) for v in service.versions(db, ds)]
    approved = approvals.datasets_approved(db, [v.id for v in vs])
    for v in vs:
        v.approval = approvals.approval_out(approved.get(v.id))
    return {
        **{c: getattr(ds, c) for c in ("id", "slug", "name", "description", "agent_id", "created_at")},
        "versions": vs,
        "latest_version": vs[0] if vs else None,
        "source_counts": service.source_counts(db, vs[0].id) if vs else {},
    }


@router.get("/datasets", response_model=list[DatasetOut])
def list_datasets(db: Session = Depends(get_db), p: Principal = Depends(reader)):
    rows = db.scalars(
        select(Dataset).where(Dataset.workspace_id == p.workspace_id).order_by(Dataset.name)
    ).all()
    return [_out(db, d) for d in rows]


@router.post("/datasets", response_model=DatasetOut, status_code=201)
def create_dataset(body: DatasetCreate, db: Session = Depends(get_db), p: Principal = Depends(writer)):
    return _out(db, service.create_dataset(db, p, body))


@router.get("/datasets/{dataset_id}", response_model=DatasetOut)
def get_dataset(dataset_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    return _out(db, service.get_dataset(db, p, dataset_id))


@router.post("/datasets/{dataset_id}/versions", response_model=DatasetVersionOut, status_code=201)
def create_version(
    dataset_id: UUID,
    body: DatasetVersionCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(writer),
):
    ds = service.get_dataset(db, p, dataset_id)
    return service.create_version(db, p, ds, body.items, body.notes)


@router.post("/datasets/{dataset_id}/import", response_model=DatasetVersionOut, status_code=201)
async def import_items(
    dataset_id: UUID,
    file: UploadFile = File(...),
    format: Literal["json", "jsonl", "csv"] | None = Form(default=None),
    mode: Literal["append", "replace"] = Form(default="append"),
    notes: str = Form(default=""),
    db: Session = Depends(get_db),
    p: Principal = Depends(writer),
):
    ds = service.get_dataset(db, p, dataset_id)
    fmt = format or (file.filename or "").rsplit(".", 1)[-1].lower()
    if fmt not in ("json", "jsonl", "csv"):
        fmt = "jsonl"
    new_items = service.parse_upload(await file.read(), fmt)  # type: ignore[arg-type]
    items = new_items
    if mode == "append":
        vs = service.versions(db, ds)
        if vs:
            existing = {
                i.external_id: DatasetItemIn.model_validate(i, from_attributes=True)
                for i in service.items_of(db, vs[0].id)
            }
            existing.update({i.external_id: i for i in new_items})
            items = list(existing.values())
    return service.create_version(db, p, ds, items, notes or f"import {file.filename} ({mode})")


@router.get("/dataset-versions/{version_id}/items", response_model=Page[DatasetItemOut])
def list_items(
    version_id: UUID,
    limit: int = 100,
    offset: int = Query(default=0, ge=0, le=10**9),
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    dv = service.get_version(db, p, version_id)
    limit = max(1, min(limit, 500))
    return {
        "items": service.items_of(db, dv.id, limit, offset),
        "total": dv.item_count,
        "limit": limit,
        "offset": offset,
    }


@router.get("/dataset-versions/{version_id}/export", response_class=PlainTextResponse)
def export(
    version_id: UUID,
    format: Literal["json", "jsonl"] = "jsonl",
    db: Session = Depends(get_db),
    p: Principal = Depends(reader),
):
    return service.export(db, service.get_version(db, p, version_id), format)


class DatasetApprovalBody(BaseModel):
    verdict: Literal["approve", "withdraw"]
    comment: str = Field(default="", max_length=2000)


@router.get("/dataset-versions/{version_id}/approval")
def version_approval(version_id: UUID, db: Session = Depends(get_db), p: Principal = Depends(reader)):
    """Whether somebody read this version, and what is new since the last one that was read."""
    return approvals.dataset_state(db, service.get_version(db, p, version_id))


@router.post("/dataset-versions/{version_id}/approval")
def decide_version_approval(
    version_id: UUID,
    body: DatasetApprovalBody,
    db: Session = Depends(get_db),
    p: Principal = Depends(require("reviewer", person=True)),
):
    """Says that a reviewer read this version, or takes that back (ADR-0036)."""
    dv = service.get_version(db, p, version_id)
    return approvals.decide_dataset(db, p, dv, body.verdict, body.comment)
