"""gateways.tools_changed: MCP tools that are not as a person has read them (ADR-0039).

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-23 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0048"
down_revision: str | Sequence[str] | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("tools_changed", JSONB(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("gateways", "tools_changed")
