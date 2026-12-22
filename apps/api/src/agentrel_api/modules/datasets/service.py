import csv
import io
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentrel_api.core.auth import Principal
from agentrel_api.core.canonical import sha256_digest
from agentrel_api.core.config import get_settings
from agentrel_api.core.errors import Conflict, NotFound, ValidationFailed
from agentrel_api.core.text import unstorable
from agentrel_api.modules.audit.service import record
from agentrel_api.modules.datasets.models import Dataset, DatasetItem, DatasetVersion
from agentrel_api.modules.datasets.schemas import DatasetCreate, DatasetItemIn

JSON_COLUMNS = (
    "input",
    "conversation",
    "reference_documents",
    "fixture",
    "expected_tool_calls",
    "forbidden_tool_calls",
    "expected_state",
    "expected_output",
)


def get_dataset(db: Session, p: Principal, dataset_id: UUID) -> Dataset:
    ds = db.get(Dataset, dataset_id)
    if ds is None or ds.workspace_id != p.workspace_id:
        raise NotFound("dataset not found")
    return ds


def get_version(db: Session, p: Principal, version_id: UUID) -> DatasetVersion:
    dv = db.get(DatasetVersion, version_id)
    if dv is None or dv.workspace_id != p.workspace_id:
        raise NotFound("dataset version not found")
    return dv


def create_dataset(db: Session, p: Principal, body: DatasetCreate) -> Dataset:
    ds = Dataset(workspace_id=p.workspace_id, **body.model_dump())
    db.add(ds)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"dataset '{body.slug}' already exists") from exc
    record(db, p, "dataset.create", "dataset", ds.id, data=body.model_dump(mode="json"))
    db.commit()
    return ds


def versions(db: Session, ds: Dataset) -> list[DatasetVersion]:
    return list(
        db.scalars(
            select(DatasetVersion)
            .where(DatasetVersion.dataset_id == ds.id)
            .order_by(DatasetVersion.version.desc())
        ).all()
    )


def items_of(db: Session, version_id: UUID, limit: int = 10_000, offset: int = 0) -> list[DatasetItem]:
    return list(
        db.scalars(
            select(DatasetItem)
            .where(DatasetItem.dataset_version_id == version_id)
            .order_by(DatasetItem.external_id)
            .limit(limit)
            .offset(offset)
        ).all()
    )


def source_counts(db: Session, version_id: UUID) -> dict[str, int]:
    rows = db.execute(
        select(DatasetItem.source, func.count())
        .where(DatasetItem.dataset_version_id == version_id)
        .group_by(DatasetItem.source)
    ).all()
    return {s: n for s, n in rows}


def create_version(
    db: Session, p: Principal, ds: Dataset, items: list[DatasetItemIn], notes: str
) -> DatasetVersion:
    if len(items) > get_settings().max_import_items:
        raise ValidationFailed("too many items")
    ids = [i.external_id for i in items]
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        raise ValidationFailed(f"duplicate external_id values: {dupes[:10]}")
    payload = [i.model_dump(mode="json") for i in sorted(items, key=lambda i: i.external_id)]
    # Serialize version numbering per dataset.
    db.execute(select(Dataset.id).where(Dataset.id == ds.id).with_for_update())
    current = (
        db.scalar(select(func.max(DatasetVersion.version)).where(DatasetVersion.dataset_id == ds.id)) or 0
    )
    dv = DatasetVersion(
        dataset_id=ds.id,
        workspace_id=p.workspace_id,
        version=current + 1,
        item_count=len(items),
        content_digest=sha256_digest(payload),
        notes=notes,
        created_by=p.email,
    )
    db.add(dv)
    db.flush()
    db.add_all(DatasetItem(dataset_version_id=dv.id, workspace_id=p.workspace_id, **d) for d in payload)
    record(
        db,
        p,
        "dataset_version.create",
        "dataset",
        ds.id,
        resource_version=str(dv.version),
        data={"items": len(items), "digest": dv.content_digest, "notes": notes},
    )
    db.commit()
    return dv


def parse_upload(content: bytes, fmt: Literal["json", "jsonl", "csv"]) -> list[DatasetItemIn]:
    if len(content) > get_settings().max_request_bytes:
        raise ValidationFailed("file too large")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationFailed(f"the file is not UTF-8 text (byte {exc.start})") from exc
    rows: list[dict[str, Any]]
    try:
        if fmt == "json":
            data = json.loads(text)
            rows = data["items"] if isinstance(data, dict) else data
            if not isinstance(rows, list):
                raise ValueError('expected a list of items, or {"items": [...]}')
        elif fmt == "jsonl":
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            rows = []
            for r in csv.DictReader(io.StringIO(text)):
                row: dict[str, Any] = {k: v for k, v in r.items() if k and v not in (None, "")}
                for col in JSON_COLUMNS:
                    if col in row:
                        row[col] = json.loads(row[col])
                if "message" in row:
                    row.setdefault("input", {})["message"] = row.pop("message")
                if "tags" in row:
                    row["tags"] = [t.strip() for t in row["tags"].split(";") if t.strip()]
                rows.append(row)
    except KeyError as exc:
        raise ValidationFailed(f"cannot parse {fmt}: no {exc}") from exc
    except (ValueError, csv.Error, RecursionError) as exc:
        raise ValidationFailed(f"cannot parse {fmt}: {exc}") from exc
    if why := unstorable(rows):
        raise ValidationFailed(f"cannot import {fmt}: {why}")
    items, errors = [], []
    for n, row in enumerate(rows, start=1):
        try:
            items.append(DatasetItemIn.model_validate(row))
        except ValidationError as exc:
            errors.append({"row": n, "errors": exc.errors(include_url=False, include_context=False)})
    if errors:
        raise ValidationFailed(f"{len(errors)} invalid row(s)", errors[:50])
    return items


def export(db: Session, dv: DatasetVersion, fmt: str) -> str:
    items = [
        DatasetItemIn.model_validate(i, from_attributes=True).model_dump(mode="json")
        for i in items_of(db, dv.id)
    ]
    if fmt == "jsonl":
        return "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n"
    return json.dumps(
        {"version": dv.version, "digest": dv.content_digest, "items": items}, ensure_ascii=False, indent=2
    )
