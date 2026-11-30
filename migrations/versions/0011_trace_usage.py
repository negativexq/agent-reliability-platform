"""trace usage

Model, token counts and cost per span, read from OpenTelemetry GenAI or OpenInference
attributes, and their roll-up per trace. NULL means the agent did not report it (or no price
is known for its model): never zero. Spans stored before this revision keep NULLs.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-30 20:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("spans", sa.Column("model", sa.String(200)))
    op.add_column("spans", sa.Column("input_tokens", sa.Integer()))
    op.add_column("spans", sa.Column("output_tokens", sa.Integer()))
    op.add_column("spans", sa.Column("cost_usd", sa.Float()))
    op.add_column(
        "traces",
        sa.Column("models", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("traces", sa.Column("input_tokens", sa.Integer()))
    op.add_column("traces", sa.Column("output_tokens", sa.Integer()))
    op.add_column("traces", sa.Column("cost_usd", sa.Float()))


def downgrade() -> None:
    for col in ("cost_usd", "output_tokens", "input_tokens", "models"):
        op.drop_column("traces", col)
    for col in ("cost_usd", "output_tokens", "input_tokens", "model"):
        op.drop_column("spans", col)
