"""receipts as evidence

The `authenticated` trust level for evaluation results, upstream keys that attest what an
upstream did, and the attestation state of each receipt (ADR-0021 stage 3).

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "trust IS NULL OR trust IN ('judged', 'self_reported', 'observed', 'verified')"
NEW = "trust IS NULL OR trust IN ('judged', 'self_reported', 'observed', 'authenticated', 'verified')"


def _trust_check(name_sql: str) -> None:
    op.drop_constraint("trust_valid", "evaluation_results", type_="check")
    op.create_check_constraint("trust_valid", "evaluation_results", name_sql)


def upgrade() -> None:
    _trust_check(NEW)
    op.create_table(
        "gateway_upstream_keys",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("gateway_ref", sa.UUID(), nullable=False),
        sa.Column("key_id", sa.String(length=128), nullable=False),
        sa.Column("public_key", sa.String(length=64), nullable=False),
        sa.Column("tools", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.String(length=320), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["gateway_ref"], ["gateways.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("gateway_ref", "key_id"),
    )
    op.create_index("ix_gateway_upstream_keys_gateway_ref", "gateway_upstream_keys", ["gateway_ref"])
    op.add_column("tool_receipts", sa.Column("attestation", sa.String(length=16), nullable=True))
    op.create_check_constraint(
        "attestation_valid",
        "tool_receipts",
        "attestation IS NULL OR attestation IN ('verified', 'bad_signature', 'unknown_key', 'malformed')",
    )


def downgrade() -> None:
    op.drop_constraint("attestation_valid", "tool_receipts", type_="check")
    op.drop_column("tool_receipts", "attestation")
    op.drop_index("ix_gateway_upstream_keys_gateway_ref", table_name="gateway_upstream_keys")
    op.drop_table("gateway_upstream_keys")
    _trust_check(OLD)
