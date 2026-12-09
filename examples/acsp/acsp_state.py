"""Sandbox reset and state snapshot for the Agentic Customer Service Platform (ACSP).

ACSP serves its agent at POST /agent/chat and needs nothing else from this platform: the
agent version's adapter calls it directly. What ACSP does not expose is a way to put its
database back to a known state before a run and to read what a run changed. This service
adds exactly that, next to an unmodified ACSP:

- POST /sandboxes/{id}/reset runs ACSP's own deterministic QA reset (scripts.reset_qa_fixtures),
  which clears checkpoints, conversations and business tables and seeds the known fixtures.
- GET /sandboxes/{id}/state reads orders, refund requests, tickets, escalations and
  idempotency receipts, read-only.

ACSP has a single database, so there is one sandbox: the id is accepted and ignored, and runs
against ACSP must not execute concurrently (adapter concurrency 1).

Run it with ACSP's own interpreter, ACSP on the path and the same DATABASE_URL as the ACSP
backend; see README.md.
"""

from __future__ import annotations

import threading
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.core.database import SessionLocal  # ACSP
from fastapi import FastAPI
from scripts.reset_qa_fixtures import reset as acsp_reset  # ACSP
from sqlalchemy import text

app = FastAPI(title="ACSP sandbox state")
_lock = threading.Lock()

_TABLES: dict[str, str] = {
    "orders": "select id, customer_id, status, total_amount, created_at from orders order by id",
    "refunds": "select id, customer_id, order_id, reason, status from refund_requests order by id",
    "tickets": ("select id, customer_id, order_id, category, status from support_tickets order by id"),
    "escalations": (
        "select id, customer_id, ticket_id, order_id, priority, status from escalations order by id"
    ),
    "receipts": ("select id, operation, customer_id, result_id from business_action_receipts order by id"),
}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/sandboxes/{sandbox_id}/reset")
def reset(sandbox_id: str) -> dict[str, str]:
    with _lock:
        acsp_reset()
    return {"sandbox_id": sandbox_id, "status": "reset"}


@app.get("/sandboxes/{sandbox_id}/state")
def state(sandbox_id: str) -> dict[str, list[dict[str, Any]]]:
    with _lock, SessionLocal() as session:
        return {
            name: [{k: _plain(v) for k, v in row._mapping.items()} for row in session.execute(text(sql))]
            for name, sql in _TABLES.items()
        }
